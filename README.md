# Papers Agent

## Contents

1. [Publication sources](#publication-sources)
2. [Why this project exists](#why-this-project-exists)
3. [Prerequisites](#prerequisites)
4. [Build and run](#build-and-run)
5. [The arXiv metadata database](#the-arxiv-metadata-database)
6. [Install the MCP server](#install-the-mcp-server)
   - [pi](#pi)
   - [Claude Code](#claude-code)
   - [OpenCode](#opencode)
   - [Codex](#codex)
7. [Install the skills](#install-the-skills)
   - [pi](#pi-1)
   - [Claude Code](#claude-code-1)
   - [OpenCode](#opencode-1)
   - [Codex](#codex-1)
8. [Available tools](#available-tools)
9. [Architecture](#architecture)
10. [More publication sources](#more-publication-sources)

## Publication sources

- [x] arXiv
- [ ] bioRxiv
- [ ] OpenReview
- [ ] DOI-based lookup via Crossref

## Why this project exists

AI coding agents are great at writing code, but when it comes to scholarly papers they hit a wall. Ask an agent to "summarize this paper" and it either lacks the tools to search arXiv, pull metadata, or follow reference chains, or it has to trawl the live arXiv API, which is slow, rate-limited, and awkward to paginate through mid-task. Meanwhile, the paper's PDF sits on disk as a wall of two-column text that is tedious to extract cleanly.

This project grew out of wanting to just say "take these papers and give me structured notes" and have it actually work. It packages scholarly paper operations — search, metadata, references, PDF text and image extraction — as MCP tools that any AI coding agent can call directly. A local arXiv metadata database keeps searches fast and unlimited, so agents can explore the literature the way researchers do: iteratively and without waiting on a remote API.

The project is intentionally small and personal, but it is open for anyone to use, contribute to, or give feedback on — issues and pull requests are welcome. It stands on the work of others, notably [arXiv](https://arxiv.org) for open metadata access and the [Kaggle arXiv dataset](https://www.kaggle.com/datasets/Cornell-University/arxiv) that powers the local database.

## Prerequisites

Install Python 3.14+ and [uv](https://docs.astral.sh/uv/). Pick your operating system:

### Linux / macOS

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Or if you use [mise](https://mise.jdx.dev/) to manage your development environment, just run the following in this directory to install Python 3.14 and uv:

```sh
mise install
```

### Windows (PowerShell)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## Build and run

Clone the repository and install dependencies:

```sh
git clone <repo-url>
cd papers-agent
uv sync
```

Smoke-test the server by running it directly (it should start and wait on stdio; `Ctrl+C` to exit):

```sh
uv run papers-agent
```

## The arXiv metadata database

The server prefers a local arXiv metadata database (with full-text search and date-range queries) over the live arXiv API when one is available. It ships with an importer for the [Kaggle arXiv dataset](https://www.kaggle.com/datasets/Cornell-University/arxiv?resource=download), a JSON-lines snapshot of the [arXiv raw metadata](https://info.arxiv.org/help/bulk_data.html).

### Download

Download the dataset from the Kaggle page above (requires a free Kaggle account).

The dataset is a weekly snapshot, not a live mirror: papers submitted after its cut-off date are missing from it. To keep the local database current, re-download the dataset every week and re-run the import (see below); anything newer is still reachable through the live arXiv API in the meantime.

### Import

```sh
uv run python -m papers_agent.sources.arxiv_backup.kaggle_import /path/to/archive.zip
```

The importer reads the JSON straight from the zip and writes into the `backup_db` path from [Configuration](#configuration). Imports are idempotent (upsert keyed on paper id, so rowids stay stable); the summary reports how many papers were new and how many updated, and records every new or changed paper in a `papers_dirty` queue. Identical re-imports touch nothing. The full agent walkthrough lives in [skills/update-database/SKILL.md](skills/update-database/SKILL.md).

### Indexing

No separate build step. The importer starts the indexer in the background when it finishes; the next tool call does the same if it finds unindexed work. Only queued (new or changed) papers are indexed — the FTS index is maintained row-by-row by triggers on `papers`, so re-imports never trigger a full rebuild. `backup_status` reports state (`ready`, `stale`, `indexing`, `unindexed`, `missing`) and progress. To index pending papers manually, e.g. when the server is not running:

```sh
uv run papers-agent-index
```

### Configuration

The search database is configured once in `~/.config/papers-agent/config.toml` and never set again:

```toml
[arxiv]
backup_db = "/path/to/backup.sqlite"
```

The config file is read directly by the server, so no environment variables are needed in your MCP server configuration.

## Install the MCP server

All agents below expect the absolute path to this checkout. Set it once so you can paste the commands as-is:

- Linux / macOS: `export PAPERS_AGENT_DIR="$(pwd)"`
- Windows PowerShell: `$PAPERS_AGENT_DIR = (Get-Location).Path`

### pi

Install globally into your pi agent:

```sh
pi mcp add papers -- uv run --directory "$PAPERS_AGENT_DIR" papers-agent
```

Verify with:

```sh
pi mcp list
```

Or add it manually to `~/.pi/agent/mcp.json` (global) or `.pi/mcp.json` (project-only):

```json
{
  "mcpServers": {
    "papers": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/papers-agent", "papers-agent"]
    }
  }
}
```

### Claude Code

```sh
claude mcp add papers -- uv run --directory "$PAPERS_AGENT_DIR" papers-agent
```

Verify with:

```sh
claude mcp list
```

Or add it manually to `~/.claude.json` (global) or `.mcp.json` (project root, shareable via git):

```json
{
  "mcpServers": {
    "papers": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/papers-agent", "papers-agent"]
    }
  }
}
```

> **Windows note:** native Windows builds of Claude Code launch MCP servers through `cmd`, so wrap the command instead:
>
> ```json
> {
>   "mcpServers": {
>     "papers": {
>       "command": "cmd",
>       "args": ["/c", "uv", "run", "--directory", "C:\\path\\to\\papers-agent", "papers-agent"]
>     }
>   }
> }
> ```

### OpenCode

OpenCode has no install command, so add the server to `~/.config/opencode/opencode.json` (global) or `opencode.json` (project):

```json
{
  "mcp": {
    "papers": {
      "type": "local",
      "command": ["uv", "run", "--directory", "/path/to/papers-agent", "papers-agent"],
      "enabled": true
    }
  }
}
```

> **Windows note:** the command array can't resolve `uv` directly on some setups; use `cmd` as the entrypoint:
>
> ```json
> {
>   "mcp": {
>     "papers": {
>       "type": "local",
>       "command": ["cmd", "/c", "uv", "run", "--directory", "C:\\path\\to\\papers-agent", "papers-agent"],
>       "enabled": true
>     }
>   }
> }
> ```

Verify by running `opencode` and checking that the `papers` server appears in `/mcp` (or the MCP section of `/status`).

### Codex

Codex has no install command either and configures MCP servers in `~/.codex/config.toml` (TOML, not JSON):

```toml
[mcp_servers.papers]
command = "uv"
args = ["run", "--directory", "/path/to/papers-agent", "papers-agent"]
```

Verify by starting `codex` and running `/mcp` — the `papers` server should be listed as connected.

## Install the skills

The repository ships companion [skills](skills/) for AI coding agents.

Skills are intentionally **not** placed in the auto-discovered project skills directory (`.agents/skills/`): they are meant to be installed into your agent, not tied to this checkout.

All agents below expect the absolute path to this checkout as `$PAPERS_AGENT_DIR` (see [Install the MCP server](#install-the-mcp-server)).

### pi

Point pi at the checkout's `skills/` directory in `~/.pi/agent/settings.json`:

```json
{
  "skills": ["/path/to/papers-agent/skills"]
}
```

### Claude Code

Claude Code loads personal skills from `~/.claude/skills/`. Symlink the skills in (a plain copy would drift out of date):

```sh
mkdir -p ~/.claude/skills
ln -s "$PAPERS_AGENT_DIR/skills/paper-summary" ~/.claude/skills/paper-summary
ln -s "$PAPERS_AGENT_DIR/skills/update-database" ~/.claude/skills/update-database
```

> **Windows note:** creating symlinks requires PowerShell running as Administrator (or Developer Mode). Alternatively, copy: `Copy-Item -Recurse "$env:PAPERS_AGENT_DIR\skills\paper-summary" "$env:USERPROFILE\.claude\skills\paper-summary"`.

### OpenCode

OpenCode loads global skills from `~/.config/opencode/skills/`, or from extra sources via the `skills` array in `opencode.json` (project) or `~/.config/opencode/opencode.json` (global) — the latter means no copying, pointing straight at the checkout:

```json
{
  "skills": ["/path/to/papers-agent/skills"]
}
```

If you already installed the skills for Claude Code, OpenCode picks up `~/.claude/skills` as a compatibility source and you don't need anything else.

### Codex

Codex reads user-level skills from `~/.agents/skills/` and follows symlinked skill directories:

```sh
mkdir -p ~/.agents/skills
ln -s "$PAPERS_AGENT_DIR/skills/paper-summary" ~/.agents/skills/paper-summary
```

## Available tools

Most tools come in `..._by_url` / `..._by_doi` pairs that do the same job and differ only in how the paper is identified. For the `url` variants the source and doi are inferred automatically, so you can pass an arXiv abstract or pdf page link straight from a search result.

| Tool | Description |
|---|---|
| `get_sources` | List the names of all registered paper sources. |
| `keyword_search` | Keyword search against a paper source (arXiv). |
| `semantic_search` | Semantic search by natural-language description (arXiv via alphaXiv embeddings). |
| `get_papers_in_date_range` | List papers from a source published within a date range. |
| `get_paper_metadata_by_url` | Fetch the metadata of a single paper by url. |
| `get_paper_metadata_by_doi` | Fetch the metadata of a single paper by doi. |
| `get_paper_references_by_doi` | Fetch the bibliography of a paper as raw reference strings. |
| `get_paper_references_by_url` | Fetch the bibliography of a paper as raw reference strings. |
| `get_paper_text_by_doi` | Return the full text extracted from a paper's pdf. |
| `get_paper_text_by_url` | Return the full text extracted from a paper's pdf. |
| `get_paper_images_by_doi` | Extract a paper's pdf images into a directory and return their file paths, named `<doi>_image_<number>.png`. |
| `get_paper_images_by_url` | Extract a paper's pdf images into a directory and return their file paths, named `<doi>_image_<number>.png`. |

