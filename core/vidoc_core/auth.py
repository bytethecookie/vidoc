from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import uuid

URL_PATTERN = re.compile(r"https?://\S+")
ANSI_PATTERN = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# the one-time code a device sign-in asks you to type on the vendor's page
DEVICE_CODE_PATTERN = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,6}\b")
VERSION_PATTERN = re.compile(r"\d+\.\d+(?:\.\d+)?(?:-\d+)?")

# CLIs are never baked into the image; they are installed into a volume at /opt/cli.
CLI_PREFIX = os.environ.get("VIDOC_CLI_PREFIX", "/opt/cli")

LOGIN_COMMANDS = {
    "claude": "claude auth login",
    "codex": "codex login --device-auth",   # the default flow needs a browser in the container
    "gemini": "gemini",
    "cli": "claude auth login",
}

STATUS_COMMANDS = {
    "claude": "claude auth status --json",
    "codex": "codex login status",
}

# Gemini CLI refuses to sign in without an interactive terminal and has no status command,
# so vidoc says how to do it instead of offering a button that cannot work.
GEMINI_LOGIN_HELP = ("Gemini CLI only signs in from a terminal. Run `docker exec -it <container> gemini`, "
                     "choose Login with Google and follow the link, then press Check status here.")
GEMINI_CREDENTIAL_FILES = ("oauth_creds.json", "gemini-credentials.json")
GEMINI_KEY_VARIABLES = ("GEMINI_API_KEY", "GOOGLE_API_KEY")

INSTALL_PACKAGES = {
    "claude": "@anthropic-ai/claude-code",
    "codex": "@openai/codex",
    "gemini": "@google/gemini-cli",
    "cli": "@anthropic-ai/claude-code",
}

INSTALL_TIMEOUT = 900
STATUS_TIMEOUT = 5
VERSION_TIMEOUT = 5
LATEST_TIMEOUT = 5
LOGIN_TIMEOUT = 8
LATEST_CACHE_SECONDS = 3600
# VIDOC_FAKE_INSTALL=<seconds> replaces npm with a stub CLI so the UI flow can be
# exercised without network access (used by the browser test container).
FAKE_INSTALL_SECONDS = float(os.environ.get("VIDOC_FAKE_INSTALL", "0") or 0)

# ---- status -> state mapping -------------------------------------------------
# Every pattern below is matched against the raw text of the CLI's status output.
# Seen for real: claude's JSON ({"loggedIn": true, ...}) and codex's "Not logged in".
# Claude's JSON is parsed first, because its ids can contain "401" or "403" by chance.
# How codex and gemini word an EXPIRED session is still a guess.
EXPIRED_PATTERNS = (
    "token expired", "session expired", "expired", "invalid token", "bad token",
    "unauthorized", "401", "403", "re-authenticate", "reauthenticate", "revoked",
)
SIGNED_OUT_PATTERNS = (
    "not logged in", "not signed in", "no credentials", "logged out", "not authenticated",
    "unauthenticated", "log in", "login", "sign in", "login required", "auth required",
    "\"loggedin\": false", "\"logged_in\": false", "\"authenticated\": false", "no active session",
)
SIGNED_IN_PATTERNS = (
    "logged in", "logged_in\": true", "loggedin\": true", "signed in", "authenticated\": true",
    "authenticated", "active session",
)

STATE_MESSAGES = {
    "not_installed": "Not installed: click Install CLI in container first.",
    "signed_out": "Signed out - click Sign in to connect the CLI.",
    "expired": "Session expired - sign in again before running a job.",
    "signed_in": "Signed in.",
    "unknown": "Installed - the CLI did not report a sign-in state.",
    "not_cli": "This provider does not use a CLI sign-in.",
}

AUTH_FAILURE_PATTERNS = EXPIRED_PATTERNS + SIGNED_OUT_PATTERNS

SESSIONS: dict[str, dict] = {}
JOBS: dict[str, dict] = {}
LATEST_CACHE: dict[str, tuple[str | None, float]] = {}


def _binary(provider: str) -> str:
    command = LOGIN_COMMANDS.get(provider) or ""
    return command.split()[0] if command else ""


