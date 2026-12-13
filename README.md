# On Harness

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white&amp;style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Flet-1.x-02569B?style=flat-square" alt="Flet 1.x">
  <img src="https://img.shields.io/badge/API-OpenAI--compatible-412991?style=flat-square" alt="OpenAI-compatible APIs">
  <img src="https://img.shields.io/badge/status-early%20development-orange?style=flat-square" alt="Early development">
</p>

A local-first coding-agent harness built from scratch in Python with a Flet
desktop app on top — driving any OpenAI-compatible model through a streaming
agent loop with tools, permissions, sandboxing, subagents, skills, MCP, and
session persistence.

<p align="center">
  <img src="assets/home.png" alt="On Harness desktop app" width="860">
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
|               Session runtime & Agent loop               |
|                            |                             |
|                            v                             |
|   LLM · Context · Tools · Policy · Skills · Subagents    |
+----------------------------------------------------------+
```

`on_core` is decoupled from any UI framework and exposes only `Engine` and
`Session`, exchanging plain dicts and primitives across the boundary. Frontends
manage app-level lifecycle and create conversations through `Engine`, then
operate on each conversation through its `Session` handle and callbacks, while
all internal implementation stays behind `on_core/_internal`.

## What's already working

- **Agent loop & built-in tools.** Streaming responses with `read`, `write`,
  `edit`, `glob`, `grep`, and `shell` (with bounded output and cancellation).
- **Opt-in web access.** Per-session **Web** toggle (off by default) enabling
  read-only `web_search` and `web_fetch` in parallel.
- **Permissions & shell sandbox.** `build` (implementation) and `plan`
  (read-only) modes, outside-workspace confirmation, destructive command
  prompts, and macOS seatbelt sandboxing (`require` by default).
- **Subagents.** Isolated child sessions (`explore` read-only agent) running in
  parallel batches and returning a single report to the parent.
- **Skills, project instructions & compaction.** Workspace `AGENTS.md`,
  on-demand project/user skills (`/skill/<name>`), `@file` mentions, and
  automatic/manual context compaction.
- **MCP client.** Connect external MCP servers (`stdio`, `streamable_http`,
  `sse`) configured via `mcp.json` or **Settings → MCP**, exposed to the model
  through cache-friendly `mcp_list` / `mcp_call` tools (build mode with
  per-server approval).
- **Session persistence.** Atomic JSON persistence for primary conversations,
  tabs, history, usage, and transcripts, restored automatically on launch.
- **Desktop UI.** Declarative Flet app supporting multiple concurrent
  conversations per window, streaming reasoning/tool cards, approval diffs,
  a managed Playwright Chromium browser, and in-app settings.

## Getting started

Requires Python 3.11+.

```bash
python -m pip install -r requirements.txt
python -m on_desktop
```

On first launch, open **Settings → Connection** and add a named connection:
pick a provider preset (OpenCode, DeepSeek, OpenAI, or Custom), then set the
model, API key, and optional `base_url`. Several connections can stay saved at
once; each conversation picks its provider and model from the chip in the
composer, and new conversations use the default connection.

When running from the checkout, all user files live in the project-local
`.on-harness/` directory (git-ignored), so development never touches installed
app data. Packaged builds use `~/.on-harness/` (macOS/Linux) or
`%APPDATA%\.on-harness\` (Windows):

- `config.json` — connections (provider, base URL, model, API key), context limits, and shell sandbox mode (`config.example.json`)
- `desktop.json` — window, theme, and workspace (`on_desktop/desktop.example.json`)
- `mcp.json` — MCP server definitions (`mcp.example.json`)
- `skills/` and `sessions/` — user-level skills and saved conversations
- `browsers/` and `browser-profile/` — managed Playwright Chromium binary (downloaded on demand) and isolated browser profile

To build a macOS app bundle (requires Xcode):

```bash
flet build macos
```

### Managed Chromium browser

The **Browser** entry launches a dedicated Playwright-managed Chromium runtime
(macOS, Windows, and Linux) rather than attaching to system browsers:

- **On-demand Chromium binary:** Downloaded once from the Browser page into
  `.on-harness/browsers/` (checkout) or `~/.on-harness/browsers/` /
  `%APPDATA%\.on-harness\browsers\` (packaged builds).
- **Isolated browser data:** All HTTP cache, `localStorage`, IndexedDB, and
  cookies (including `HttpOnly` login sessions) live exclusively inside
  `.on-harness/browser-profile/` (checkout) or `~/.on-harness/browser-profile/`
  / `%APPDATA%\.on-harness\browser-profile\` (packaged builds) — completely
  separate from Safari, Chrome, Edge, or Firefox.
- **Full cleanup:** Click **Clear** in the Browser toolbar (or **Clear data**)
  to close Chromium and completely wipe `browser-profile/` with zero leftover
  cache, cookies, or login state. You can also reveal or delete the folder
  directly after closing the browser.
