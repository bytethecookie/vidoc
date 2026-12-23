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

## Use it from an AI agent

Skip this if you only use the pages. If you have AI agents (Claude, Codex, "digital employees") that
support MCP, give them this address:

    http://localhost:8002/mcp

For example, in Claude Code: `claude mcp add --transport http vidoc http://localhost:8002/mcp`.
An agent that runs in its own container uses `http://host.docker.internal:8002/mcp`.

Then ask for what you want: "Make three vertical clips about pricing from C:\Users\Sam\Videos\talk.mp4,
with our green #22c55e", or "Write a runbook from this recording". The agent can choose the caption
style, colour, position, shape and format, and look at a preview first.

The agent can hand over a video in three ways:

- **A link** to a video file, also on your own network.
- **A path on your computer.** vidoc cannot open it by itself, so it gives the agent a command that uploads it.
- **A shared folder** (optional). Create a file called `.env` next to `docker-compose.yml` with one line, then
  run `docker compose up -d` again. vidoc can read that folder but never change it.

      VIDOC_FOLDER=C:/Users/Sam/Videos

Putting a video in the folder does not start anything; an agent still has to ask.

Agents can start work and read results. They cannot delete runs, change settings or sign in. The work
uses whichever AI you connected on the two pages.

## Stop it

Stop it with `docker compose down`. Add `-v` to delete its data as well.
