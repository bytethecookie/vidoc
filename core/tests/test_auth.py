"""Unit tests for the CLI lifecycle helpers: per-provider status, the four
sign-in states, version/latest probing, the background install job, and the
version pin. No real Claude/Codex/Gemini is ever run - the CLIs here are tiny
shell stubs placed on a test PATH."""
import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

from vidoc_core import auth
from vidoc_core.settings_base import BaseSettings


class FakeProc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        self.stdin = FakeStdin()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass

    def terminate(self):
        pass


class FakeStdin:
    def __init__(self):
        self.data = ""

    def write(self, text):
        self.data += text

    def flush(self):
        pass


def stub_cli(directory, name, status_output, version="2.1.318", exit_code=0, sleep=0):
    path = os.path.join(directory, name)
    with open(path, "w") as handle:
        handle.write(
            "#!/bin/sh\n"
            f"sleep {sleep}\n"
            "if [ \"$1\" = \"--version\" ]; then echo '" + version + "'; exit 0; fi\n"
            "cat <<'ENDOFSTATUS'\n" + status_output + "\nENDOFSTATUS\n"
            "exit " + str(exit_code) + "\n"
        )
    os.chmod(path, 0o755)
    return path


class StubCLITests(unittest.TestCase):
    """status() against shell stubs: the four pill states, version and latest."""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="vidoc-cli-stub")
        auth.LATEST_CACHE.clear()
        self.context = patch.dict(os.environ, {"PATH": f"{self.directory}:{os.environ.get('PATH', '')}",
                                               "VIDOC_CLI_PREFIX": self.directory})
        self.context.start()

    def tearDown(self):
        self.context.stop()
        shutil.rmtree(self.directory, ignore_errors=True)

    def status_of(self, provider, output, version="2.1.318", latest="2.1.320"):
        stub_cli(self.directory, auth._binary(provider), output, version=version)
        stub_cli(self.directory, "npm", latest, version=latest)
        return auth.status(BaseSettings(provider="stub"), provider)

    def test_not_installed_state(self):
        result = auth.status(BaseSettings(provider="stub"), "claude")
        self.assertEqual(result["state"], "not_installed")
        self.assertFalse(result["installed"])
        self.assertIn("Install CLI in container", result["message"])

    def test_signed_in_state_and_version(self):
        result = self.status_of("claude", '{"loggedIn": true, "method": "claude"}')
        self.assertEqual(result["state"], "signed_in")
        self.assertTrue(result["signed_in"])
        self.assertEqual(result["version"], "2.1.318")
        self.assertEqual(result["latest"], "2.1.320")
        self.assertTrue(result["update_available"])

    def test_signed_out_state(self):
        result = self.status_of("claude", '{"loggedIn": false, "method": null}')
        self.assertEqual((result["state"], result["signed_in"]), ("signed_out", False))
        self.assertIn("Sign in", result["message"])

    def test_session_expired_state(self):
        for provider, output in (
            ("claude", '{"loggedIn": false, "error": "token expired"}'),
            ("codex", "401 Unauthorized: refresh token expired"),
        ):
            result = self.status_of(provider, output)
            self.assertEqual((provider, result["state"]), (provider, "expired"), result["detail"])
            self.assertIn("expired", result["message"].lower())

    def test_a_signed_in_account_is_not_expired_because_its_id_contains_401(self):
        result = self.status_of("claude", '{"loggedIn": true, "orgId": "9c40-1401-4037"}')
        self.assertEqual(result["state"], "signed_in")

    def test_codex_wording(self):
        self.assertEqual(self.status_of("codex", "Not logged in")["state"], "signed_out")
        self.assertEqual(self.status_of("codex", "Logged in using ChatGPT")["state"], "signed_in")

    def test_gemini_is_read_from_its_saved_login_and_explains_the_terminal_step(self):
        clean = {name: "" for name in auth.GEMINI_KEY_VARIABLES}
        with patch.dict(os.environ, {**clean, "GEMINI_CLI_HOME": self.directory}):
            result = self.status_of("gemini", "")
            self.assertEqual(result["state"], "signed_out")
            self.assertIn("docker exec", result["message"])
            self.assertIn("docker exec", auth.start_login("gemini")["error"])
            os.makedirs(os.path.join(self.directory, ".gemini"))
            open(os.path.join(self.directory, ".gemini", "oauth_creds.json"), "w").close()
            self.assertEqual(self.status_of("gemini", "")["state"], "signed_in")

    def test_device_sign_in_returns_the_link_and_the_code(self):
        path = os.path.join(self.directory, "codex")
        with open(path, "w") as handle:       # waits for the browser, like the real one
            handle.write("#!/bin/sh\nprintf 'Sign in with a device code\\n\\033[94mhttps://example.test/codex/device\\033[0m\\n'\n"
                         "sleep 0.5\nprintf '  \\033[94mABCD-12345\\033[0m\\n'\nsleep 3\n")
        os.chmod(path, 0o755)
        result = auth.start_login("codex")
        self.assertEqual((result.get("url"), result.get("device_code")),
                         ("https://example.test/codex/device", "ABCD-12345"), result)

    def test_up_to_date_has_no_update_offer(self):
        result = self.status_of("claude", '{"loggedIn": true}', version="2.1.320", latest="2.1.320")
        self.assertFalse(result["update_available"])

    def test_latest_failure_is_null_and_cached(self):
        counter = os.path.join(self.directory, "npm-calls")
        stub_cli(self.directory, "claude", '{"loggedIn": true}')
        npm = os.path.join(self.directory, "npm")
        with open(npm, "w") as handle:
            handle.write("#!/bin/sh\nn=$(cat %s 2>/dev/null || echo 0); n=$((n+1)); echo $n > %s\n"
                         "echo 2.1.320\n" % (counter, counter))
        os.chmod(npm, 0o755)
        first = auth.status(BaseSettings(), "claude")
        second = auth.status(BaseSettings(), "claude")
        self.assertEqual((first["latest"], second["latest"]), ("2.1.320", "2.1.320"))
        self.assertEqual(int(open(counter).read().strip()), 1, "latest should be cached, not re-fetched")
        auth.LATEST_CACHE["missing-package"] = (None, time.time())
        self.assertIsNone(auth.npm_latest("missing-package"))

    def test_a_hanging_cli_does_not_block_the_page(self):
        stub_cli(self.directory, "claude", "no output", sleep=12)
        stub_cli(self.directory, "npm", "2.1.320")
        started = time.time()
        result = auth.status(BaseSettings(), "claude")
        elapsed = time.time() - started
        self.assertLess(elapsed, 10, f"status took {elapsed:.1f}s")
        self.assertTrue(result["installed"])
        self.assertEqual(result["state"], "unknown")

    def test_non_cli_provider_reports_not_cli(self):
        self.assertEqual(auth.status(BaseSettings(provider="stub"), "ollama")["state"], "not_cli")


