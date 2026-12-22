"""Browser check for the shared Settings drawer and the CLI lifecycle: provider
switching, the four pill states, the Update offer, and the expired-sign-in banner
with Sign in again / Retry (all endpoints mocked). Runs against the vidoc-docs app.

Run with:  docker run -d --name vidoc-docs-ui -p 8011:8001 -e VIDOC_PROVIDER=stub vidoc-docs --serve
           VIDOC_URL=http://127.0.0.1:8011 webtest run docs/tests/ui_test.py --out ~/webtest-out/vidoc-docs
Set VIDOC_URL (or pass it as the first argument) to point at the instance under test.
"""
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from webtest_helper import launch

URL = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VIDOC_URL", "http://127.0.0.1:8001")
SAMPLE = os.environ.get("VIDOC_SAMPLE", "/tmp/vidoc-demo.mp4")
SAMPLE_URL = os.environ.get("VIDOC_SAMPLE_URL", URL.rstrip("/") + "/sample.mp4")
CLI = "claude codex gemini cli"
EXPECTED = {
    "stub": {"stub", "always"},
    "ollama": {"ollama openai", "ollama", "always"},
    "openai": {"ollama openai", "openai", "always"},
    "claude": {CLI, "always"},
    "codex": {CLI, "always"},
    "gemini": {CLI, "always"},
    "cli": {CLI, "always"},
}
VISIBLE = """() => [...document.querySelectorAll('.field')]
  .filter(f => !f.hidden && getComputedStyle(f).display !== 'none')
  .map(f => f.dataset.always ? 'always' : f.dataset.providers)"""

STATE = {"installed": False, "state": "not_installed", "version": None, "latest": None,
         "login_error": True, "install_steps": [
    {"job": "j1", "provider": "claude", "state": "running", "message": "installing claude (12s)", "seconds": 12, "tail": ""},
    {"job": "j1", "provider": "claude", "state": "running", "message": "installing claude (26s)", "seconds": 26, "tail": ""},
    {"job": "j1", "provider": "claude", "state": "done", "message": "claude installed at /opt/cli/bin/claude", "seconds": 41, "tail": ""},
]}

MESSAGES = {"not_installed": "Not installed: click Install CLI in container first.",
            "signed_out": "Signed out - click Sign in to connect the CLI.",
            "expired": "Session expired - sign in again before running a job.",
            "signed_in": "Signed in."}


def status_payload():
    update = bool(STATE["version"] and STATE["latest"] and STATE["version"] != STATE["latest"])
    return {"provider": "claude", "installed": STATE["installed"], "signed_in": STATE["state"] == "signed_in",
            "state": STATE["state"], "message": MESSAGES[STATE["state"]], "version": STATE["version"],
            "latest": STATE["latest"], "update_available": update}


def mock(route, request):
    path = request.url.split("?")[0]

    def respond(payload):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    if path.endswith("/auth/status"):
        respond(status_payload())
    elif path.endswith("/auth/install"):
        respond({"job": "j1", "provider": "claude", "state": "running", "message": "installing claude into /opt/cli", "seconds": 0})
    elif "/auth/install/" in path:
        steps = STATE["install_steps"]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if step["state"] == "done":
            STATE["installed"], STATE["state"] = True, "signed_out"
            STATE["version"], STATE["latest"] = "2.1.318", "2.1.320"
        respond(step)
    elif path.endswith("/auth/login"):
        respond({"error": "the sign-in command exited without printing a URL"} if STATE["login_error"]
                else {"session": "mock", "url": "https://example.com/oauth/authorize?state=abc"})
    elif "/auth/login/" in path:
        if request.method == "POST":
            respond({"session": "mock", "state": "waiting", "ok": None, "message": "Code sent - waiting for the CLI to confirm."})
        else:
            STATE["state"] = "signed_in"
            respond({"session": "mock", "state": "done", "ok": True, "signed_in": True, "message": "Signed in.", "output": ""})
    elif path.endswith("/convert"):
        respond({"error": "claude is not signed in any more: 401 Unauthorized, please log in",
                 "kind": "auth", "job": "j42", "provider": "claude"})
    elif "/retry/" in path:
        STATE["state"] = "signed_in"
        respond({"job": "j42", "reused_stages": ["keyframes", "transcript", "ocr"], "title": "Demo run",
                 "steps": 5, "crops": 9, "seconds": 4.1, "outputs": {"markdown": "document.md"}})
    elif path.endswith("/preview"):
        route.fulfill(status=200, content_type="text/html",
                      body="<!doctype html><html><body><h1>Demo run</h1><p>Step 1: click the gear.</p></body></html>")
    else:
        route.continue_()