def version_pin(provider: str) -> str:
    """VIDOC_CLI_VERSION_CLAUDE=2.1.318 pins a version; default is latest."""
    return os.environ.get(f"VIDOC_CLI_VERSION_{provider.upper()}", "") or "latest"


def install_command(provider: str, version: str | None = None) -> str:
    package = INSTALL_PACKAGES.get(provider)
    if not package:
        return ""
    return f"npm install -g --prefix {CLI_PREFIX} {package}@{version or version_pin(provider)}"


def _drain(session: dict) -> None:
    chunks = []
    for line in session["proc"].stdout:
        chunks.append(ANSI_PATTERN.sub("", line))
        session["output"] = "".join(chunks)
        if not session["url"]:
            match = URL_PATTERN.search(session["output"])
            if match:
                session["url"] = match.group(0)
        if not session.get("device_code") and "device" in session["output"].lower():
            match = DEVICE_CODE_PATTERN.search(session["output"].replace(session["url"] or "", ""))
            if match:
                session["device_code"] = match.group(0)
        if session["proc"].poll() is not None:
            break
    session["finished"] = True
    session["code"] = session["proc"].returncode


def installed(provider: str) -> bool:
    binary = _binary(provider)
    if not binary:
        return False
    if shutil.which(binary):
        return True
    # the volume-mounted install dir, in case PATH is not inherited
    return os.path.exists(os.path.join(CLI_PREFIX, "bin", binary))


def _json_logged_in(text: str) -> bool | None:
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    value = data.get("loggedIn", data.get("authenticated")) if isinstance(data, dict) else None
    return value if isinstance(value, bool) else None


def _gemini_status() -> str:
    """Gemini CLI has no status command: look for a key or the login it saved."""
    if any(os.environ.get(name) for name in GEMINI_KEY_VARIABLES):
        return "signed in with an API key"
    home = os.path.join(os.environ.get("GEMINI_CLI_HOME") or os.path.expanduser("~"), ".gemini")
    if any(os.path.exists(os.path.join(home, name)) for name in GEMINI_CREDENTIAL_FILES):
        return "signed in with Google"
    return "not signed in"


def _classify(provider: str, text: str) -> str:
    lowered = (text or "").lower()
    if not lowered.strip():
        return "unknown"
    logged_in = _json_logged_in(text)
    if logged_in is True:
        return "signed_in"
    for pattern in EXPIRED_PATTERNS:
        if pattern in lowered:
            return "expired"
    for pattern in SIGNED_OUT_PATTERNS:
        if pattern in lowered:
            return "signed_out"
    for pattern in SIGNED_IN_PATTERNS:
        if pattern in lowered:
            return "signed_in"
    return "unknown"


def _status_text(provider: str) -> str:
    if provider == "gemini":
        return _gemini_status()
    command = STATUS_COMMANDS.get(provider) or LOGIN_COMMANDS[provider]
    try:
        proc = subprocess.run(shlex.split(command), capture_output=True, text=True, timeout=STATUS_TIMEOUT)
        return (proc.stdout or "") + "\n" + (proc.stderr or "")
    except Exception as error:
        return f"status check failed: {error}"


def _cli_version(binary: str) -> str | None:
    try:
        proc = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=VERSION_TIMEOUT)
        match = VERSION_PATTERN.search(proc.stdout or proc.stderr or "")
        return match.group(0) if match else None
    except Exception:
        return None


def npm_latest(package: str) -> str | None:
    """Latest published version, cached for an hour. Never blocks the page: a
    failure returns None and the UI simply hides the Update button."""
    cached = LATEST_CACHE.get(package)
    if cached and time.time() - cached[1] < LATEST_CACHE_SECONDS:
        return cached[0]
    try:
        proc = subprocess.run(["npm", "view", package, "version"], capture_output=True, text=True,
                              timeout=LATEST_TIMEOUT)
        match = VERSION_PATTERN.search(proc.stdout or "")
        value = match.group(0) if match else None
    except Exception:
        value = None
    LATEST_CACHE[package] = (value, time.time())
    return value


