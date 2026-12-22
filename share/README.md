# Try vidoc

vidoc turns one long video into short, captioned clips. vidoc docs turns a screen recording into
a written guide. Both run on your own computer.

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) (or Docker on Linux).
2. Download [docker-compose.yml](https://github.com/bytethecookie/vidoc/releases/latest/download/docker-compose.yml)
   into an empty folder.
3. In a terminal in that folder: `docker compose up -d`
4. Open <http://localhost:8000> for clips or <http://localhost:8001> for documents.

It works straight away in a basic mode. For good results press **Connect an AI** and pick one:

- **Ollama** on the same computer: choose it, type the model name, save.
- **LM Studio** or another local server: choose *OpenAI-compatible API* and use
  `http://host.docker.internal:1234/v1` (with your server's port). No key needed.
- **Claude or Codex subscription**: choose it, install, sign in with your own account.

The first video downloads a speech model once. Your videos stay on your computer; only the
transcript goes to the AI you choose (vidoc docs also sends screenshots if you turn on vision).

Stop it with `docker compose down`. Add `-v` to delete its data as well.
