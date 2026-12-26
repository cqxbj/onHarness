# onHarness

**Harness the model. Own the loop.**

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white&amp;style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Flet-1.x-02569B?style=flat-square" alt="Flet 1.x">
  <img src="https://img.shields.io/badge/API-OpenAI--compatible-412991?style=flat-square" alt="OpenAI-compatible APIs">
  <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License">
  <img src="https://img.shields.io/badge/status-early%20development-orange?style=flat-square" alt="Early development">
</p>

onHarness is a desktop AI agent harness built from scratch. Bring your own
model and let the agent work alongside you.

*A hands-on learning project for an AI agent harness — still in early
development.*

<p align="center">
  <img src="doc_assets/home.png" alt="onHarness desktop app" width="860">
</p>

## Architecture

```text
+----------------------------------------------------------+
|                   Host / Desktop / TUI                   |
+--------------------+----------------+--------------------+
                     |                ^
   Engine / Session  |                |  events / requests
   views.*Spec       |                |  (on_core.events)
                     v                |
+----------------------------------------------------------+
|  on_core (public API: Engine, Session, events, views)    |
|                                                          |
|       +------------------------------------------+       |
|       |         Engine (app coordinator)         |       |
|       +--------------------+---------------------+       |
|                            | creates                     |
|                            v                             |
|       +------------------------------------------+       |
|       |      Session (conversation handle)       |       |
|       +------------------------------------------+       |
+----------------------------+-----------------------------+
                             |
                             v
+----------------------------------------------------------+
|  on_core/_internal                                       |
|                                                          |
|  primitives -> state -> actions/model -> input           |
|                             -> guards -> loop            |
|                            |                             |
|                            v                             |
|  LLM · Messages · Schemas · Memory · Tools · Permissions |
|  Skills · MCP · Hooks · Subagent · Queue · Persistence   |
+----------------------------------------------------------+
```

`on_core` is UI-agnostic and exposes `Engine`, `Session`, `events`, `views`,
and `__version__` from its root package. It runs a local persisted engine
(per-session ephemeral connections remain available for one-off API keys);
runtime source lives under `src/` (`src/on_core`, `src/on_desktop`, `src/assets`,
`src/main.py`) with core internals under `src/on_core/_internal`. See
[ARCHITECTURE.md](ARCHITECTURE.md) or [ARCHITECTURE.zh-CN.md](ARCHITECTURE.zh-CN.md)
for details.

## Features

- **Agent loop & tools.** Streaming agent loop with controlled built-in tools
  (files, web, checklist, tasks, skill, memory, MCP discovery, subagent) and
  uncontrolled execution tools (`shell`, `mcp_call`).
- **Modes & permissions.** `plan` (controlled read-only), `confirm` (built-in
  tools + enabled MCP servers run automatically; file writes stay in workspace;
  `shell` asks), and `trust` (runs without prompting unless a static shell
  deny/ask rule applies). Optional
  OS shell sandboxes (macOS Seatbelt, Linux Bubblewrap, Windows MXC) limit shell
  writes to the project and temp dirs.
- **Memory & skills.** User/project long-term memory, project instructions,
  and on-demand skills.
- **Subagents & hooks.** Read-only `explore` subagent and app-global lifecycle
  hooks.
- **MCP & web access.** External MCP servers and opt-in web search/fetch.
- **Desktop UI & persistence.** Multi-conversation desktop app with streaming
  transcript, settings, and atomic JSON session persistence.

## Getting started

Requires Python 3.11+.

```bash
python -m pip install -r requirements.txt
python src/main.py
# Or install editable once to run `python -m on_desktop` / `on-desktop`:
# python -m pip install -e .
```

On first launch, open **Settings → Connection** to add a provider connection
(OpenCode, DeepSeek, OpenAI, or any OpenAI-compatible endpoint). Shell command
rules can be inspected and customized in **Settings → Permissions** or directly
in `permissions.json`.

Runtime data lives in `.on-harness/` (or the platform user directory in
packaged builds): `config.json`, `desktop.json`, `mcp.json`, `permissions.json`,
`memories/`, `skills/`, and `sessions/`.

## License

MIT — see [LICENSE](LICENSE) for details.