def status(settings, provider: str | None = None) -> dict:
    """Sign-in status of the provider passed in (the Settings dropdown choice),
    not the provider saved in the settings file. Status, version and latest are
    probed in parallel so the request stays well under 10s."""
    provider = provider or settings.provider
    if provider not in LOGIN_COMMANDS:
        return {"provider": provider, "installed": None, "signed_in": None, "state": "not_cli",
                "message": STATE_MESSAGES["not_cli"], "version": None, "latest": None,
                "update_available": False}
    binary = _binary(provider)
    if not installed(provider):
        return {"provider": provider, "installed": False, "signed_in": False, "state": "not_installed",
                "message": STATE_MESSAGES["not_installed"], "version": None, "latest": None,
                "update_available": False}

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        status_future = pool.submit(_status_text, provider)
        version_future = pool.submit(_cli_version, binary)
        latest_future = pool.submit(npm_latest, INSTALL_PACKAGES[provider])
        detail = status_future.result()
        version = version_future.result()
        latest = latest_future.result()

    state = _classify(provider, detail)
    message = GEMINI_LOGIN_HELP if provider == "gemini" and state == "signed_out" else STATE_MESSAGES[state]
    return {"provider": provider, "installed": True, "signed_in": state == "signed_in", "state": state,
            "message": message, "version": version, "latest": latest,
            "update_available": bool(version and latest and version != latest),
            "detail": detail.strip()[:300]}


def start_install(provider: str, version: str | None = None) -> dict:
    """Kick off the CLI install as a background job so no HTTP request blocks."""
    command = install_command(provider, version)
    if not command:
        return {"error": f"no known install command for provider '{provider}'"}
    for running in JOBS.values():
        if running["provider"] == provider and running["state"] == "running":
            # two npm runs in one container just fight over the same install dir
            return {"job": running["job"], "provider": provider, "state": "running",
                    "message": running["message"], "seconds": running["seconds"], "reused": True}
    job_id = uuid.uuid4().hex[:8]
    job = {"job": job_id, "provider": provider, "state": "running", "command": command,
           "message": f"installing {_binary(provider)} ({version or version_pin(provider)}) into {CLI_PREFIX}",
           "seconds": 0, "tail": "", "started": time.time()}
    JOBS[job_id] = job
    threading.Thread(target=_run_install, args=(job,), daemon=True).start()
    return {"job": job_id, "provider": provider, "state": "running", "message": job["message"], "seconds": 0}


def _write_stub_cli(binary: str) -> str:
    directory = os.path.join(CLI_PREFIX, "bin")
    os.makedirs(directory, exist_ok=True)
    stub = os.path.join(directory, binary)
    with open(stub, "w") as handle:
        handle.write("#!/usr/bin/env python3\nimport sys\n"
                     "print('0.0.1' if '--version' in sys.argv else 'not logged in')\n")
    os.chmod(stub, 0o755)
    return stub


