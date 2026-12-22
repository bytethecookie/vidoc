"""The model back ends against a real local HTTP server and real (stub) executables."""
import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from vidoc_core import providers
from vidoc_core.settings_base import BaseSettings, CLI_COMMANDS, cli_command_for


class FakeModelServer(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeModelServer.seen.append((self.path, dict(self.headers), body))
        if self.path.startswith("/broken"):
            status, answer = 404, {"error": "model 'nope' not found"}
        elif self.path == "/api/chat":       # Ollama's real response shape
            status, answer = 200, {"model": "m", "message": {"role": "assistant", "content": "from ollama"}, "done": True}
        else:
            status, answer = 200, {"choices": [{"message": {"content": "from openai"}}]}
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class ServerProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeModelServer)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        handle, cls.image = tempfile.mkstemp(suffix=".png")
        os.write(handle, b"pixels")
        os.close(handle)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        os.remove(cls.image)

    def setUp(self):
        FakeModelServer.seen.clear()

    def test_ollama_reads_the_chat_answer(self):
        self.assertEqual(providers.OllamaProvider("m", self.url).generate("hi"), "from ollama")

    def test_ollama_sends_images_the_way_ollama_wants_them(self):
        providers.OllamaProvider("m", self.url).generate("look", [self.image])
        message = FakeModelServer.seen[0][2]["messages"][0]
        self.assertEqual((message["content"], message["images"]), ("look", ["cGl4ZWxz"]))

    def test_openai_compatible_with_and_without_a_key_and_with_images(self):
        self.assertEqual(providers.OpenAICompatibleProvider("m", "", self.url).generate("hi"), "from openai")
        self.assertNotIn("Authorization", FakeModelServer.seen[0][1])
        providers.OpenAICompatibleProvider("m", "k", self.url).generate("hi", [self.image])
        self.assertEqual(FakeModelServer.seen[1][1]["Authorization"], "Bearer k")
        self.assertEqual(FakeModelServer.seen[1][2]["messages"][0]["content"][1]["image_url"]["url"],
                         "data:image/png;base64,cGl4ZWxz")

    def test_a_server_error_says_what_the_server_said(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 404.*model 'nope' not found"):
            providers.OllamaProvider("nope", self.url + "/broken").generate("hi")
        with self.assertRaisesRegex(RuntimeError, "could not reach the model server"):
            providers.OllamaProvider("m", "http://127.0.0.1:1").generate("hi")

    def test_a_key_is_only_required_for_openai_itself(self):
        self.assertIsNone(providers.availability(BaseSettings(provider="openai", base_url=self.url)))
        self.assertIn("API key", providers.availability(BaseSettings(provider="openai")))


class CliCommandTests(unittest.TestCase):
    def test_the_command_always_belongs_to_the_chosen_cli(self):
        for name, command in CLI_COMMANDS.items():
            self.assertEqual(cli_command_for(name, ""), command)
            self.assertEqual(cli_command_for(name, "some-other-cli --flag"), command)
            self.assertEqual(cli_command_for(name, f"{name} --mine"), f"{name} --mine")
        self.assertEqual(cli_command_for("codex", "claude -p"), CLI_COMMANDS["codex"])
        self.assertEqual(cli_command_for("codex", "codex exec -q"), CLI_COMMANDS["codex"])
        self.assertEqual(cli_command_for("cli", "llm -m x"), "llm -m x")

    def test_choosing_codex_really_runs_codex(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("claude", "codex"):
                path = os.path.join(directory, name)
                with open(path, "w") as handle:
                    handle.write(f"#!/bin/sh\nread line\necho \"{name}: $line\"\n")
                os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
            with patch.dict(os.environ, {"PATH": f"{directory}:{os.environ['PATH']}"}):
                settings = BaseSettings(provider="codex")       # cli_command is still the claude default
                self.assertIsNone(providers.availability(settings))
                self.assertEqual(providers.make_provider(settings).generate("hello\n").strip(), "codex: hello")


if __name__ == "__main__":
    unittest.main()
