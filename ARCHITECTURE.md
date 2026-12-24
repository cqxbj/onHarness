# onHarness Architecture & Onboarding Guide

> A concise guide walking from **agent fundamentals** and **end-to-end flow**
> to **directory layering and core design**.
> 中文版见 [ARCHITECTURE.zh-CN.md](ARCHITECTURE.zh-CN.md).

## Contents

- [0. What an Agent Is](#0-what-an-agent-is)
- [1. What ReAct Is (How an Agent Works)](#1-what-react-is-how-an-agent-works)
- [2. Full System Flow](#2-full-system-flow)
- [3. Directory Layering: Public vs Internal](#3-directory-layering-public-vs-internal)
- [4. Core Agent Concepts & Design by Layer](#4-core-agent-concepts--design-by-layer)
- [5. Getting Started & Code Conventions](#5-getting-started--code-conventions)

---

## 0. What an Agent Is

An LLM on its own does only one thing: **given text, it predicts the next text.** It holds no conversation memory across requests, cannot inspect local files, and cannot run commands.

Turning that text predictor into a capable **Agent** comes down to three building blocks: **`Agent = Model + Context + Tool`**.

```text
   Context (what the model sees) ──▶ Model (reasons) ──▶ Tool (lookup / act)
         ▲                                                      │
         └──────────── feed real observations back ─────────────┘
```

- **Model (the brain)**: A stateless reasoning engine that decides the next action—or gives the final answer—purely from what sits in front of it.
- **Context (working memory & state)**: Everything sent on each call—system instructions, history, tool results, live status, and the tool schemas shown to the model. Everything later on **message history, compaction, Prompt Caching, and long-term memory** exists to manage this piece well.
- **Tool (the hands)**: Consists of two halves—**the context-facing schema** (name, description, and parameter spec) so the `Model` knows what exists and can emit a **`tool call`**, paired with **the local implementation** inside the harness that actually checks location, fetches weather, edits files, or runs commands once called. Everything later on **Tool Use, MCP plugins, and Tool Permission** governs how those two halves connect and stay safe.

> **The whole guide in one sentence**: **`Model + Context + Tool` is the skeleton of an agent—in code, `input/` keeps ordered messages (`Messages`) and static tool schemas (`tool_schemas`) cleanly separate and sends them together to the `Model`, where the provider merges those tool schemas into the same underlying prompt context (sharing one token window and KV prefix). Every other layer exists to keep these three working reliably.** Section 1 shows how they move together in a loop.

## 1. What ReAct Is (How an Agent Works)

With `Model + Context + Tool` in place, the core execution pattern that coordinates them is **ReAct (Reasoning + Acting)**: instead of guessing in one shot, the model repeats three steps:

<p align="center">
  <img src="assets/react-loop.svg" alt="ReAct loop: Reason → Act → Observe" width="560">
</p>

- **Reason**: Inspect what is known so far and decide whether to gather/change something or reply.
- **Act**: Call a tool to actually carry out the step (such as checking location, fetching weather, searching nearby cafes or exhibitions, or writing a plan file).
- **Observe**: Feed the real tool output back into context for the next **Reason** step.

The loop ends when **Reason** judges that **no further action is needed** (in code: no more tool calls — or when a step limit / truncation is hit).

> **One running example throughout this guide**: Getting ready on a Saturday in **Shanghai**, you start with one simple question: **"Should I bring an umbrella today?"**
> - Round 1: **Reason** thinks *"I need to know which city they're in first"* → **Act** checks location → **Observe** sees **Shanghai**.
> - Round 2: **Reason** thinks *"now check today's weather in Shanghai"* → **Act** checks weather → **Observe** sees *"moderate rain this afternoon"*.
> - Round 3: **Reason** has enough info and needs no more tools → replies: **"Expect rain in Shanghai this afternoon — bring an umbrella."**
>
> You then follow up: **"Since it's raining, make me a weekend plan and write it to `plan.md`"** — the rest of this guide traces this single multi-turn flow from end to end.

Everything wrapped around the model — **preparing context, checking
permissions, queuing input, and persisting state** so this ReAct loop runs
reliably — is the **Harness**. Four practical problems drive the rest of the
design:

- **Finite context**: location, hourly weather payloads, plus multi-turn venue screening and itinerary tweaks grow the history → compaction, lazy loading, and avoiding re-computing earlier messages (Prompt Cache).
- **Side effects**: read-only location, weather, cafe, and exhibition lookups run freely, while writing `plan.md` or running shell commands mutates real files → permission gates and human confirmation.
- **Impatient input**: while it's checking weather or tailoring spots to your tastes, you might ask *"will it rain tomorrow too? keep the metro hops short"*, hit stop, or open another window for work messages → queues, cancellation, and session isolation.
- **State needs persistence**: this weekend plan chat, model choice, and the Shanghai outing habits accumulated across weekends (ready for future trips) must save and restore cleanly across runs.

## 2. Full System Flow

Tracing Section 1's **"Shanghai Weather → Rainy-Day Weekend Plan"** from start to finish, the whole system runs in **5 clear stages**:

```text
1. Start base                             (on_core/engine.py · state/ · primitives/)
   Frontend starts Engine, loads global config, long-term memory, skill index, and safety rules, and connects external MCP servers (location / weather / maps & exhibitions).

2. Open session (prepare inputs & bridge) (on_core/session.py · loop/session_orchestrator.py · input/ · loop/session_bridge.py)
   Engine creates an isolated Session, feeds state/'s skill index and memory snapshot into input/ to build the initial system prompt,
   initializes Messages and static tool_schemas, and binds the session bridge (loop/session_bridge.py).

3. Parse, queue & start                   (input/commands.py · loop/queue.py · loop/session_orchestrator.py)
   You ask "Should I bring an umbrella today?" → commands router intercepts / commands and validates @ files → TurnQueue queues to avoid races → SessionOrchestrator starts run_turn.

4. Turn loop: run_turn                    (loop/turn.py · input/ · model/ · guards/ · actions/)
   Append the question & current status into Messages, then run the ReAct loop (until final reply or step limit):

   loop:
     1) Check size: compact older messages if near the limit (input/messages.py)
     2) Reason    : send ordered Messages (input/messages.py) + static tool_schemas (input/tool_schemas.py) via LLMClient (model/llm.py) to Model
        · Model returns a reply (reasoning/text + optional tool calls) and a stop reason, saved to Messages:
          ├── no tool calls (or truncated) → exit loop and return final reply!
          └── has tool call(s) (name + args) → keep going below
     3) Act       : tool_dispatch runs safety checks (guards/), then executes the local tool(s) (actions/)
     4) Observe   : append real tool outputs back into Messages → jump back to top of loop

   How our 3 rounds walk through this loop:
     · Round 1: Model returns a location tool call → Act runs it → Observe writes "Shanghai" into Messages
     · Round 2: Model returns a weather tool call  → Act runs it → Observe writes "moderate rain" into Messages
     · Round 3: Enough info — Model replies "Expect rain in Shanghai this afternoon — bring an umbrella" (no tool call) → exit loop

5. Wrap up & save                         (loop/session_orchestrator.py · loop/session_models.py · loop/session_store.py · primitives/)
   After run_turn returns, the session goes idle (ready for follow-ups like "Since it's raining, make a weekend plan and write plan.md");
   in local mode, the frontend calls Engine to encode a snapshot and loop/session_store.py writes it atomically via primitives/persistence.py.
```

> **What gets sent to the `Model` on every step**: Each request packs two distinct artifacts from `input/` side by side — **the chronological `Messages` list** (leading `system prompt` with core rules, skill index, project rules, memory snapshot + prior replies & tool results + this turn's prompt & status) + **the static `tool_schemas` sheet** (projected directly from `actions/tools`: names, descriptions, and parameter schemas only—never executable code); under the hood at the provider, those tool schemas are folded into the same context window sent to the model.

## 3. Directory Layering: Public vs Internal

The repository has three main parts: `on_core/` (the headless agent core),
`on_desktop/` (the Flet desktop app calling only `on_core`'s root API), and
`tests/` (including automated architecture and boundary checks).

Focusing on `on_core/`, it draws one hard line between its **public surface**
and its **internal implementation**: frontends import exclusively from the root
package, while the core layers live inside `_internal/` across **seven layers
arranged in a strict six-rank downward-only DAG**. A self-contained
`_internal_browser_use/` package beside `_internal/` owns Browser Use (managed
Chromium runtime, `browser` tool, prompts, and the standalone in-memory
`BrowserSession` runtime):

```text
on_core/
  __init__.py                 # Only public entry: Engine / Session / BrowserSession / events / views / __version__
  engine.py · session.py      # App control plane & per-conversation handle
  browser_session.py          # Public Browser Use session facade
  events.py · views.py        # Public events & strongly typed data contracts
  _internal_browser_use/      # Standalone Browser Use package (runtime + browser tool + session)
  _internal/                  # Private implementation (frontends must never import; strict downward-only DAG)
    loop/                     # [Rank 5] Orchestration & loop (session_environment / session_orchestrator / queue / turn / tool_dispatch / subagent / session_* / session_bridge)
    guards/                   # [Rank 4] Pure guardrails (permissions_decision / permissions_rules / permissions_store / hooks)
    input/                    # [Rank 3] Input parsing & model context assembly (commands / messages / tool_schemas / prompt / agent)
    actions/                  # [Rank 2] Capabilities & actions (tools/ built-ins · mcp external tools; peer to model)
    model/                    # [Rank 2] Stateless provider adapter (llm; peer to actions)
    state/                    # [Rank 1] Business state & shared contracts (config / memory / skills / todo / constants / types)
    primitives/               # [Rank 0] Domain-agnostic OS/disk primitives (persistence / shell_env; stdlib-only)
```

**How the 7 internal layers map to Section 2's stages:**

| Layer | Rank | Stage | One-Line Focus |
| --- | --- | --- | --- |
| `loop/` | Rank 5 | 2 / 3 / 4 / 5 | Session state, queuing, ReAct loop, tool dispatch, session bridge, archive encode/store |
| `guards/` | Rank 4 | 4 | Pure guardrails: permission gates and pre-execution lifecycle hooks (no session bridge or command router) |
| `input/` | Rank 3 | 2 / 3 / 4 | User input parsing (`/` commands & `@file`) + model input assembly (`Messages`, direct `tool_schemas`, prompts, profiles) |
| `actions/` | Rank 2 | 4 | Built-in tools (schema & handler together in one file) and MCP runtime; independent peer to `model/` |
| `model/` | Rank 2 | 4 | Stateless provider requests, streaming parse, model discovery, quota; independent peer to `actions/` |
| `state/` | Rank 1 | 1 / 2 / 4 | Business state & cross-session assets (config, memory, skills, todos) plus shared leaf types |
| `primitives/` | Rank 0 | 1 / 5 | Domain-agnostic primitives: `.on-harness/` paths & atomic writes (single disk outlet) + login-shell env snapshot |

Four structural invariants:

1. **Strict one-way DAG**: Frontends import only from `on_core`; the seven layers depend strictly downward (`loop(5) → guards(4) → input(3) → actions(2) / model(2) → state(1) → primitives(0)`). `actions/` and `model/` are independent peers, and `input/tool_schemas.py` reads tool specs directly from `actions/tools` with zero split files and zero cycles.
2. **Domain formats vs. low-level primitives**: Each domain module owns its own schema, validation, and store (`config`, `memory`, `skills`, `mcp`, `permissions_rules` / `permissions_store`, `session_store`), while every physical disk write routes through `primitives/persistence.py`.
3. **Defaults vs. live state**: `config.json` governs defaults for new sessions; `session.json` pins each chat's own state; per-session ephemeral connections never touch disk.
4. **Pure policy vs. side effects**: Permission evaluation is pure; prompting, tool execution, and disk writes happen in upper layers.

## 4. Core Agent Concepts & Design by Layer

> Following the directory map in Section 3 strictly from top to bottom, this
> section explains the **foundational agent concepts and engineering trade-offs**
> behind each layer. See `on_core/{engine,session,events,views}.py` for exact
> API signatures.

### 4.1 Public Facade (`on_core/` root)

**Core idea: Build a headless runtime with zero UI dependencies—wrapping Section 0's `Model + Context + Tool` control plane and Section 1's state retention & session isolation into a UI-agnostic public surface.**

A well-designed agent core should never depend on a specific UI toolkit —
desktop apps, TUIs, scripts, and tests should all drive it through the exact
same contract in Section 2 Stages 1–2.

- **Control plane vs. conversation handle**: App-wide shared assets (config, connections, permission rules, memories, external tools) live on `Engine`; per-conversation controls live on `Session`. Each `Session` follows a strict one-way lifecycle (`created → started → closed`) and cannot be reused once closed, preventing stale state leaks.
- **Persistent storage vs. temporary connections**: The Engine is always disk-backed; per-session connection overrides can stay ephemeral:

| Mode | Entry Point | Disk I/O | Use Case |
| --- | --- | --- | --- |
| **Local** | `Engine(data_dir=None)` | Yes | Daily desktop use; config, extensions, and sessions persist |
| **Per-session ephemeral connection** | `create_session(ws, connection=...)` / `set_ephemeral_connection(...)` | No | Try a temporary API key for a Saturday Shanghai weather-and-outing chat without ever writing secrets to config or archives |

- **Resource ownership boundary**: `SessionEnvironment` is the single Engine-scoped handoff to a session (`paths`, `config_store`, `hooks`, `mcp_manager`; child sessions drop MCP). Everything session-local — archive state, selection/LLM client, messages, tools, todo, queue/bridge, derived outputs/skills/memory paths — is owned by the session. Regular files (skills, memory records, permission rules, MCP config parsing) are stateless modules called with explicit paths; Engine owns their change listeners/caches.

- **Contract isolation, session bridge & domain subscriptions**: Public read views, input specs, typed events, and host interaction handlers (`on_event` / `on_confirm` / `on_ask_user` passed to `Session.start`) are all exposed cleanly at the root so internals never leak into frontends. When app-global domains change, `Engine.subscribe` sends only the changed domain name so UI panels re-fetch cleanly, with subscriber errors isolated from core writes.

### 4.2 Orchestration & Loop (`_internal/loop/`)

**Core idea: As Section 0 notes, the `Model` is stateless on its own; this layer powers Section 1's ReAct loop and Section 2 Stages 2–5, turning isolated calls into a reliable, interruptible agent runtime.**

- **Session isolation & safe-boundary sync**: Users often keep multiple chats open (for instance, building a rainy-day Jing'an weekend plan in one pane while replying to work messages in another), each with its own model, context window, and temporary grants. Each chat gets its own isolated `SessionOrchestrator` — switching models inside this weekend chat never mutates global defaults or other chats. **Settings remain editable even while weather or itinerary suggestions are streaming (busy)**: the new choice appears immediately in read snapshots, while the underlying client rebinds only at the next safe idle boundary so an active stream is never swapped mid-flight.
- **Async queuing & batching**: Human-agent collaboration is asynchronous — while the model is still fetching cafe hours and exhibition schedules near Jing'an, the user might send `"Oh, will it rain tomorrow too? Keep the metro hops short"`, a `/` command, or a stop. An input queue serializes these events cleanly: queued follow-ups wait their turn without interrupting, consecutive plain prompts batch together, slash commands split batches, and stopping keeps queued inputs intact by default.
- **How `loop/` drives message history (adding, mutating, and rolling back)**: `Messages` in `input/` (Section 4.4) is purely a data container — **`loop/` owns every lifecycle write to it**:

```text
[1. At session start]  session orchestrator creates Messages (with 1 leading system prompt) or restores from disk,
                       and grabs static tool schemas from input/tool_schemas (primary vs. subagent)

[2. Before the loop]   turn appends this turn's user message(s) + 1 dynamic status note

[3. Each loop step]    turn updates Messages in order:
                       · near limit   → compact older messages and ensure status stays present
                       · model reply  → record token/cache stats and append the assistant message
                       · tools finish → tool_dispatch appends real tool results to Messages

[4. Error cleanup]     if an error hits before any assistant reply → undo Step 2 (user cancel keeps it)
```

- **Making ReAct reliable in production**: A naive `while True` loop fails quickly in real tasks. Production orchestration adds four safeguards:
  - **Step budgets**: Every turn caps iterations to prevent infinite loops, returning gracefully so the user can follow up.
  - **Overflow protection**: Proactively compacts history near the soft threshold, and reactively compacts + retries once if the provider still reports an overflow.
  - **Truncation handling**: Length limits or content filters exit cleanly rather than executing half-formed tool calls.
  - **Clean rollback**: Ordinary errors before any assistant reply roll back the pending user turn so history stays clean.
- **Tool concurrency & output spilling**: Grounded in Section 1's `Act` phase and *finite context* constraint — models frequently request multiple actions at once. Read-only lookups (fetching Shanghai's 48-hour forecast, cafe opening hours, nearby exhibition times, and walking distance together) run concurrently for speed while appending results in the model's original order; side-effecting actions (creating or updating `plan.md`) stay strictly sequential. If a weather or event API dumps tens of thousands of characters of full-week hourly meteorological data plus dozens of seasonal exhibition listings and reviews, cramming it straight into `Messages` would overflow the window, so spilling writes huge payloads to a file and puts only a concise summary and path into `Messages`.
- **Subagents (context isolation)**: Also serving the *finite context* constraint — reshaping a rainy weekend involves heavy local filtering (e.g. scanning reviews and transit links across 6 quiet cafes and 4 nearby indoor exhibits or bookstores around Jing'an to find the smoothest pairing). Spawning a subagent isolates all those noisy reviews and listing snippets in a temporary child session (with the read-only `SUBAGENT_TOOL_SCHEMAS`), which disappears when done and returns only the cleanest plan to the parent conversation while snapshotting the parent's live connection/model into an isolated child client and rolling up usage stats.
- **Session bridge & session archiving (`session_bridge` · `session_models` · `session_store`)**: Frontend event streams, confirmation prompts, and `ask_user` hooks route through `loop/session_bridge.py` so lower guardrails and tools stay completely frontend-free. `session_models.py` handles pure in-memory archive encoding/decoding, while `session_store.py` persists records via `primitives/persistence.py` in strict crash-safe order (**write record before updating index on save; update index before deleting record on delete**).

### 4.3 Guardrails (`_internal/guards/`)

**Core idea: Implements Section 0's Tool Permission, Section 1's *side-effect safety* challenge, and the gate before `Act` in Section 2 Stage 4 — the more autonomous an agent is, the harder its permission gates, human approval, and pre-execution vetoes must hold as pure guardrails free of UI and command routing.**

- **Human-in-the-Loop permission gates**: Round 1's location/weather lookups and Turn 2's read-only actions (searching cafes and checking exhibition hours) can run automatically, whereas writing `plan.md` on your Desktop (or running a shell command) mutates real files and requires graduated control rather than all-or-nothing access. Three modes (`plan` strictly read-only / `confirm` ask on writes / `auto` autonomous) combine with three policy outcomes (`ALLOW` / `CONFIRM` / `DENY`), governed by **`DENY` > `CONFIRM` > `ALLOW`**, with `plan` strictly read-only (blocking file writes, shell commands, and MCP calls).
- **Pure decision vs. side effects**: Evaluating whether an action is permitted is a pure, side-effect-free function — no UI prompts, no state mutations — making rule previews and rigorous testing straightforward; triggering confirmation prompts and scoping any "allow for this session" grant to the active chat happen up in `loop/` via `session_bridge`, while `permissions.json` persists downward through `primitives/persistence.py`.
- **Programmable pre-hooks (`hooks`)**: Beyond built-in rules, plugins can attach pre-execution checks before a tool runs (`pre_tool_use`) or before compaction (`pre_compact`) to audit or veto risky actions. Pre-hooks can veto execution cleanly, while handler failures stay strictly isolated so extensions never crash the core loop.

### 4.4 Full Model Input Assembly (`_internal/input/`)

**Core idea: Implements Section 0's `Context` building block (everything sent to the model) and Section 1's *finite context* constraint — an LLM has no memory of its own, so its quality depends entirely on *what* sits in the window and *in what order*. (`loop/` decides *when* to write; this layer defines *what gets assembled* and *why*.)**

- **What lives inside `Messages` (`messages.py`)**: In code, chronological conversation history lives in `Messages` — holding **budget/telemetry metadata** (including static tool-schema token estimates when provider `usage` is absent) plus a **chronological message list**, without stuffing tool definitions inside messages. Across multiple turns, its contents look like this:

```text
Messages
  ├── Budget & stats: window limit, compaction threshold, token & cache telemetry (incl. fallback schema estimate)
  └── Message list (appended chronologically):
        ├── [system]    core rules + project rules + skill index + memory snapshot  ← fixed at start
        │
        ├── ── Turn 1: Locate + check weather (2 internal ReAct iterations) ──
        ├── [user]      "Should I bring an umbrella today?"
        ├── [status]    dynamic state (mode / web toggle / todos / remaining budget)
        ├── [assistant] reasoning + action intent: check current location       ← Loop 1
        ├── [tool]      result: Shanghai
        ├── [assistant] reasoning + action intent: check Shanghai forecast today ← Loop 2
        ├── [tool]      result: moderate rain this afternoon
        ├── [assistant] final reply: "Expect rain in Shanghai this afternoon — bring an umbrella."
        │
        ├── ── Turn 2: Weekend plan + ask_user preferences + write plan.md ──
        ├── [user]      "Since it's raining, make a rainy-weekend plan and save it to Desktop/plan.md."
        ├── [status]    updated dynamic state
        ├── [assistant] reasoning + action intent: call ask_user for preferences & rules ← Loop 1
        ├── [tool]      ask_user result: "near Jing'an, stay dry, quiet cafe + indoor exhibit"
        ├── [assistant] reasoning + action intent: load skill & search Jing'an cafes/exhibits ← Loop 2
        ├── [tool]      result: quiet indie cafe + nearby indoor art exhibit timeline
        ├── [assistant] reasoning + action intent: write Desktop/plan.md (confirm)          ← Loop 3
        ├── [tool]      result: user approved; file written
        └── [assistant] final reply: "Tailored timeline saved to Desktop/plan.md."
```

- **Static tool schemas (`tool_schemas.py`)**: Because `input/` sits one rank above `actions/`, `tool_schemas.py` imports `actions/tools` directly to project the static model-facing schemas (primary vs. subagent) and compute their fallback token footprint. Tool definitions never split away from their handlers, no upper-layer injection is needed, and the schema sheet stays invariant across the session to protect Prompt Caching.
- **Prompt Caching & static/dynamic separation (`prompt.py` · `agent.py`)**: The 2-turn trace above shows why ordering matters for KV prefix caching. When Turn 2 asks *"make a rainy-weekend plan and save `plan.md`"*, as long as the leading `[system]`, static `tool_schemas`, and Turn 1 messages (`"Shanghai"` + `"moderate rain"`) match **byte for byte**, provider APIs reuse cached computations and process only the new lines (just like any Turn 3 follow-up edit) — **changing even one character near the top invalidates the entire cached suffix**.
  - Therefore `prompt.py` enforces strict static/dynamic separation: core rules, workspace `AGENTS.md`, and the skill index & memory snapshot sourced from `state/` stay fixed in the leading `system prompt` and are **never rewritten during normal turns or memory edits** (only when the user explicitly switches agent modes), while dynamic per-turn state sits in the trailing status note.
- **Compaction**: As you follow up on tomorrow's rain, alternate bookstores, and timeline tweaks in `plan.md`, the message list grows steadily. When approaching the window threshold (or hitting a provider overflow error), compaction asks the model to distill older exploration turns (such as early location chatter and discarded venue candidates) into a dense summary while ensuring current policy state remains in place.
- **User input parsing & `@file` safety (`commands.py`)**: Raw user text first passes through `input/commands.py` — `/` slash commands route locally to session controls (`/compact`, `/clear`, `/agent`) instead of leaking to the model, while `@` file mentions (such as `@plan.md`) are validated against workspace and `.git` boundaries and turned into lightweight reminders to read on demand rather than overflowing the context window with raw file dumps.

### 4.5 Capabilities & Actions (`_internal/actions/`)

**Core idea: Implements Section 0's `Tool` building block and the `Act → Observe` leg of ReAct (Section 2 Stage 4) — giving a text-only model safe hands to interact with the real world, completely decoupled from `input/` and `model/`.**

- **How Tool Use works (two halves in one file)**: The model does not know where you are, whether it will rain in Shanghai today, or how to create a file on its own. Every built-in tool keeps both its **context-facing schema** (description + JSON Schema parameters) and its **local runtime handler** together in the same `actions/tools/*.py` file: `input/tool_schemas.py` projects the schema for the model; the model emits a structured **`tool call`** (e.g. `weather(city="Shanghai")` or `write_file(path="plan.md")`); `loop/tool_dispatch.py` authorizes and runs the local handler, then appends the observation back into `Messages`.
- **Built-in capabilities**: Beyond workspace/execution tools (files, `shell`, opt-in web search/fetch) and asset tools (`memory_search`, `memory_write`, `skill`, which depend strictly downward on `state/` with zero `input/` coupling), an agent relies on two collaborative tools — **clarifying questions (`ask_user`)** (e.g. pausing when shifting indoors for rain to ask *"Quiet indie shop + independent bookstore, or a Metro-linked mall cafe + art gallery so you stay completely dry?"* with clickable choices instead of guessing) and **explicit task tracking (`todo`)** to keep multi-step plans (*locate & check rain → pick Jing'an cafe → pair nearby exhibit/bookstore & sequence times → save `plan.md`*) on track.
- **Least-privilege tool view**: Tools never receive the full session runtime — only a narrow view of the workspace, outputs, and request handlers — structurally preventing any lookup or file tool from mutating private session internals.
- **MCP (Model Context Protocol) & stable schemas**: City location, live weather feeds, maps, cafe reviews, and exhibition schedules typically live in external integrations, which MCP plugs in cleanly without modifying core code (persisting `mcp.json` via `primitives/persistence.py`). Because external tool lists can be huge and change often—and as noted above, tool schemas become part of the model's underlying prompt context prefix, meaning any tool churn invalidates **Prompt Caching** even when `Messages` stay untouched—the model always sees only two fixed meta-tools: `mcp_list` (discover available location/weather/map/event tools) and `mcp_call` (invoke by name), disabled in read-only plan mode.

### 4.6 Provider Adapter (`_internal/model/`)

**Core idea: Implements Section 0's `Model` building block and the `Reason` gateway in Section 2 Stage 4 — a stateless gateway sitting peer to `actions/` (depending only on `state/`). Every other layer is deterministic engineering; this single layer sends prepared `Messages + tool_schemas` to the AI and turns raw responses into structured results for the ReAct loop.**

- **Stateless inference: how `Messages` and `tool_schemas` reach the `Model`**: An LLM does not remember chats or store *"user is in Shanghai and it's raining"* on its server. On every `Reason` step in Section 2, the loop sends one fresh, stateless request bundling the two pieces from `input/` together:
  1. **`Messages` serialized as an ordered message list**: fixed leading rules, skill index, and memory snapshot at the top, followed chronologically by Turn 1 (`"Shanghai"` + `"moderate rain"`), Turn 2's plan request, `ask_user`'s returned tastes, and the live status note;
  2. **`tool_schemas` as a static spec sheet**: only each tool's name, purpose, and parameter schema go over the wire (never executable code). **Under the hood at the model provider, those tool schemas are concatenated into the same prompt token sequence as `Messages`—consuming context window budget and sharing the KV prefix**—which is why keeping the tool sheet static is essential for **Prompt Caching**.
  The model decides the next move purely from that combined snapshot—which is why Turn 2 still plans around a rainy Shanghai afternoon without you repeating your city.
- **What one inference produces (three outputs + a stop signal)**: Unlike plain chat, an agent model call yields three kinds of content — **reasoning traces** (e.g. *"Shanghai has rain this afternoon, so pair a quiet Jing'an cafe with a nearby indoor gallery and sequence the afternoon"*), **answer text** (*"Expect rain in Shanghai this afternoon — bring an umbrella…"*), and **structured action intents** (e.g. `weather(city="Shanghai")` or `write_file(path="plan.md")`). Equally critical is the **stop reason** at the end: finished normally, requesting tool calls, cut off by output length, or stopped by a content filter. That signal is how the ReAct loop decides whether to reply, act, or exit gracefully.
- **Streaming & assembly**: Screening venues and sequencing a timed weekend plan can take several seconds. Instead of blocking until completion, the adapter streams incoming chunks live — pushing reasoning deltas, text deltas (e.g. *"Expect rain in Shanghai this afternoon…"*) and tool-call fragments straight to the UI for instant feedback, then assembling them into one clean reply once the stream ends.
- **Usage & cache telemetry (closing the context loop)**: Every call also reports input/output tokens and **Prompt Cache** hits. That telemetry flows straight back upward — driving the UI's context meter and telling `Messages` when the next turn needs compaction.
- **Shielding the agent from vendor diversity & flakiness**: External AI endpoints face network hiccups, rate limits, and inconsistent feature support. This layer contains all of it: **pre-token safe retries** (retrying transient errors only before any text reaches the user so replies never duplicate), **graceful capability fallback** when an endpoint rejects optional settings, **connection reuse** when switching models on the same endpoint, and **model catalog / context-limit / quota discovery** — while keeping API keys strictly inside the core.

### 4.7 Business State & Shared Contracts (`_internal/state/`)

**Core idea: Implements Section 1's *state persistence* requirement and Section 2 Stage 1 — housing domain config, cross-session memory, skill assets, and shared leaf contracts so `input/`, `actions/`, `model/`, and `guards/` can each depend downward without coupling to one another.**

- **Defaults vs. live state decoupling (`config.py`)**: Global config stores connection credentials, per-connection default model and context window, default connection, and compaction threshold — **governing new sessions only**. Meanwhile, temporarily switching the model inside your Shanghai rainy-day weekend chat saves only to that session's own `session.json` (never secrets). Deleting a connection falls back affected sessions cleanly to the active default.
- **Long-term memory (`memory.py`) — decoupled across prompt and tools**:
  - **Why cross-session memory exists**: In Turn 2, `ask_user` collected your weekend habits (*lives in Shanghai, prefers Jing'an, avoids walking in rain, likes quiet cafes + indoor exhibits*). Once Saturday's `plan.md` is saved, this chat ends; yet on the **next rainy weekend**, opening a brand-new session shouldn't force the model to ask your district and tastes all over again. Long-term memory persists those cross-session habits cleanly across separate `user` global and `project` workspace scopes.
  - **Two independent consumers + preserving Prompt Caching**: Placing memory in `state/` cleanly feeds both upper consumers — next weekend when you open a **new session** asking *"Umbrella today? And if it rains, put together a weekend plan"*, startup snapshots a bounded memory summary into `[system]` so it already knows Shanghai, Jing'an, and your quiet-cafe + exhibit tastes (skipping Turn 1's location lookup and Turn 2's `ask_user` prompt). Conversely, if you add a note **mid-session** (*"traveling to Hangzhou next week, don't default to Shanghai for a few days"*), the running `[system]` stays untouched so KV prefix caching stays intact; live sessions query newly added memories downward via `actions/` memory tools.
- **Skills (`skills.py`) & progressive disclosure**: Stuffing dozens of workflow guides into the prompt wastes tokens and dilutes attention. Keeping skills in `state/` enables **progressive disclosure** across two decoupled paths — Turn 1's quick umbrella check sees only a lightweight index (name + one-line description) in `[system]`; only when Turn 2 moves into building a rainy-weekend itinerary tailored to your `ask_user` preferences and saving `plan.md` does `actions/`'s `skill` tool lazily load the full *Shanghai Weekend Roaming Planner* skill downward (with project skills overriding user skills on name collisions).
- **Shared leaf contracts & primitives (`types.py` · `constants.py` · `todo.py`)**: Wire-level message TypedDicts, tool capability & approval enums, common limits/timeouts, and todo models live here so upper modules share one source of truth without cycles.

### 4.8 OS & Disk Primitives (`_internal/primitives/`)

**Core idea: Separate *what domain data looks like* from *how bytes reach disk and how OS subprocesses see the environment* — a single stdlib-only, domain-agnostic primitives layer at the very bottom of the stack.**

- **Single physical write outlet (`persistence.py`)**: Defines the `.on-harness/` directory layout (`DataPaths`) and provides **crash-safe atomic write primitives** for JSON and text — writing a private temporary file (`0600` file / `0700` directory), flushing with `fsync`, and atomically swapping it into place with `os.replace` so crashes or power loss never leave half-written corrupted JSON.
- **Shared primitives, domain-owned formats**: Every domain module above (`state/config`, `state/memory`, `state/skills`, `actions/mcp`, `guards/permissions_rules` / `guards/permissions_store`, `loop/session_store`) keeps its own schema, validation, and serialization right next to its business rules, and routes every physical write through `primitives/persistence.py` — preserving *one feature per file* while centralizing layout, permissions, and crash safety in one place.
- **Login-shell environment snapshot (`shell_env.py`)**: Packaged desktop launches often miss terminal `PATH` entries; this module probes and caches the user's login-shell environment once per process so `shell` tools and MCP subprocesses inherit a consistent environment safely.

### 4.9 Browser Use Package (`on_core/_internal_browser_use/`)

Browser Use is a standalone subsystem behind the public `BrowserSession` facade (`on_core/browser_session.py`) and is owned/constructed by `Engine`:

- `browser` is the only model-facing tool, dispatching 17 actions through an `action` argument; normal coding sessions never receive it.
- `actions/` holds one file per action, each with its `PARAMS_SCHEMA`, `SPEC`, `parse`, and `handle`; `actions/__init__.py` aggregates the schema/description, validation, and handler map.
- `tool.py` (`BrowserToolRuntime`) owns the tool entry, action dispatch, locking, page settle/new-tab watcher orchestration, result formatting, and `make_browser_tool`; `manager.py` (`BrowserManager`) owns Playwright/Chromium lifecycle, tabs/profile, and context page events (`NewPageWatcher`); `support.py` holds shared snapshot/locator helpers; `settle.py` holds in-page settle JS; `session.py` is the standalone in-memory Browser Use conversation runtime; `prompt.py` owns browser prompts.
- Tool authorization uses the `ToolCapability.BROWSER` auto-allow path; Browser Use has no workspace, persistence, skills, memories, MCP, todos, subagents, or slash commands.
- Token controls: `snapshot` defaults to `interactive_only=true` (pass `false` for full text), default snapshot pages are 4,000 chars and action previews 1,500 chars, and prompt/tool guidance encourages serial multiple `browser` calls per reply with `include_snapshot=false` on intermediate calls.
- Chromium is downloaded on demand by Playwright's installer into the data directory's `browsers/` folder; the repository/app bundle does not redistribute the binary.

## 5. Getting Started & Code Conventions

**First time opening the repo? Start in 3 steps:**

1. **Run the app**: Launch `python -m on_desktop` and send one message to see streaming replies, confirmation dialogs, and model switching in action.
2. **Read 3 key files alongside Section 2**: Start with [on_core/engine.py](on_core/engine.py), then [on_core/session.py](on_core/session.py), and then the ReAct loop in [on_core/_internal/loop/turn.py](on_core/_internal/loop/turn.py).
3. **Verify any edit**: Run `bash tests/run.sh all` (the seven-layer downward-only boundaries in Section 3 are checked automatically by `tests/test_architecture.py` and `tests/test_boundaries.py`).

Code conventions:

- One feature per file; prefer functions, reserving classes for stateful or lifecycle-bound objects.
- Avoid pass-through wrappers and speculative abstractions.
- Because `on_core` evolves rapidly, this guide omits brittle code demos; treat `on_core/` source signatures as the single source of truth.

```bash
# Run desktop app (Python 3.11+)
python -m on_desktop

# Install dependencies
python -m pip install -r requirements.txt

# Run full test suite (including boundary checks) + lint
bash tests/run.sh all
```

By default, data lives in `.on-harness/` at the repo root (or in the user home directory for packaged desktop builds).
