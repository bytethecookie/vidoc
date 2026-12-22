from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import subprocess
import urllib.error
import urllib.request

from .auth import AUTH_FAILURE_PATTERNS, CLI_PREFIX
from .settings_base import cli_command_for, is_hosted_openai


class AuthExpired(RuntimeError):
    """The CLI harness failed because its subscription sign-in is no longer valid.
    Patterns come from auth.AUTH_FAILURE_PATTERNS; they are UNVERIFIED against the
    real CLIs (see the comment there)."""
    kind = "auth"


def _snippet(text: str) -> str:
    return " ".join((text or "").split())[:300]


def looks_like_auth_failure(text: str) -> bool:
    lowered = (text or "").lower()
    return any(pattern in lowered for pattern in AUTH_FAILURE_PATTERNS)


def _image_data(path: str) -> str:
    with open(path, "rb") as handle:
        return base64.b64encode(handle.read()).decode()


def _post_json(url: str, body: dict, headers: dict | None = None) -> dict:
    """POST to a model server, turning failures into something a person can act on."""
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = _snippet(error.read().decode("utf-8", "replace"))
        raise RuntimeError(f"the model server at {url} answered HTTP {error.code}: {detail or error.reason}")
    except urllib.error.URLError as error:
        raise RuntimeError(f"could not reach the model server at {url}: {error.reason}")


class Provider:
    name = "unknown"

    def generate(self, prompt: str, images: list[str] | None = None) -> str:
        raise NotImplementedError


class StubProvider(Provider):
    """No model at all: deterministic writer, used for smoke tests and offline runs."""
    name = "stub"

    def generate(self, prompt: str, images: list[str] | None = None) -> str:
        payload = json.loads(prompt)
        lines = [f"# {payload.get('title', 'Guide')}", ""]
        for step in payload["steps"]:
            lines.append(f"## Step {step['number']}: {step['narration'][:80]}")
            for region in step["regions"][:2]:
                lines.append(f"![{region['id']}](crop:{region['id']})")
            lines.append("")
        return "\n".join(lines)


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(self, model: str = "qwen2.5", url: str = "http://localhost:11434"):
        self.model = model
        self.url = url.rstrip("/")

    def generate(self, prompt: str, images: list[str] | None = None) -> str:
        message = {"role": "user", "content": prompt}
        if images:
            message["images"] = [_image_data(path) for path in images]
        answer = _post_json(f"{self.url}/api/chat",
                            {"model": self.model, "messages": [message], "stream": False})
        return answer["message"]["content"]


class OpenAICompatibleProvider(Provider):
    name = "openai-compatible"

    def __init__(self, model: str, api_key: str, base_url: str = "https://api.openai.com/v1"):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    def generate(self, prompt: str, images: list[str] | None = None) -> str:
        content = prompt
        if images:
            content = [{"type": "text", "text": prompt}] + [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _image_data(path)}}
                for path in images
            ]
        answer = _post_json(f"{self.base_url}/chat/completions",
                            {"model": self.model, "messages": [{"role": "user", "content": content}],
                             "max_tokens": 4000},
                            {"Authorization": f"Bearer {self.api_key}"} if self.api_key else None)
        return answer["choices"][0]["message"]["content"] or ""


class CLIProvider(Provider):
    """Harness for any CLI that already authenticates with a user subscription.

    VIDOC_CLI='claude -p'  -> prompt is piped to stdin, stdout is the document.
    Also works with: codex exec -, gemini, llm, opencode run ...
    """
    name = "cli-harness"

    def __init__(self, command: str | None = None, env: dict | None = None):
        self.command = command or os.environ.get("VIDOC_CLI", "claude -p")
        self.env = env or {}

    def generate(self, prompt: str, images: list[str] | None = None) -> str:
        if images:
            raise NotImplementedError("the CLI harness path is text-only; use ollama/OpenAI for vision")
        proc = subprocess.run(
            shlex.split(self.command), input=prompt, capture_output=True, text=True,
            env={**os.environ, **self.env}, timeout=900,
        )
        output = (proc.stderr or "") + "\n" + (proc.stdout or "")
        if proc.returncode != 0:
            if looks_like_auth_failure(output):
                raise AuthExpired(f"{self.command.split()[0]} is not signed in any more: {_snippet(output)}")
            raise RuntimeError(f"{self.command} failed: {proc.stderr[-500:]}")
        if not proc.stdout.strip():
            if looks_like_auth_failure(output):
                raise AuthExpired(f"{self.command.split()[0]} returned no text (sign-in problem): {_snippet(output)}")
            raise RuntimeError(f"{self.command} produced no output")
        return proc.stdout


def availability(settings) -> str | None:
    """Returns an error message when the chosen provider cannot be reached, else None."""
    kind = (settings.provider or "stub").lower()
    if kind == "stub":
        return None
    if kind == "ollama":
        try:
            with urllib.request.urlopen(f"{settings.ollama_url.rstrip('/')}/api/version", timeout=10) as response:
                response.read()
            return None
        except Exception:
            return f"Ollama is not reachable at {settings.ollama_url}. Is it running on this machine?"
    if kind in ("openai", "openai-compatible", "litellm"):
        if not settings.api_key and is_hosted_openai(settings.base_url):
            return "OpenAI needs an API key. Add one in Settings, or point the base URL at your own model server."
        return None
    if getattr(settings, "vision", False):   # only the documentation product has it
        return "The CLI harness is text-only. Turn off grid/vision mode, or use Ollama / an OpenAI-compatible model."
    command = cli_command_for(kind, settings.cli_command)
    binary = command.split()[0] if command else ""
    if not binary:
        return "The CLI harness command is empty. Set one in Settings, for example: claude -p"
    if not (shutil.which(binary) or os.path.exists(os.path.join(CLI_PREFIX, "bin", binary))):
        return (f"'{binary}' is not installed in this container. Use Install CLI in container "
                f"(it installs into the {CLI_PREFIX} volume) or pick another provider.")
    return None


def make_provider(settings) -> Provider:
    kind = (settings.provider or "stub").lower()
    if kind == "stub":
        return StubProvider()
    if kind == "ollama":
        return OllamaProvider(settings.model, settings.ollama_url)
    if kind in ("openai", "openai-compatible", "litellm"):
        return OpenAICompatibleProvider(settings.model, settings.api_key, settings.base_url)
    if kind in ("claude", "codex", "gemini", "cli"):
        return CLIProvider(cli_command_for(kind, settings.cli_command))
    raise ValueError(f"unknown provider: {kind}")
