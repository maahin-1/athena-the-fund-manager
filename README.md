# Athena: open-source AI fund manager and stock research terminal for the Indian stock market (NSE)

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![Rust](https://img.shields.io/badge/rust-axum-000000?logo=rust)
![TypeScript](https://img.shields.io/badge/typescript-web%20terminal-3178C6?logo=typescript&logoColor=white)
![DuckDB](https://img.shields.io/badge/storage-DuckDB-FFF000?logo=duckdb&logoColor=black)
![Tests](https://img.shields.io/badge/tests-7%2C900%2B%20offline-brightgreen)
![Data](https://img.shields.io/badge/data-free%20public%20sources%20only-blue)

**Athena is a self-hosted, multi-agent AI research desk for Indian equities and ETFs.** A team of specialist LLM analysts (valuation, moat and quality, earnings, technicals, news, derivatives flow) reads figures that are computed in code from free NSE data. A council debates any disagreement, and a judge writes one dated, auditable verdict. The verdicts show up in a fast, Bloomberg-style trading terminal with live prices, an options chain with Greeks, charts, a fundamentals page and a stock screener.

It is built for one independent investor who wants an institutional-style research process at home. It is **not** investment advice, and it has **not** yet been shown to beat the market. Trading is paper by default; a real order is only ever sent by a person who confirms it at a console. See [Brokers and orders](#brokers-and-orders). See [Honest status](#honest-status).

![Athena trading terminal on sample data: chart of an invented company with order-book depth, quote, technicals gauge and seasonality](assets/terminal.png)

### Why Athena is different

- **Code computes, models interpret.** Every ratio, growth rate and valuation is arithmetic done in code. The language models only read the results, and a check rejects any number they cite that is not in the data.
- **Valuation on Aswath Damodaran's method.** Cost of capital, industry benchmarks, country risk, distress and option dilution follow his published workbooks, and every input is listed on the page. See [Built on Damodaran's valuation method](#built-on-damodarans-valuation-method).
- **Works with your coding agent or your API key.** The `athena` command and an MCP server give any coding agent the same tools, and the dashboard has a chat column that runs them. Models are reached by an API key (OpenRouter first) or by a coding agent you already use (Claude Code, Codex or Gemini CLI). See [Use Athena from a coding agent](#use-athena-from-a-coding-agent) and [Chat, portfolio and settings in the dashboard](#chat-portfolio-and-settings-in-the-dashboard).
- **Free data only.** NSE and BSE archives, the exchange's XBRL filings, AMFI, Yahoo Finance and Damodaran's datasets. No paid data vendor. See [Free data only](#free-data-only-no-paid-vendors).
- **Negative results are published.** The analysts, a time-series forecasting model and 21 valuation rules were tested against plain baselines. None showed reliable skill, so conviction is capped. See [What we tested, and what did not work](#what-we-tested-and-what-did-not-work).
- **Built like production software.** More than 7,900 offline tests across Python, Rust and TypeScript, point-in-time data so nothing from the future leaks in, and a CI gate that pins the test counts.

## Screenshots

The terminal, Research, Fundamentals and chat-column pictures in this file were taken on 25 December 2026 from a running terminal on sample data. The companies are invented, the prices come from the built-in fake feed, and the analyst text was written by hand, so no model was called. The feed badge in them reads "Angel live" all the same; no broker was connected.

**Research.** The stored verdict with one card per analyst, each quoting the figures it used. The top screenshot above is the terminal itself: chart with an indicator, order-book depth, quote, tape, technicals gauge and ten-year seasonality.

![Research page with verdict and analyst cards](assets/research-verdict.png)

**Fundamentals and valuation.** Peers ranked against the stock, then a value *range* (bear, base, bull) with the return the market price implies and the alternatives that move the answer most.

![Fundamentals page with price history, peer table and valuation range](assets/fundamentals-valuation.png)

The verdict in the Research screenshot says "conviction 22 (raw 44)" on purpose: the analysts have not yet beaten a plain baseline in tests, so an uncalibrated install halves the conviction it shows (trust 0.5). That is the design working, not a bug.

---

## Contents

- [What Athena does](#what-athena-does)
- [Built on Damodaran's valuation method](#built-on-damodarans-valuation-method)
- [Free data only, no paid vendors](#free-data-only-no-paid-vendors)
- [What we tested, and what did not work](#what-we-tested-and-what-did-not-work)
- [Use Athena from a coding agent](#use-athena-from-a-coding-agent)
- [Chat, portfolio and settings in the dashboard](#chat-portfolio-and-settings-in-the-dashboard)
- [How Athena reaches a model](#how-athena-reaches-a-model)
- [Brokers and orders](#brokers-and-orders)
- [How it works](#how-it-works)
- [Design principles](#design-principles)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Project layout](#project-layout)
- [Testing](#testing)
- [Honest status](#honest-status)
- [FAQ](#faq)
- [Disclaimer](#disclaimer)
- [License](#license)

---

## What Athena does

### AI stock analysis with specialist agents
- **Six specialist analysts:** valuation, moat and quality, earnings intelligence, quant and technical, news sentiment, and derivatives flow. Each reads a *packet* of figures computed in code and must cite the figures it uses. A numeric consistency check rejects any number in its reasoning that is not somewhere in its data; it does not bind a figure to a metric, period, entity or sign, and its output says so (`verification.binds_claims: false`). An opt-in typed contract (`Specialist(claims=True)`) has the model state each figure as a claim naming the fact, entity, metric, period, signed value and unit, which code checks and renders; the model's own words carry no figures and stay labelled as unreviewed interpretation.
- **Coverage-aware:** an analyst abstains when its data is too thin. It never guesses.
- **Council:** when the analysts conflict, a bull and a bear argue over a shared evidence sheet with stable fact IDs. A judge may then move the blended rating by at most one step, and may only lower its conviction.
- **Typed decisions:** every verdict becomes BUY, SELL, HOLD or REVIEW by written rules. It is later settled against the Nifty 50 at 5, 20 and 60 trading days, after trading costs.

### Fundamentals from exchange filings
- **Statements from the exchange's own XBRL filings:** quarterly and annual income statement, balance sheet and cash flow for about 2,300 NSE companies. Shareholding patterns and filing documents are stored alongside.
- **Valuation model:** a written-rule discounted cash flow gives a value *range* (low, base, high), never a target price. It comes with cost of capital, implied versus required return, sensitivities, and a comparison with the typical company's price-to-value ratio.
- **Industry context:** each company is compared with industry benchmarks taken from Aswath Damodaran's published datasets.

### Trading terminal (Rust and TypeScript)
- **Live prices:** a push stream from Angel One SmartAPI for up to 600 symbols, with the exchange snapshot as fallback, delivered to the page in milliseconds.
- **Options chain:** live futures and options quotes pushed as they change, with implied volatility, Greeks (Black-76), the volatility smile, ATM volatility by expiry, max pain, put-call ratio and a payoff builder.
- **Charts:** daily split-adjusted history since 2010, and intraday bars that the server completes from the live stream so there is no gap and live volume is included. Indicators, a formula language, drawings, chart grids and replay.
- **Screener and research:** a market screen over about 2,700 symbols, a heatmap, an earnings calendar, peers, the fundamentals page with an Excel export, and the research page with stored verdicts.

### Research and evaluation tooling
- **Point-in-time warehouse:** DuckDB holding 7.7 million daily price rows (2010 onward), corporate actions, symbol renames, index levels, and precomputed analyst packets.
- **Walk-forward tests:** momentum, reversal and low-volatility tests with costs applied, so any analyst has a base rate to beat. The analysts are also scored on their hit rate, information coefficient and settled excess return.
- **Derivatives flow:** five years of F&O bhavcopy. Long or short build-up, short covering, open-interest spikes, put-call shifts and max-pain drift are scored against each stock's own history.
- **Document search:** BM25 plus optional embeddings with a published-by-date filter. A red-flag review keeps a finding only if its quote is really in the cited passage.

---

## Built on Damodaran's valuation method

Athena's valuation does not use a black box or a model's opinion. It follows the published method and workbooks of [Aswath Damodaran](https://pages.stern.nyu.edu/~adamodar/) (NYU Stern), step by step, in code that is tested against his own spreadsheets. All credit for the method is his. Athena applies it to Indian companies and shows its working.

```mermaid
flowchart LR
    D1[Industry workbooks: betas, margins, growth, multiples] --> R[(Reference store, dated)]
    D2[Country risk workbook: India premium and default spread] --> R
    D3[US 10-year yield, tax rate, inflation inputs] --> R
    F[(Company filings: XBRL)] --> C
    R --> C[Cost of capital in rupees]
    C --> V[Three-scenario DCF or excess-return model]
    F --> V
    V --> O[Value range: bear, base, bull]
    O --> S[Implied return at today's price, plus the alternatives that move it most]
```

| Step | What the code does | Where |
| --- | --- | --- |
| **Industry benchmarks** | Reads his India industry workbooks (the "Industry Averages" sheet) and uses his aggregates, such as industry market value over total earnings, not the average of company P/Es. A figure outside what a multiple can sensibly be is set aside and flagged. | `src/athena/reference/damodaran.py`, `src/athena/valuation/industry.py` |
| **Country risk** | Loads his country-risk workbook (equity risk premium, country risk premium, default spread). Each revision is kept under its own date, and a valuation for a past date reads the newest one published on or before it. | `src/athena/reference/country.py` |
| **Cost of capital** | His steps, worked in dollars and turned into rupees with the two inflation rates: risk-free rate (US 10-year yield less the US default spread), equity premium (mature market plus India), the industry's unlevered beta corrected for cash and relevered at the company's own debt to equity, and cost of debt from a synthetic rating based on interest cover. A low and a high case move every driver by its band. | `src/athena/valuation/wacc.py`, `capital.py`, `ratings.py` |
| **Cash-flow model** | A ten-year free-cash-flow-to-the-firm valuation in the shape of his `fcffsimpleginzu.xlsx`. A golden test feeds the workbook's sample company through the code and checks each of the ten years. | `src/athena/valuation/dcf.py` |
| **Distress and options** | Blends the going-concern value with a failure value using his default-rate tables, and values employee options the way his `employeeoption.xls` does. Both are written inputs shown on the page, not forecasts. | `distress.py`, `dilution.py` |
| **Banks and lenders** | Valued by the excess-return model on equity, because a lender's debt is raw material and free cash flow means nothing for it. | `scenarios.py` |
| **Sensitivities** | Shows what the base value would be with the India premium left out, with rupee inflation one point higher, and with no rupee conversion, so a reader sees what each assumption is worth. | `sensitivity.py` |

**Two safeguards stand on top of it.**
- **No silent defaults.** A figure the filings or the reference store do not hold is listed as missing and no value is given. The only defaults are dated inputs you can read and change (`python -m athena.reference input`).
- **A cross-check against his tables.** Athena builds its own industry tables from the NSE filings as they stood on a given day, in the same way his aggregates are built, and writes a divergence report against his India tables (`python -m athena.valuation own-divergence`). Nothing switches over to Athena's own tables automatically; the report is for the owner to read first.

**Using his data.** Athena does not ship his workbooks. Download the India industry workbooks and the country-risk workbook from his site into `.athena/damodaran`, then run `python -m athena.reference load` and `python -m athena.reference audit`. Without them, the valuation page says what is missing rather than guessing.

---

## Free data only, no paid vendors

Athena runs on public data. The only cost is the optional language-model calls, and free tiers (NVIDIA NIM, OpenRouter) work.

| Source | What it feeds |
| --- | --- |
| NSE daily archive files (bhavcopy) | Raw prices for about 2,700 symbols from 2010 in the DuckDB warehouse, adjusted for splits and bonuses by Athena's own corporate-action code. |
| NSE F&O bhavcopy | Five years of futures and options history for the derivatives-flow analyst and the options views. |
| Exchange XBRL filings | Quarterly and annual income statement, balance sheet and cash flow for about 2,300 companies, plus shareholding patterns and filing documents. |
| NSE index files and corporate actions | Index levels and P/E, the event calendar, symbol renames and the price-adjustment events. |
| Damodaran's datasets | Industry benchmarks and country risk for the valuation (see above). |
| Yahoo Finance | Intraday bars. |
| US 10-year Treasury yield | The risk-free input for the cost of capital (`python -m athena.reference rates`). |
| Angel One SmartAPI | The live price and options stream, read-only. A free Angel One account is enough. |

Every dataset carries an as-of date and a coverage label. A stale dataset produces a refusal rather than a quiet guess, and an analyst abstains when its data is too thin.

---

## What we tested, and what did not work

Most AI-trading projects show only the wins. Athena measures every claim against a plain baseline, and these are the results so far. The analyst figures are read from the calibration file the verdicts use.

**Analysts against "give the same answer every time".** Each analyst's accuracy at 63, 126 and 252 trading days, against the best single answer given for every case:

| Analyst | Cases (63 / 126 / 252 d) | Accuracy at 63 / 126 / 252 d | Best fixed answer |
| --- | --- | --- | --- |
| Earnings intelligence | 612 / 564 / 564 | 38.6% / 33.2% / 32.3% | 39.2% / 37.8% / 38.5% |
| Moat and quality | 740 / 620 / 580 | 33.4% / 33.1% / 39.3% | 40.0% / 40.2% / 38.1% |
| Quant and technical | 1,269 at 63 d | 30.6% at 63 d | 35.2% at 63 d |

Only one cell edges above its baseline (moat and quality at 252 days, 39.3% against 38.1%). The rest are at or below it.

| Test | Result | What we did about it |
| --- | --- | --- |
| Technical analyst on stored prices (40 stocks, blind, 2,400 runs) | 30 / 32 / 33% against about 35% for the best fixed answer. It never says bullish. | Treated like the other analysts: its conviction is scaled by measured trust. |
| **Kronos-small**, a time-series forecasting model | 35 / 34% against 39%. Rank correlation with later returns is about zero (+0.001 at 63 days, -0.084 at 126). | Kept out of the verdicts. |
| **21 valuation rule variants**, point-in-time, seven dates from December 2022 to December 2025 | None, not even plain earnings yield or book-to-price, ranks later returns reliably (rank correlation about +0.02 at six months). The median price is about 2.3 times the model's base value. | Rules are chosen on first principles and shown as ranges. They are never tuned to close the gap with the price. |
| **14 forensic accounting measures**, two start dates | Weak and inconclusive. A pre-registered cash-flow composite was not replicated at the second date. | Weights and bands are not tuned. The one clean test left is a forward log, first snapshot taken on 6 November 2026 and not gradable before 6 November 2027. |

**What the design does about it.**
- Conviction is capped at 50 and scaled by each analyst's measured trust, so a raw 60 is shown as 14 until the analysts beat a baseline in tests.
- The council runs beside the blended verdict and is promoted only if it beats the blend on settled outcomes.
- Values are ranges, and the page shows the return the market price implies, so a reader can disagree with the model on its own terms.
- Samples are small and the periods overlap. Read these as "no evidence of skill yet", not as proof that none exists.

---

## Use Athena from a coding agent

Athena gives any coding agent the same tools in two forms: the `athena` command (one JSON object per command) and an MCP server (`python -m athena.agent.mcp`, also started by `athena mcp`). Both are built from one list of tools, so they cannot differ. Full reference: [docs/agents.md](docs/agents.md).

```powershell
pip install -e .          # registers the `athena` command
athena status             # JSON: is the dashboard up, how are the jobs, is the data fresh, which keys are set (never their values)
athena tools              # every tool, what it does, whether it only reads and whether it calls a model
athena agents setup claude-code
```

`athena agents setup <agent>` prints the MCP configuration for one agent and where it goes. It writes nothing; you copy the snippet. The agents it knows are `claude-code`, `codex`, `gemini`, `cursor` and `other`. Claude Code needs nothing written: the repository already carries a `.mcp.json`, and Claude Code asks you to approve the `athena` server. Every snippet runs `python -m athena.agent.mcp` from the repository root, so `python` must be the interpreter where `pip install -e .` was run. An agent with no MCP support can run `athena <command>` in a shell.

What the tools cover:

| Area | Tools |
| --- | --- |
| Research (read-only) | `research`, `verdict`, `valuation`, `fundamentals`, `screen`, `search` |
| Work that spends model calls | `analyse`, `verdict --fresh` |
| Backtests and strategies | `backtest`, `strategies_list`, `strategies_show`, `strategies_save` |
| Operations | `status`, `jobs_list`, `dashboard_start`, `dashboard_status`, `dashboard_stop`, `tools` |
| Models | `models_status`, `models_check` |
| Brokers (paper by default) | `brokers_status`, `brokers_portfolio`, `trade_book`, `trade_orders`, `trade_preview`, `trade_confirm` (paper only), `trade_cancel`, `trade_kill` |
| Setup | `agents_setup` |

Every answer is `{ok, data, as_of}` or `{ok: false, error, hint}`. A rating comes with a `disclaimer` field that the agent should pass on. `--text` prints for a person instead of JSON. The tools never print keys, and a coding agent must not read environment files (see `AGENTS.md`).

---

## Chat, portfolio and settings in the dashboard

The terminal has two columns at its right edge, each of which collapses to a thin strip.

**Portfolio column.** It shows the connected broker's funds and holdings with profit or loss, and the paper book on a second tab. It only reads: it calls `funds()` and `holdings()` and nothing else, so it cannot place, cancel or kill an order. Each holding is priced from a live quote if there is one, otherwise from the stored daily close labelled with its day. A broker that cannot be read shows `not connected: <reason>` instead of an empty book. With no broker set up it gives a step-by-step guide: one card per broker with the settings it needs (shown only as set or not set), what was checked against its documentation, whether it was tested with a real account (none of them has been), and a button that copies the check command.

![Portfolio column with the Broker and Paper tabs and the broker guide shown when no broker is connected](assets/dashboard-portfolio-column.png)

**Chat column.** It answers questions and runs Athena through the same tool registry as the `athena` command, under a policy table (`src/athena/chat/policy.py`). Collapsed, it is a strip; the arrow opens it. A strip above the chat names the model that will answer, with its family and whether it is an API or a coding agent. It has four tabs: Chat, Connections, Settings and Help.

![Chat column, open, with the model strip and the Chat, Connections, Settings and Help tabs](assets/dashboard-chat-open-empty.png)

**Quick answers.** A plain question such as "price of TCS" is answered without a model: the name is matched exactly against the stored universe and the answer is the last stored daily close with its day, labelled as not a live price. A name that is not an exact match, or any other question, goes to the model. A turn of this kind takes about a second.

![Chat column after the question "price of DEMOTECH" (an invented company), answered without a model with the last stored daily close](assets/dashboard-chat-conversation.png)

- Reads (status, research, a stored verdict, fundamentals, valuation, screen, search) run at once. A tool runs only when the model's answer names it in one fixed JSON form and the policy allows it. A message gets at most 8 steps.
- Anything that changes state or spends model calls (a fresh analysis or verdict, a backtest, a paper order) stops at a **confirm card**: Run or Dismiss. A card can be clicked for 15 minutes.
- The chat cannot place a real order. In live mode there is no token and it tells you to confirm at a console.
- Broker tools are **off by default**. Switching them on shows a notice that funds, holdings and orders go to the model provider you chose, and free model tiers are left out for that data unless you allow them.
- Everything a model or tool says is shown as plain text, and replies are never cached. History is kept per day under `.athena/chat/` and the Clear button deletes it.

> **Placeholder for the maintainer:** a screenshot of a real chat conversation with a confirm card belongs here. It needs a real model, so it is not included yet.

**Connections** shows which model routes are usable and lets you connect them: OpenRouter (sign in with your OpenRouter account, or paste a key), OpenAI and NVIDIA keys, and the coding agents (installed, signed in, checked, switched on): Claude Code, and Codex and Gemini CLI, which run contained after you accept their warning. Antigravity is listed as not supported, with the reason. A key is shown back only as "set" or "not set". "Other APIs (OpenAI-compatible)" adds up to four connections to another vendor's API or to a model server on this computer. The broker guide and the notes are here too.

![Connections: OpenRouter, OpenAI and NVIDIA keys, Claude Code, and the routes that are not supported (top of the tab)](assets/dashboard-connections.png)

The screenshot above was taken before Codex and Gemini CLI could be picked.

**Settings** keep the provider order, the judge preference and the chat options (broker tools, free model tiers, quick answers). The providers are listed in the order saved in that install; the built-in order is OpenRouter, then NVIDIA, then OpenAI.

![Settings: provider order, vendor-terms warning, judge and chat options](assets/dashboard-chat-settings.png)

**Choosing models.** Settings also has "Models for the analysis", where you can pick the model for the analysts, the judge and the chat from a short fixed list (or type a model id), or leave each on Automatic. A pick falls back to the usual models if it fails, unless you untick that, and a "Models:" line under a verdict says which model answered for each role. The screenshot above predates the picker. Details: [docs/help.md](docs/help.md) and [docs/agents.md](docs/agents.md#choosing-models).

**First run and help.** The first time the page opens, a "Before you start" screen says what Athena is, that it is not investment advice, that trading is paper by default and what leaves your computer. It stays until you press "I understand". The same text is the help page ([docs/help.md](docs/help.md)), available from the Help tab.

![First-run screen](assets/dashboard-first-run-dialog.png)

![Help tab (top of the page)](assets/dashboard-help-page.png)

**Safety of the page.** The page opens only from the link the launcher opens or prints; the bare address shows a closed page, and an old bookmark stops working after a restart. Each start of the terminal makes a random launch token, kept in memory and put in the page it serves. Every private `/api/` route (chat, keys, settings, portfolio and the rest) needs it, and the Host and Origin headers are checked, so another web page cannot drive the chat or read the portfolio. The token does not stop another program on your computer. Details: [docs/agents.md](docs/agents.md#dashboard-safety).

---

## How Athena reaches a model

Two routes, chosen in the dashboard settings and shown by `athena models status`:

1. **An API key.** OpenRouter comes first in every tier, then NVIDIA NIM, then OpenAI. A key can go in your local settings file or be entered in the dashboard, which stores it in `.athena/keys.json`. A key in the settings file wins over a stored one. No route or tool returns a key.
2. **A coding agent.** Athena can run your installed coding agent headless as a model. Every agent is off until you switch it on, and `athena models check` (or the Check button) must pass for that program and version first. Background readers of filings keep using API keys when any is set.
   - **Claude Code** runs with its own tools turned off, as the model for the analysts and the judge.
   - **Codex** and **Gemini CLI** run *contained*, because their own tools cannot all be switched off. Each runs in an empty folder without your API keys (Codex in its read-only sandbox, Gemini CLI with a policy that asks it to deny every tool), and an answer in which the agent reports a tool use is refused. You accept a warning for each in Connections first, and each answers only where you pick it. They are not sent what Athena reads from your broker; broker data you type or paste into the chat is not filtered. A tool can still read a file before the answer is refused. **Gemini CLI has never been run with Athena**: its support is built from its documentation. Details: [docs/agents.md](docs/agents.md#a-coding-agent-as-the-model).

> **Vendor terms.** Using a subscription this way may breach the vendor's terms and can get your account limited. Athena asks you to accept this before it switches an agent on or checks it. Use an API key where the vendor asks for one.

**Other coding tools and other APIs.** No other command-line tool (opencode and so on) can be added as a model, because Athena cannot check that its own tools are switched off. For another vendor's models, add its OpenAI-compatible API in the dashboard's Connections tab (up to four; `https://`, or `http://` only for `127.0.0.1` or `localhost`) and pick one of its models in Settings. A connection on this computer can serve chat that includes broker data; a remote one never does. Details: [docs/agents.md](docs/agents.md#other-openai-compatible-apis).

**Judge from another model family.** A setting, off by default, asks for a judge from a different family than the models that served the analysts, so that the judge does not favour its own family's arguments. If no such model is set up, the status says so and the judge runs in the normal order. Each verdict records which model judged it.

---

## Brokers and orders

Paper trading is the default. The broker desk is separate from research and from the chat: a real order needs live mode set by a person, a limits file you write, and the order typed back at a console. No agent and no chat message can send one; in live mode `trade_preview` returns no token and `trade_confirm` refuses. `trade_kill` is always safe. Adapters exist for Groww, Zerodha, Angel One, ICICI Direct and Upstox, and none has been tried with a real account yet. See [docs/brokers/README.md](docs/brokers/README.md).

---

## How it works

```mermaid
flowchart LR
    subgraph Data["Free data (NSE, BSE, AMFI, Yahoo, Damodaran)"]
        A[Bhavcopy prices] --> W[(DuckDB warehouse)]
        B[XBRL filings] --> F[(Fundamentals store)]
        C[F&O bhavcopy] --> D[(Derivatives store)]
    end
    W --> P[Packets computed in code]
    F --> P
    D --> P
    P --> S1[Valuation analyst]
    P --> S2[Moat and quality analyst]
    P --> S3[Earnings analyst]
    P --> S4[Technical analyst]
    P --> S5[News analyst]
    P --> S6[Flow analyst]
    S1 & S2 & S3 & S4 & S5 & S6 --> BL[Calibrated blend]
    BL --> CO{Conflict?}
    CO -- yes --> DB[Bull and bear debate] --> J[Judge]
    CO -- no --> J
    J --> V[Verdict + typed decision]
    V --> T[Terminal: Rust server + web app]
    L[Angel One live stream] --> T
```

- **Data layer (Python):** loaders for NSE bhavcopy, XBRL filings, index files, F&O bhavcopy and the Damodaran datasets, written into DuckDB. Every dataset carries an as-of date and a coverage label.
- **Analysts (Python):** each analyst is a persona prompt plus a schema. The figures it reads are computed in code beforehand, and the model only interprets them. A router sends each call through tiers of OpenAI-compatible providers (OpenRouter first, then NVIDIA NIM and OpenAI), or through a checked coding agent, with a monthly call ceiling and a reply cache.
- **Terminal (Rust):** an `axum` server on `127.0.0.1` holds the live quote hub and pushes changes over a WebSocket. It serves the stored analysis and answers the Fundamentals and valuation pages through warm Python helpers.
- **Agent interface (Python):** `src/athena/agent` holds the tool registry behind the `athena` command and the MCP server; `src/athena/chat` holds the dashboard chat's tool loop and policy.
- **Web app (TypeScript):** charts, options, screener, fundamentals and research views, plus the portfolio and chat columns, built with Vite and tested with Vitest.

---

## Design principles

- **The model never does arithmetic.** Every ratio, growth rate, valuation and z-score is computed in code. The model interprets; it does not calculate.
- **Ranges, not points.** Values are given as low, base and high, and conviction is capped until it is calibrated against outcomes.
- **Point-in-time honesty.** A verdict only sees data published by its as-of date, so nothing from the future leaks in. A backtest decides each day from that day's bars and earlier ones only, but its prices are adjusted with every corporate action known today, and its symbols come from today's instrument list; the report states both.
- **Honest coverage.** Missing data is named, and a stale dataset produces a refusal rather than a quiet guess.
- **Research never places orders.** Verdicts and the live stream are read-only. An optional broker desk exists, but it is off by default, paper trading comes first, and a real order needs limits you write by hand and a confirmation typed at a console.
- **Generic fixes.** A defect is fixed for every symbol, never patched for one ticker.

---

## Quick start

Requirements:
- **Python** 3.11 or newer.
- **Rust**: a stable toolchain.
- **Node.js** 20 or newer.
- **TA-Lib**: the C library that the Python `TA-Lib` package needs.

Development and testing have been on Windows 11. The Python and Rust parts are cross-platform, but the helper scripts are PowerShell.

```powershell
git clone https://github.com/maahin-1/athena-the-fund-manager.git
cd athena-the-fund-manager

# Python package and tests
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q

# Settings: copy the template and fill in only the keys you need
copy .env.example .env

# Build the market warehouse: prices, corporate actions, indices, packets (hours on first run)
python -m athena.warehouse.build --since 2024-01-01

# Analyse one stock from the command line
python -m athena.cli SBIN

# Start the terminal on 127.0.0.1:8700. It opens your browser and prints the link to use
scripts\terminal.ps1          # live prices (needs Angel One settings)
scripts\terminal.ps1 -Fake    # deterministic fake prices, no broker needed
```

**The data keeps itself fresh while the terminal is open.** Starting the terminal also starts one background supervisor (`athena.ops.supervisor`) that runs each data job when it is due: prices, derivatives, the event calendar, index membership, statements, shareholding, documents, annual-report history, the valuation snapshot and the health checks. One job runs at a time, a job that fails or is refused waits and tries again, and everything stops when the terminal closes. Nothing is registered with the operating system. `python -m athena.ops.supervisor --list` shows when each job last ran; `.athena/jobs.json` switches a job off or changes its gap; `terminal --no-jobs` turns the supervisor off. Without the terminal, `python -m athena.ops.supervisor` does the same.

**Using it safely.** What the ratings mean, what leaves your computer and how keys and real orders are handled: [docs/help.md](docs/help.md). The dashboard shows the same text in its chat column and on its first-run screen.

**Brokers.** Paper trading is the default. See [Brokers and orders](#brokers-and-orders).

**First run.** The dashboard opens with a "Before you start" screen. Add a model key or set up a coding agent in the chat column's Connections tab; see [How Athena reaches a model](#how-athena-reaches-a-model).

The older Streamlit dashboard also still runs:

```powershell
python -m athena.dashboard
```

---

## Configuration

All settings live in `.env`; [`.env.example`](.env.example) lists every key and says what needs it. Leave a key blank to switch off the feature that uses it. The offline test suite needs no keys at all.

| Key | Needed for |
| --- | --- |
| `NVIDIA_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY` | The LLM analysts, the judge and the chat (at least one is needed, unless a coding agent is set up). The dashboard's Connections tab can store these keys instead. |
| `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET` | The live price and options stream (read-only). |
| `KITE_API_KEY` and related keys | Optional Zerodha connection. |
| `FRED_API_KEY`, `HF_TOKEN` | Optional extras. |

Market data comes from free public sources: NSE and BSE archives, the exchange's XBRL filings, AMFI, Yahoo Finance and Damodaran's datasets. No paid data vendor is used.

---

## Project layout

| Path | What it holds |
| --- | --- |
| `src/athena/agents` | Analyst personas, schemas and the grounding checks. |
| `src/athena/council` | Evidence sheet, bull and bear debate, and the judge. |
| `src/athena/verdicts` | Verdict runner, typed decisions and settlement. |
| `src/athena/warehouse` | DuckDB market warehouse, the build, packets and the screen. |
| `src/athena/fundamentals` | XBRL ingest, statements, shareholding, documents and annual-report extraction. |
| `src/athena/valuation` | Discounted cash flow, cost of capital, scenarios and calibration. |
| `src/athena/derivs`, `src/athena/flow` | F&O history and the flow detectors. |
| `src/athena/retrieval` | Document search and red-flag review. |
| `src/athena/evaluation` | Scorecard, walk-forward tests and golden cases. |
| `src/athena/llm` | Provider router, coding-agent providers, key and settings store, call budget and reply cache. |
| `src/athena/agent` | The tool registry, the `athena` command and the MCP server. |
| `src/athena/chat` | The dashboard chat: tool loop, policy, history and confirm cards. |
| `terminal/src` | Rust server: live quote hub, Angel One stream and API. |
| `terminal/web` | TypeScript web terminal. |
| `PRD.md`, `TRD.md` | Product requirements and the technical record of every design decision. |

---

## Testing

```powershell
python -m pytest -q                      # about 6,000 Python tests
cd terminal; cargo test                  # about 590 Rust tests
cd terminal\web; npx vitest run          # about 1,450 web tests
```

The tests run offline against fixtures, so they need no network access and no keys. A CI gate pins the exact Python and Rust counts (`ci/expected-counts.json`: 5,936 Python and 586 Rust), so a test cannot be dropped without the change being explained. The Damodaran golden tests need his workbooks and are skipped when they are absent.

---

## Honest status

Athena is a working research tool, still at the research stage.

- **Not yet shown to beat the market:** on the verdicts and logs held so far, no analyst has shown statistically meaningful skill against a plain baseline. That is why conviction is capped and damped until calibration says otherwise. The numbers are in [What we tested, and what did not work](#what-we-tested-and-what-did-not-work).
- **Council on trial:** the council runs beside the blended verdict and does not replace it. It will only be promoted if it beats the blend on settled outcomes.
- **Cost estimates unverified:** trading-cost rates follow the broker's published schedule. They still have to be checked against a real contract note.
- **Indian markets only:** coverage is Indian equities, ETFs and F&O. Bonds and mutual funds are planned.

---

## FAQ

### What is Athena?
Athena is an open-source, self-hosted AI fund manager and research terminal for the Indian stock market. Several specialist LLM agents analyse a stock from figures computed in code. A council resolves their disagreements, and the result is shown in a live trading terminal with charts, an options chain and a screener.

### Is Athena free?
Yes. The code is open source under the MIT licence and the market data comes from free public sources. The only costs are optional LLM API calls, and the free NVIDIA NIM and OpenRouter tiers work.

### Does Athena trade automatically or place orders?
Not by itself. Research verdicts, the live stream, the portfolio column and the chat are read-only or paper-only. Trading is paper by default; a real order is sent only when a person has set live mode, written the limits file and types the confirmation at a console, and no coding agent or chat message can do that for them. None of the broker adapters has been tried with a real account yet. See [docs/brokers/README.md](docs/brokers/README.md).

### Which markets and instruments does it cover?
NSE-listed stocks and ETFs, plus index and stock futures and options (NFO) for the derivatives views. Bonds and mutual funds are on the roadmap.

### Which AI models does it use?
Any OpenAI-compatible provider, with OpenRouter first, then NVIDIA NIM and OpenAI, routed by tier: cheap, mid, strong and judge. You can also use a coding agent as the model, after a check and a warning about vendor terms: Claude Code with its tools off, or Codex and Gemini CLI contained (Gemini CLI has never been run with Athena). In Settings you can pick the model for the analysts, the judge and the chat. A monthly call ceiling and a reply cache keep costs bounded.

### Can I use Athena from Claude Code, Codex or another coding agent?
Yes, as tools: `athena agents setup <agent>` prints the MCP configuration. See [Use Athena from a coding agent](#use-athena-from-a-coding-agent).

### How is Athena different from other AI trading agent projects?
The models never compute figures; code does, and a numeric consistency check rejects any number that is not in the data (a number that is in the data but attached to the wrong metric is caught only under the typed-claims contract). Every analysis respects the as-of date, so backtests see no future data. Each verdict is turned into a typed decision and settled after costs against the Nifty 50. And it ships a full live terminal, not just a notebook.

### Can I use it for US or other stocks?
Not yet. The loaders, calendars and filings are specific to NSE. The agent and council layers are market-agnostic, but other markets would need their own data loaders.

### Is this investment advice?
No. See the disclaimer below.

---

## Disclaimer

Athena is open-source research software that you run on your own computer. It is not investment advice, not a research report and not a recommendation to buy, sell or hold any security. Its ratings (Buy, Sell, Hold, Review, technical "buy" or "sell" readings) are produced by software and language models from data that may be delayed, incomplete or wrong. In our own tests they have not beaten simple baselines (see [What we tested](#what-we-tested-and-what-did-not-work)).

The author and contributors are not registered with SEBI as investment advisers or research analysts, and do not offer advice, research, portfolio management or strategies to anyone. Nothing in this repository, its screenshots or its examples is a view on any security.

Trading is paper by default. If you connect a broker and turn on real orders, every order is yours: you set the limits, you confirm each order at a console, and you are responsible for following your broker's terms and SEBI and exchange rules, including the rules on API and algorithmic trading.

Data comes from public websites and your own broker and model accounts, under those providers' terms. You are responsible for your use of them. The software is provided "as is", without warranty, under the MIT License.

Talk to a SEBI-registered investment adviser before making investment decisions.

Third-party software and its notices, including the chart library, are listed in [NOTICE](NOTICE).

---

## License

Licensed under the [MIT License](LICENSE). Copyright (c) 2026 maahin-1. Versions published before the change to MIT were released under Apache-2.0, and a copy received then stays under those terms.

*Keywords: AI fund manager, AI stock analysis, LLM trading agents, multi-agent investment research, Indian stock market, NSE, Nifty 50, stock screener, options chain, Greeks, Bloomberg terminal alternative, Angel One SmartAPI, XBRL fundamentals, discounted cash flow valuation, DuckDB, Rust, TypeScript, open source.*
