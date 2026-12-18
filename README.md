# onHarness

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white&amp;style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Flet-1.x-02569B?style=flat-square" alt="Flet 1.x">
  <img src="https://img.shields.io/badge/API-OpenAI--compatible-412991?style=flat-square" alt="OpenAI-compatible APIs">
  <img src="https://img.shields.io/badge/status-early%20development-orange?style=flat-square" alt="Early development">
</p>

A local-first coding-agent harness built from scratch in Python with a Flet
desktop app on top — driving any OpenAI-compatible model through a streaming
agent loop with tools, permissions, subagents, skills, MCP, and
session persistence.

<p align="center">
  <img src="assets/home.png" alt="onHarness desktop app" width="860">
</p>

## Architecture

```text
+----------------------------------------------------------+
|                   Host / Desktop / TUI                   |
+--------------------+----------------+--------------------+
                     |                ^
      calls / dicts  |                |  callbacks
                     v                |
+----------------------------------------------------------+
|  on_core (public API)                                    |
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
|         SessionOrchestrator & execution modules          |
|                            |                             |
|                            v                             |
|  LLM · Context · Tools · Permissions · Skills · Subagent |
+----------------------------------------------------------+
```

`on_core` is decoupled from any UI framework and exposes only `Engine` and
`Session`, exchanging plain dicts and primitives across the boundary. Frontends
manage app-level lifecycle and create conversations through `Engine`, then
operate on each conversation through its `Session` handle and callbacks, while
all internal implementation stays behind `on_core/_internal`. See
`ARCHITECTURE.md` for internal layering and `CONVENTIONS.md` for code rules.

## Features

- **Agent loop & built-in tools.** Streaming responses with `read`, `write`,
  `edit`, `glob`, `grep`, and `shell` (bounded output with overflow spill and
  cancellation).
- **Modes & permissions.** `plan` (read-only), `confirm` (workspace edits;
  shell commands, MCP calls, and outside-workspace targets ask for approval),
  and `auto` (autonomous execution under rules), with session-scoped approvals
  and live-reloaded `permissions.json` rules.
- **Opt-in web access.** Per-session **Web** toggle (off by default) enabling
  read-only `web_search` and `web_fetch` in parallel.
- **Subagents.** Isolated child sessions (`explore` read-only agent) running in
  parallel batches and returning a summary to the parent.
- **Skills, project instructions & compaction.** Workspace `AGENTS.md`,
  on-demand project/user skills (`/skill/<name>`), `@file` mentions, and
  automatic/manual context compaction.
- **MCP client.** External `stdio` / `streamable_http` / `sse` MCP servers via
  `mcp.json` or **Settings → MCP**, exposed through `mcp_list` and `mcp_call`.
- **Session persistence & Desktop UI.** Atomic JSON session persistence,
  multi-conversation tabs, streaming reasoning/tool cards, approval diffs, and an
  isolated Playwright Chromium browser.

## Getting started

Requires Python 3.11+.

```bash
python -m pip install -r requirements.txt
python -m on_desktop
```

On first launch, open **Settings → Connection** to add a provider connection
(OpenCode, DeepSeek, OpenAI, or any OpenAI-compatible endpoint). Shell command
rules can be inspected and customized in **Settings → Permissions** or directly
in `permissions.json`.

Runtime data is stored in `.on-harness/` inside the repository:

- `config.json` — connections and context limits
- `desktop.json` — window, theme, and UI preferences
- `mcp.json` — MCP servers
- `permissions.json` — shell `deny` / `confirm` rules
- `skills/`, `sessions/`, `browsers/`, `browser-profile/` — skills, saved conversations, and isolated Chromium data