def lum(rgb):
    values = [float(v) / 255 for v in rgb]
    f = lambda x: x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(values[0]) + 0.7152 * f(values[1]) + 0.0722 * f(values[2])


def contrast(a, b):
    if a.startswith("#"):
        a = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    if b.startswith("#"):
        b = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    la, lb = lum(a), lum(b)
    return round((max(la, lb) + 0.05) / (min(la, lb) + 0.05), 2)


def drawer_state(page):
    return (page.evaluate("document.getElementById('authStatus').className"),
            page.evaluate("document.getElementById('authStatus').textContent"),
            page.evaluate("document.getElementById('cliVersion').textContent"),
            page.evaluate("document.getElementById('updateRow').hidden"),
            page.evaluate("document.getElementById('updateHint').textContent"))


with sync_playwright() as playwright:
    browser = launch(playwright)
    page = browser.new_page(viewport={"width": 1280, "height": 1000})
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/auth/**", mock)
    page.route("**/convert", mock)
    page.route("**/retry/**", mock)
    page.route("**/preview", mock)
    page.goto(URL, wait_until="networkidle")
    page.wait_for_selector("#convertForm")
    print("docs panel present:", page.evaluate("Boolean(document.getElementById('panelDocs'))"),
          "| no clips panel:", page.evaluate("document.getElementById('panelClips') === null"))

    print("closed drawer:", page.evaluate("getComputedStyle(document.getElementById('drawer')).boxShadow"),
          "| visibility:", page.evaluate("getComputedStyle(document.getElementById('drawer')).visibility"))
    page.click("#settingsButton")
    page.wait_for_selector(".drawer.open")
    page.wait_for_timeout(400)

    failures = []
    for first in EXPECTED:
        for second in EXPECTED:
            page.select_option("#provider", second)
            got = set(page.evaluate(VISIBLE))
            if got != EXPECTED[second]:
                failures.append(f"{first} -> {second}: got {sorted(got)} want {sorted(EXPECTED[second])}")
    print("provider switching: %d switches checked, %d failures" % (len(EXPECTED) ** 2, len(failures)))
    for failure in failures:
        print("  FAIL", failure)

    # --- pill states ---
    page.select_option("#provider", "claude")
    page.wait_for_timeout(400)
    for state in ("not_installed", "signed_out", "expired", "signed_in"):
        STATE["state"] = state
        STATE["installed"] = state != "not_installed"
        STATE["version"] = "2.1.318" if state != "not_installed" else None
        STATE["latest"] = "2.1.318" if state == "signed_in" else "2.1.320"
        page.click("#checkAuthButton")
        page.wait_for_timeout(400)
        pill, text, version, update_hidden, hint = drawer_state(page)
        print(f"pill {state}: {pill} | {text} | version {version or '-'} | update row hidden={update_hidden} | {hint}")

    # --- install + update ---
    STATE["state"], STATE["installed"], STATE["version"], STATE["latest"] = "not_installed", False, None, None
    page.select_option("#provider", "stub")
    page.select_option("#provider", "claude")
    page.wait_for_timeout(400)
    print("Sign in disabled before install:", page.evaluate("document.getElementById('signInButton').disabled"))
    page.click("#installButton")
    page.wait_for_timeout(3000)
    print("during install:", repr(page.evaluate("document.getElementById('installButton').textContent")),
          "|", repr(page.evaluate("document.getElementById('authStatus').textContent")))
    page.wait_for_selector("#installButton:not([disabled])", timeout=20000)
    print("after install:", drawer_state(page))
    page.wait_for_selector("#modal:not([hidden])")
    print("install modal:", page.locator("#modalTitle").text_content(), "-", page.locator("#modalMessage").text_content())
    page.click("#modalClose")
    STATE["version"], STATE["latest"] = "2.1.318", "2.1.320"
    page.click("#checkAuthButton")
    page.wait_for_timeout(400)
    print("update offer:", drawer_state(page))
    page.click("#updateButton")
    page.wait_for_selector("#modal:not([hidden])", timeout=20000)
    print("update modal:", page.locator("#modalTitle").text_content(), "-", page.locator("#modalMessage").text_content())
    page.click("#modalClose")
    STATE["version"] = "2.1.320"
    page.click("#checkAuthButton")
    page.wait_for_timeout(400)
    print("up to date -> update row hidden:", drawer_state(page)[3])

    # --- expired sign-in banner from a failed run ---
    page.click("#closeDrawer")      # the page behind an open drawer is not clickable
    STATE["state"] = "expired"
    Path(SAMPLE).write_bytes(page.request.get(SAMPLE_URL).body())
    page.set_input_files("#file", SAMPLE)
    page.fill("#title", "Demo run")
    page.click("#convertButton")
    page.wait_for_selector("#modalActions button", timeout=10000)
    print("expired banner:", page.locator("#modalTitle").text_content(), "|",
          page.locator("#modalMessage").text_content()[:90], "| actions:",
          page.evaluate("Array.from(document.querySelectorAll('#modalActions button')).map(b=>b.textContent)"))
    page.screenshot(path=str(Path(os.environ.get("WEBTEST_OUT", "/tmp")) / "expired-banner-1280.png"), full_page=True)

    page.click("#modalActions button[data-action='0']")   # Sign in again
    page.wait_for_selector(".drawer.open")
    print("after Sign in again: drawer open =", page.evaluate("document.getElementById('drawer').classList.contains('open')"),
          "| provider =", page.locator("#provider").input_value(),
          "| sign-in steps visible =", page.evaluate("!document.getElementById('cliSteps').hidden"),
          "| pill =", page.evaluate("document.getElementById('authStatus').textContent"))

    page.click("#signInButton")
    page.wait_for_selector("#authError:not([hidden])")
    print("inline sign-in error:", page.evaluate("document.getElementById('authError').textContent"),
          "| authPanel still hidden:", page.evaluate("document.getElementById('authPanel').hidden"))
    page.click("#modalClose")
    STATE["login_error"] = False
    page.click("#signInButton")
    page.wait_for_selector("#authPanel:not([hidden])")
    page.fill("#authCode", "1234")
    page.click("#authSubmit")
    page.wait_for_selector("#modal:not([hidden])", timeout=20000)
    print("re-sign-in modal:", page.locator("#modalTitle").text_content(), "-",
          page.locator("#modalMessage").text_content(), "| actions:",
          page.evaluate("Array.from(document.querySelectorAll('#modalActions button')).map(b=>b.textContent)"))
    page.click("#modalActions button[data-action='0']")   # Retry the run
    page.wait_for_selector("#modal:not([hidden])", timeout=20000)
    print("retry modal:", page.locator("#modalTitle").text_content(), "-", page.locator("#modalMessage").text_content())
    print("stats after retry:", page.evaluate("document.getElementById('stats').textContent"))
    print("preview after retry:", page.evaluate("""() => ({src: document.getElementById('docPreview').src,
        hidden: document.getElementById('docPreview').hidden,
        sandbox: document.getElementById('docPreview').getAttribute('sandbox')})"""))
    page.click("#modalClose")

    out = Path(os.environ.get("WEBTEST_OUT", "/tmp"))
    for provider_name, shot_state in (("claude", "expired"), ("openai", None), ("stub", None), ("claude", "signed_in")):
        for width, height in ((1280, 1000), (375, 1400)):
            for scheme in ("light", "dark"):
                STATE["installed"] = True
                STATE["state"] = shot_state or "signed_in"
                STATE["version"], STATE["latest"] = "2.1.318", "2.1.320"
                shot = browser.new_page(viewport={"width": width, "height": height}, color_scheme=scheme)
                shot.route("**/auth/**", mock)
                shot.goto(URL, wait_until="networkidle")
                shot.click("#settingsButton")
                shot.wait_for_selector(".drawer.open")
                shot.select_option("#provider", provider_name)
                shot.wait_for_timeout(600)
                tokens = shot.evaluate("(() => { const s = getComputedStyle(document.documentElement);"
                                       "const g = n => s.getPropertyValue(n).trim(); return {ink:g('--ink'), muted:g('--muted'),"
                                       "panel:g('--panel'), bg:g('--bg'), neutral:g('--neutral'), neutralSoft:g('--neutral-soft'),"
                                       "ok:g('--ok'), okSoft:g('--ok-soft'), danger:g('--danger'), dangerSoft:g('--danger-soft')}; })()")
                ratios = {f"{a} on {b}": contrast(tokens[a], tokens[b])
                          for a, b in (("ink", "panel"), ("muted", "panel"), ("ink", "bg"),
                                      ("neutral", "neutralSoft"), ("ok", "okSoft"), ("danger", "dangerSoft"))}
                bad = {key: value for key, value in ratios.items() if value < 4.5}
                label = f"{provider_name}-{shot_state or 'signed_in'}"
                print(f"{label} {width}px {scheme}: AA {'all pass' if not bad else 'FAIL ' + str(bad)}")
                shot.screenshot(path=str(out / f"settings-{label}-{width}-{scheme}.png"), full_page=True)
                shot.close()

    print("ids:", sorted(set(page.evaluate("Array.from(document.querySelectorAll('[id]')).map(e=>e.id)"))))
    print("names:", sorted(set(page.evaluate("Array.from(document.querySelectorAll('[name]')).map(e=>e.name)"))))
    print("console/page errors:", errors or "none")
    browser.close()
