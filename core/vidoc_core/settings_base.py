"""Settings shared by both products.

`BaseSettings` holds only what every product needs: which provider/model to talk to and
how to transcribe. Clips-only fields live in `vidoc.settings.ClipsSettings`, documentation
only fields in `vidoc_docs.settings.DocsSettings`. Each product has its own settings file
(`VIDOC_CONFIG` for Clips, `VIDOC_DOCS_CONFIG` for Documentation) but the same VIDOC_*
environment variables are the starting values for both; a saved settings file wins over them.

A settings file written before the split - which contains every field - still loads: keys
belonging to the other product are ignored.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields

DEFAULT_CONFIG_FILES = ("vidoc-settings.json", "/data/vidoc-settings.json")
DOCS_CONFIG_FILES = ("vidoc-docs-settings.json", "/data/vidoc-docs-settings.json")

# Each product keeps its own settings file; the shared VIDOC_* environment variables
# (provider, model, CLI command, ...) fill in whatever that file does not say.

# human-friendly labels for the Settings dropdown; the values stay the same
PROVIDERS = ["stub", "ollama", "openai", "claude", "codex", "gemini", "cli"]

PROVIDER_LABELS = {
    "stub": "Offline preview (no AI)",
    "ollama": "Ollama (local model)",
    "openai": "OpenAI-compatible API",
    "claude": "Claude CLI",
    "codex": "Codex CLI",
    "gemini": "Gemini CLI",
    "cli": "Custom CLI harness",
}

WHISPER_MODELS = ["none", "tiny", "base", "small", "medium", "large-v3-turbo"]
WHISPER_LABELS = {
    "none": "Off (no captions)",
    "tiny": "Tiny - fastest, many mistakes",
    "base": "Base - quick, some mistakes",
    "small": "Small - good on most computers",
    "medium": "Medium - slow, few mistakes",
    "large-v3-turbo": "Large v3 Turbo - most accurate, slow, 1.6 GB",
}

# provider -> the settings fields that provider actually needs
PROVIDER_FIELDS = {
    "stub": [],
    "ollama": ["model", "ollama_url"],
    "openai": ["model", "base_url", "api_key"],
    "claude": ["cli_command"],
    "codex": ["cli_command"],
    "gemini": ["cli_command"],
    "cli": ["cli_command"],
}

VISION_PROVIDERS = {"ollama", "openai"}

# What each subscription CLI is started with. The prompt is piped to stdin and stdout is
# the answer. Checked against Claude Code 2.1, Codex CLI 0.179 and Gemini CLI 0.74.
CLI_COMMANDS = {
    "claude": "claude -p",
    "codex": "codex exec --skip-git-repo-check --sandbox read-only --ephemeral -",
    "gemini": "gemini --skip-trust --output-format text",
}
# defaults older versions saved that those CLIs reject
RETIRED_CLI_COMMANDS = {"codex exec -q", "codex exec", "gemini -p"}


def cli_command_for(provider: str, command: str = "") -> str:
    """The command to run for a provider. A saved command only counts when it starts the
    CLI that was picked: choosing Codex must never quietly run `claude -p`."""
    command = (command or "").strip()
    default = CLI_COMMANDS.get(provider)
    if default is None:
        return command
    if not command or command in RETIRED_CLI_COMMANDS:
        return default
    return command if os.path.basename(command.split()[0]) == provider else default


def is_hosted_openai(base_url: str) -> bool:
    """api.openai.com always needs a key; a server on your own machine usually does not."""
    return "api.openai.com" in (base_url or "")

# Every VIDOC_* variable, mapped to the field it sets. A class that does not have the
# field simply ignores the variable.
ENV_MAP = {
    "provider": "VIDOC_PROVIDER",
    "model": "VIDOC_MODEL",
    "api_key": "VIDOC_API_KEY",
    "base_url": "VIDOC_BASE_URL",
    "ollama_url": "VIDOC_OLLAMA_URL",
    "cli_command": "VIDOC_CLI",
    "style": "VIDOC_STYLE",
    "clip_chunk_chars": "VIDOC_CLIP_CHUNK_CHARS",
    "caption_accent": "VIDOC_CAPTION_ACCENT",
    "names_terms": "VIDOC_NAMES_TERMS",

    "whisper_model": "VIDOC_WHISPER_MODEL",
    "whisper_device": "VIDOC_WHISPER_DEVICE",
    "compute_type": "VIDOC_WHISPER_COMPUTE",
}


@dataclass
class BaseSettings:
    # which settings file this product reads and writes
    CONFIG_ENV = "VIDOC_CONFIG"
    CONFIG_FILES = DEFAULT_CONFIG_FILES

    # provider / model selection - identical for both products
    provider: str = "stub"
    model: str = "qwen2.5"
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    ollama_url: str = "http://localhost:11434"
    cli_command: str = "claude -p"
    # transcription - both products run Whisper over the uploaded video
    whisper_model: str = "base"
    whisper_device: str = "cpu"
    compute_type: str = "int8"
    sample_fps: float = 2.0
    names_terms: str = ""

    def config_paths(self) -> list[str]:
        return [os.environ.get(self.CONFIG_ENV, ""), *self.CONFIG_FILES,
                os.path.expanduser("~/.vidoc/settings.json")]

    def path(self) -> str:
        for candidate in self.config_paths():
            if candidate and os.path.exists(candidate):
                return candidate
        return os.environ.get(self.CONFIG_ENV) or self.CONFIG_FILES[-1]

    def save(self, path: str | None = None) -> str:
        target = path or self.path()
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w") as handle:
            json.dump(asdict(self), handle, indent=2)
        return target

    @classmethod
    def from_env(cls) -> dict:
        """The VIDOC_* variables that are set, for the fields this product has."""
        known = {field.name for field in fields(cls)}
        return {key: os.environ[variable] for key, variable in ENV_MAP.items()
                if key in known and os.environ.get(variable)}


def load(cls=BaseSettings, path: str | None = None) -> BaseSettings:
    """Defaults, then the environment, then the saved file. Saved settings win: a container
    started with VIDOC_PROVIDER=stub must still respect what was chosen in Settings."""
    target = path
    if target is None:
        for candidate in cls().config_paths():
            if candidate and os.path.exists(candidate):
                target = candidate
                break
    values = cls.from_env()
    if target and os.path.exists(target):
        try:
            with open(target) as handle:
                data = json.load(handle)
            known = {field.name for field in fields(cls)}
            values.update({key: value for key, value in data.items() if key in known})
        except Exception:
            pass
    return cls(**values)