def _run_install(job: dict) -> None:
    binary = _binary(job["provider"])
    if FAKE_INSTALL_SECONDS:
        try:
            stub = _write_stub_cli(binary)
            while time.time() - job["started"] < FAKE_INSTALL_SECONDS:
                job["seconds"] = round(time.time() - job["started"], 1)
                job["message"] = f"installing {binary} ({job['seconds']}s)"
                time.sleep(0.1)
            job["state"], job["message"] = "done", f"{binary} installed at {stub} (fake install)"
        except Exception as error:
            job["state"], job["message"] = "failed", f"install failed: {error}"
        job["seconds"] = round(time.time() - job["started"], 1)
        return
    lines: list[str] = []
    try:
        proc = subprocess.Popen(["bash", "-c", job["command"]], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                env={**os.environ, "DEBIAN_FRONTEND": "noninteractive",
                                     "PATH": f"{CLI_PREFIX}/bin:{os.environ.get('PATH', '')}"})
        deadline = job["started"] + INSTALL_TIMEOUT
        for line in proc.stdout:
            line = line.strip()
            if line:
                lines.append(line)
                if len(lines) > 40:
                    lines = lines[-40:]
            job["seconds"] = round(time.time() - job["started"], 1)
            job["message"] = f"installing {binary} ({job['seconds']}s)"
            # poll() is not None as soon as the installer exits, so breaking on it lost the
            # output the pipe had not drained yet - the tail was sometimes a single line.
            if time.time() > deadline:
                proc.kill()
                break
        try:
            proc.wait(timeout=INSTALL_TIMEOUT)
        except Exception:
            proc.kill()
        if proc.returncode == 0 and installed(binary):
            job["state"], job["message"] = "done", f"{binary} installed at {CLI_PREFIX}/bin/{binary}"
        else:
            job["state"], job["message"] = "failed", f"install failed (exit {proc.returncode})"
            job["tail"] = "\n".join(lines[-6:])
    except Exception as error:
        job["state"], job["message"], job["tail"] = "failed", f"install failed: {error}", "\n".join(lines[-6:])
    job["seconds"] = round(time.time() - job["started"], 1)
    LATEST_CACHE.pop(INSTALL_PACKAGES.get(job["provider"], ""), None)  # the pin may have changed


def install_status(job_id: str) -> dict:
    job = JOBS.get(job_id)
    if not job:
        return {"error": "that install job does not exist (it may have been restarted)"}
    return {"job": job["job"], "provider": job["provider"], "state": job["state"],
            "message": job["message"], "seconds": job["seconds"], "tail": job["tail"]}


def start_login(provider: str, command: str | None = None) -> dict:
    command = command or LOGIN_COMMANDS.get(provider)
    if not command:
        return {"error": f"no known sign-in command for provider '{provider}'"}
    binary = command.split()[0]
    if not installed(provider):
        return {"error": f"'{binary}' is not installed. Click Install CLI in container first."}
    if provider == "gemini":
        return {"error": GEMINI_LOGIN_HELP}

    session_id = uuid.uuid4().hex[:8]
    proc = subprocess.Popen(shlex.split(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            env={**os.environ, "PATH": f"{CLI_PREFIX}/bin:{os.environ.get('PATH', '')}"})
    session = {"id": session_id, "proc": proc, "url": None, "device_code": None, "output": "",
               "finished": False, "code": None}
    SESSIONS[session_id] = session
    threading.Thread(target=_drain, args=(session,), daemon=True).start()

    deadline = time.time() + LOGIN_TIMEOUT
    # a device sign-in prints its link first and the code a moment later
    device = "--device-auth" in command
    while time.time() < deadline and not session["finished"]:
        if session["url"] and (session["device_code"] or not device):
            break
        time.sleep(0.2)

    if session["finished"]:
        return {"error": "the sign-in command exited without printing a URL", "output": session["output"][:600]}
    if not session["url"]:
        return {"error": "the sign-in command printed no link yet. Check status and try again.",
              "output": session["output"][-300:]}
    return {"session": session_id, "url": session["url"], "device_code": session["device_code"],
            "output": session["output"][-400:]}


def submit_code(session_id: str, code: str) -> dict:
    """Hand the code to the CLI and return at once; the UI polls login_status."""
    session = SESSIONS.get(session_id)
    if not session:
        return {"error": "that sign-in session has expired, start it again"}
    try:
        session["proc"].stdin.write(code.strip() + "\n")
        session["proc"].stdin.flush()
    except Exception as error:
        return {"error": f"could not send the code: {error}"}
    return {"session": session_id, "state": "waiting", "ok": None,
            "message": "Code sent - waiting for the CLI to confirm."}


def login_status(session_id: str) -> dict:
    session = SESSIONS.get(session_id)
    if not session:
        return {"error": "that sign-in session has expired, start it again"}
    if session["finished"]:
        ok = session.get("code") == 0
        return {"session": session_id, "state": "done", "ok": ok, "signed_in": ok,
                "message": "Signed in." if ok else "The CLI rejected the code.",
                "output": session["output"][-400:]}
    return {"session": session_id, "state": "waiting", "ok": None,
            "message": "Still waiting for the CLI to confirm the code."}
