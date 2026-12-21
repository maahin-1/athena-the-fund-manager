# terminal - the Rust terminal server

A local axum server (127.0.0.1 only) that holds the live price feed, serves the web page from `terminal/web/` and exposes a small HTTP API. It starts Python helpers and the data-job supervisor.

## Read for

| Task | Open |
|---|---|
| Routes, WebSocket, local-only checks | `terminal/src/server.rs` |
| The launch token private API routes need | `terminal/src/launch_token.rs`; the rule is `access` in `terminal/src/server.rs` |
| Model status and provider keys (the API routes under models) | `terminal/src/models.rs`; Python side `src/athena/terminal_models.py` |
| Chat turns as jobs, chat history, model settings and the agent check (the routes under chat, models/settings, models/check and setup) | `terminal/src/chat_job.rs`, `terminal/src/models.rs`, `terminal/src/server.rs`; Python side `src/athena/chat/job.py`, `src/athena/terminal_chat.py`; `docs/agents.md` |
| Start-up and wiring | `terminal/src/main.rs`, `terminal/src/config.rs` |
| Quote fan-out to pages | `terminal/src/hub.rs`, `terminal/src/quote.rs` |
| Angel One login and stream | `terminal/src/angel/` |
| Deterministic prices, no broker | `terminal/src/fake.rs` |
| Futures and options | `terminal/src/derivs.rs`, `terminal/src/deriv_quotes.rs` |
| Chart bars | `terminal/src/bars.rs`, `terminal/src/live_bars.rs` |
| Background data jobs | `terminal/src/jobs.rs` |
| Python helpers and child processes | `terminal/src/helper.rs`, `terminal/src/process.rs` |
| Analysis and verdict jobs | `terminal/src/analysis.rs`, `terminal/src/verdict_job.rs` |
| Fundamentals, IPO, sentiment | `terminal/src/fundamentals.rs`, `terminal/src/ipo.rs`, `terminal/src/sentiment.rs` |
| Dependencies | `terminal/Cargo.toml` |

## Do not load

- The `target` build-output folder under `terminal`.
- `terminal/web/`: the page; it has its own `terminal/web/CONTEXT.md`.
- `terminal/Cargo.lock` unless a dependency changes.
- Settings and environment files (see `AGENTS.md`); `src/athena/` unless a change crosses into Python.

## Commands

From the repo root, in PowerShell or bash:

- `cargo test --manifest-path terminal/Cargo.toml` (some tests start Python from the repo's `.venv`; the pinned count is in `ci/expected-counts.json`)
- `cargo build --release --manifest-path terminal/Cargo.toml`
- `scripts/terminal.ps1 -Fake` (Windows PowerShell): runs until stopped, so start it as a background process; it builds first (npm and cargo), opens a browser and serves on `http://127.0.0.1:8700` with made-up prices and no data jobs.