class InstallJobTests(unittest.TestCase):
    def setUp(self):
        # a background install job left running by a previous test would be reused by
        # start_install and make these assertions depend on test order
        auth.JOBS.clear()
    def test_install_command_targets_the_cli_volume_and_honours_the_pin(self):
        with patch.dict(os.environ, {"VIDOC_CLI_VERSION_CLAUDE": "2.1.318"}):
            command = auth.install_command("claude")
        self.assertEqual(command, "npm install -g --prefix /opt/cli @anthropic-ai/claude-code@2.1.318")
        self.assertIn("@latest", auth.install_command("codex"))
        self.assertIn("@9.9.9", auth.install_command("gemini", "9.9.9"))
        self.assertEqual(auth.version_pin("gemini"), "latest")

    def test_install_runs_as_a_job_and_reuses_a_running_one(self):
        self.assertEqual(auth.start_install("nope"), {"error": "no known install command for provider 'nope'"})
        with patch.dict(auth.INSTALL_PACKAGES, {"claude": "fake-package"}), \
             patch.object(auth, "install_command", lambda provider, version=None: "sleep 0.5; echo ok"), \
             patch.object(auth, "installed", lambda provider: True):
            started = auth.start_install("claude")
            self.assertEqual(started["state"], "running")
            again = auth.start_install("claude")
            self.assertEqual(again["job"], started["job"])
            self.assertTrue(again.get("reused"))
            final = None
            for _ in range(120):
                final = auth.install_status(started["job"])
                if final["state"] != "running":
                    break
                time.sleep(0.05)
        self.assertEqual(final["state"], "done")
        self.assertGreaterEqual(final["seconds"], 0.5)
        self.assertIn("claude installed at", final["message"])

    def test_failed_install_keeps_only_a_short_tail(self):
        with patch.object(auth, "install_command", lambda provider, version=None:
                         "for i in 1 2 3 4 5 6 7 8; do echo line$i; done; exit 1"), \
             patch.object(auth, "installed", lambda provider: False):
            started = auth.start_install("claude")
            final = None
            for _ in range(120):
                final = auth.install_status(started["job"])
                if final["state"] != "running":
                    break
                time.sleep(0.05)
        self.assertEqual(final["state"], "failed")
        self.assertEqual(len(final["tail"].splitlines()), 6)
        self.assertIn("line8", final["tail"])
        self.assertIn("error", auth.install_status("missing"))

    def test_fake_install_mode_writes_a_stub_cli(self):
        directory = tempfile.mkdtemp(prefix="vidoc-fake-install")
        try:
            with patch.object(auth, "FAKE_INSTALL_SECONDS", 0.3), \
                 patch.object(auth, "CLI_PREFIX", directory):
                started = auth.start_install("claude")
                final = None
                for _ in range(100):
                    final = auth.install_status(started["job"])
                    if final["state"] != "running":
                        break
                    time.sleep(0.05)
            self.assertEqual(final["state"], "done", final["message"])
            stub = os.path.join(directory, "bin", "claude")
            self.assertTrue(os.access(stub, os.X_OK))
            with patch.dict(os.environ, {"PATH": f"{directory}/bin:{os.environ.get('PATH', '')}",
                                         "VIDOC_CLI_PREFIX": directory}), \
                 patch.object(auth, "npm_latest", lambda package: None):
                result = auth.status(BaseSettings(provider="stub"), "claude")
            self.assertEqual((result["state"], result["version"]), ("signed_out", "0.0.1"))
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_status_is_per_provider_and_timeouts_are_bounded(self):
        self.assertLessEqual(auth.STATUS_TIMEOUT, 5)
        self.assertLessEqual(auth.VERSION_TIMEOUT, 5)
        self.assertLessEqual(auth.LATEST_TIMEOUT, 5)
        self.assertLessEqual(auth.LOGIN_TIMEOUT, 8)


class CodeSubmissionTests(unittest.TestCase):
    def test_code_submission_does_not_block_and_status_is_pollable(self):
        session = {"id": "s1", "proc": FakeProc(), "url": "https://example.com/login",
                   "output": "", "finished": False, "code": None}
        auth.SESSIONS["s1"] = session
        try:
            answer = auth.submit_code("s1", "4242")
            self.assertEqual(answer["state"], "waiting")
            self.assertEqual(session["proc"].stdin.data, "4242\n")
            self.assertEqual(auth.login_status("s1")["state"], "waiting")
            session["finished"], session["code"] = True, 0
            done = auth.login_status("s1")
            self.assertEqual((done["state"], done["ok"], done["message"]), ("done", True, "Signed in."))
            session["code"] = 1
            self.assertEqual(auth.login_status("s1")["message"], "The CLI rejected the code.")
            self.assertIn("error", auth.login_status("gone"))
        finally:
            auth.SESSIONS.pop("s1", None)


if __name__ == "__main__":
    unittest.main()
