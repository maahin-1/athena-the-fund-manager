"""The help page, the first-run text and the notices: the dashboard carries the wording of the compliance review, and these tests keep
the copies equal. The review itself (docs/compliance/) is not in git, so its wording is written out here."""
from __future__ import annotations

import json
import re
from pathlib import Path

from athena.agent.t_status import SUBSCRIPTION_WARNING

ROOT = Path(__file__).resolve().parents[1]
WEB_SRC = ROOT / "terminal" / "web" / "src"

# Section 6.4 of the compliance review, each heading and paragraph, word for word.
REVIEWED_HELP = [
    "# Using Athena safely",
    "**What Athena is.** Open-source research software for Indian stocks, run on your own computer. It is not advice, not a research report, and not a SEBI-registered service. The people who wrote it are not registered advisers or research analysts.",
    "**What the ratings mean.** Buy, Sell, Hold and Review come from written rules applied to what several language models said about figures computed in code. Conviction is cut down because the models have not beaten simple baselines in our tests. Treat a rating as a starting point for your own reading.",
    "**What leaves your computer.**",
    "- To your model provider (OpenRouter, NVIDIA, OpenAI, or a coding agent you pick): the figures, filing passages and headlines used for an analysis; your chat messages; and, only if you turn on broker tools, your funds, holdings and orders. Free tiers may keep or train on what you send. OpenRouter lets you turn that off in its privacy settings. NVIDIA's free catalogue is meant for evaluation.",
    "- To your broker: logins and orders, from your own account.",
    "- To public websites (NSE, news sites, Wikipedia, SEBI, RBI): ordinary requests for public pages and files. NSE's terms restrict automated collection; you are responsible for how you use it.",
    "- Nothing is sent to the Athena authors. There is no telemetry.",
    "**Coding agents as models.** If you pick Claude Code, Athena runs your own installed copy under your own account and that vendor's terms, with its own tools switched off. Codex and Gemini CLI can also be picked, after you tick a warning in Connections: their own tools (files, shell, network) cannot be switched off, so Athena runs them contained (an empty folder, no keys, their sandbox or a deny-all policy), refuses any answer in which they used a tool, and never sends them broker data. It cannot stop a tool from reading a file before the answer is refused. Other coding tools are not used as models. Some vendors do not allow subscription sign-ins to be used by other software; use an API key where the vendor asks for one.",
    "**Real orders.** Paper is the default. Real orders need a limits file you write, a static IP registered with your broker (required since 1 April 2026), and a confirmation you type at a console. Athena sends delivery limit orders only, one at a time. Do not run it for other people's accounts.",
    # The last sentence was amended on 24 December 2026 (the key fields moved to Connections) and AWAITS THE OWNER'S REVIEW.
    "**Keys.** Stored in `.athena/keys.json` on this computer, shown back only as \"set\" or \"not set\", and sent only to their own provider. Delete them in the Connections tab.",
]


def _ts_lines(path: Path, name: str) -> list[str]:
    """The strings of ``export const NAME = [ "...", ... ];`` (one JSON string per line)."""
    source = path.read_text(encoding="utf-8")
    block = re.search(rf"export const {name} = \[\n(.*?)\n\];", source, re.S)
    assert block, f"{name} not found in {path.name}"
    return [json.loads(line.strip().rstrip(",")) for line in block.group(1).split("\n")]


def _ts_string(path: Path, name: str) -> str:
    source = path.read_text(encoding="utf-8")
    found = re.search(rf"export const {name} =\s*(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*');", source)
    assert found, f"{name} not found in {path.name}"
    literal = found.group(1)
    return json.loads(literal) if literal.startswith('"') else literal[1:-1]


# Added by the owner's decision (21 December 2026), not part of the review: one sentence at the end of the coding agents paragraph, and a section on keys and settings.
# The coding agents paragraph above was amended on 24 December 2026 (more-agents design section 8, wording A2) and AWAITS THE OWNER'S REVIEW: Codex and Gemini CLI
# can now be picked, contained, after their warning is accepted; other coding tools are still not used.
ADDED_SENTENCE = " Using a subscription this way may breach the vendor's terms and can get your account limited."
ADDED_SECTION_HEAD = "**Adding a key and what each setting does.**"
MODELS_SECTION_HEAD = "**Which model answers, and Connections.**"
CHOOSING_SECTION_HEAD = "**Choosing models.**"
QUICK_SECTION_HEAD = "**Quick answers and the portfolio guide.**"
JOBS_SECTION_HEAD = "**Background data jobs.**"


def test_help_page_is_the_reviewed_wording() -> None:
    page = (ROOT / "docs" / "help.md").read_text(encoding="utf-8")
    blocks = [line for line in page.split("\n") if line.strip()]
    kept = [b for b in blocks if not b.startswith(ADDED_SECTION_HEAD)]
    section_at = next(i for i, b in enumerate(blocks) if b.startswith(ADDED_SECTION_HEAD))
    # every reviewed heading and paragraph is there, word for word, in order; the coding agents paragraph has the one added sentence after it
    expected = [b + ADDED_SENTENCE if b.startswith("**Coding agents as models.**") else b for b in REVIEWED_HELP]
    assert kept[: len(expected)] == expected
    assert blocks[: section_at] == expected  # the added sections come after the reviewed text
    assert blocks[section_at].startswith(ADDED_SECTION_HEAD)
    # after the reviewed text come the added sections in this order: the settings, the models and Connections (added with the chat column's badge), choosing models (added with the model picker),
    # the quick answers and the portfolio guide, and the data jobs (added with the Jobs panel). Each is one paragraph and then its own list items, and nothing else.
    heads = [ADDED_SECTION_HEAD, MODELS_SECTION_HEAD, CHOOSING_SECTION_HEAD, QUICK_SECTION_HEAD, JOBS_SECTION_HEAD]
    at = [next(i for i, b in enumerate(blocks) if b.startswith(head)) for head in heads]
    assert at == sorted(at) and at[0] == section_at
    for start, end in zip(at, [*at[1:], len(blocks)]):
        assert all(b.startswith("- **") for b in blocks[start + 1 : end])
        assert end - start >= 4  # the head and at least three items
    assert "\r" not in page


def test_help_page_says_how_to_add_a_key_and_what_each_setting_does() -> None:
    page = (ROOT / "docs" / "help.md").read_text(encoding="utf-8")
    for word in ("Keys.", "Providers.", "Coding agent.", "Judge.", "Broker tools.", "Save", "free catalogue"):
        assert word in page
    # the key fields are in Connections, not in Settings
    keys = next(line for line in page.split("\n") if line.startswith("- **Keys.**"))
    for word in ("Connections", "Save key", "Delete key"):
        assert word in keys, word
    assert "settings panel" not in page


def test_readme_says_codex_and_gemini_can_be_picked_contained_and_that_gemini_was_never_run() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for gone in ("Only Claude Code is supported", "**Codex** is not", "cannot be used that way", "Codex, Gemini CLI and Antigravity are listed as not supported",
                 "Settings can store these keys", "coding agent in the chat column's Settings", "(Codex, opencode and so on)"):
        assert gone not in readme, gone
    models = readme[readme.index("## How Athena reaches a model") : readme.index("## Brokers and orders")]
    for word in ("Codex", "Gemini CLI", "contained", "warning", "never been run", "broker data"):
        assert word in models, word


def test_agents_doc_says_what_stays_open_with_the_contained_agents() -> None:
    doc = (ROOT / "docs" / "agents.md").read_text(encoding="utf-8")
    shared = doc[doc.index("#### Contained agents") : doc.index("#### Codex")]
    for word in ("only the tool use the agent reports", "env files", "settings, hooks and extensions", "home folder", "types or pastes", "not filtered"):
        assert word in shared, word
    codex = doc[doc.index("#### Codex") : doc.index("#### Gemini CLI")]
    assert "-c web_search=disabled" in codex


def test_dashboard_help_text_matches_docs_help() -> None:
    page = (ROOT / "docs" / "help.md").read_text(encoding="utf-8").rstrip("\n")
    assert "\n".join(_ts_lines(WEB_SRC / "helptext.ts", "HELP_LINES")) == page


def test_first_run_text_has_each_point() -> None:
    source = (WEB_SRC / "firstrun.ts").read_text(encoding="utf-8")
    text = "\n".join(_ts_lines(WEB_SRC / "firstrun.ts", "FIRST_RUN_LINES"))
    assert "FIRST_RUN_TITLE = 'Before you start'" in source
    assert "UNDERSTAND_LABEL = 'I understand'" in source and "HELP_LABEL = 'Read the help page'" in source
    assert text.startswith("Athena is research software running on this computer. It is **not investment advice** and not a recommendation to buy or sell anything.")
    assert "have not beaten simple baselines" in text
    assert "**Trading is paper by default.** Real orders need a limits file you write, a broker you connect, and an order you type back at a console. Nothing here can send a real order by itself." in text
    assert "**What leaves this computer:** the figures, filings and headlines an analysis uses go to the model provider you choose. If you turn on broker tools in the chat, your holdings and orders go there too. Free model tiers may keep or learn from what you send." in text
    assert "**Your keys** stay in this computer's `.athena` folder and go only to their own provider." in text
    assert "**Your responsibility:** your trades, your broker's API rules (static IP, order limits), and the terms of each data and model provider." in text


def test_subscription_warning_is_the_same_in_python_and_typescript() -> None:
    assert _ts_string(WEB_SRC / "settings.ts", "SUBSCRIPTION_WARNING") == SUBSCRIPTION_WARNING


def test_broker_tools_notice_names_funds_holdings_and_orders() -> None:
    notice = _ts_string(WEB_SRC / "settings.ts", "BROKER_TOOLS_NOTICE")
    assert notice == "Broker tools send your funds, holdings and orders to the model provider you chose. Free model tiers may keep or learn from what you send."
    for word in ("funds", "holdings", "orders"):
        assert word in notice


def test_chat_footer_and_verdict_notice_are_the_agreed_lines() -> None:
    assert _ts_string(WEB_SRC / "chat.ts", "CHAT_FOOTER") == "Answers are written by a language model and can be wrong. Not investment advice."
    from athena.disclaimer import VERDICT_NOTICE

    assert _ts_string(WEB_SRC / "disclaimer.ts", "VERDICT_NOTICE") == VERDICT_NOTICE


def test_the_help_page_tells_what_the_jobs_panel_does_and_that_the_schedule_is_off_until_asked() -> None:
    page = (ROOT / "docs" / "help.md").read_text(encoding="utf-8")
    jobs = page[page.index(JOBS_SECTION_HEAD) :]
    for word in ("switch", "Run now", "0.25 to 744", "may have started", "Off unless you ask", "athena jobs schedule off", "network"):
        assert word in jobs, word


def test_help_explains_connections_and_simple_answers() -> None:
    page = (ROOT / "docs" / "help.md").read_text(encoding="utf-8")
    models = page[page.index(MODELS_SECTION_HEAD) : page.index(CHOOSING_SECTION_HEAD)]
    for word in ("Connections", "cannot be connected", "not detected", "Sign in", "Connect", "Google", "Gmail", "Codex", "Gemini CLI", "Antigravity", "never reads", "family", "API key", "coding agent",
                 "I have read this", "Withdraw", "codex login", "your own terminal", "Probe the sandbox", "one probe of one path", "not established", "never been run",
                 "read and accept the warning", "for Claude Code too", "funds, holdings or orders"):
        assert word in models, word
    assert "what was seen" in models  # the probe's line reports what was seen, not what is true
    assert "Codex cannot be run" not in models
    choosing = page[page.index(CHOOSING_SECTION_HEAD) : page.index(QUICK_SECTION_HEAD)]
    for word in ("Analysts", "Judge", "Chat", "Automatic", "Other model id", "fall back if it fails", "Models:", "(fallback)", "up to 4", "https://", "127.0.0.1", "localhost", "\"set\" or \"not set\"",
                 "funds, holdings and orders", "never gets them", "opencode", "MCP server", "docs/agents.md",
                 "Refresh models", "built-in", "bundled with Codex", "Show other models", "HTTP proxy", "private network"):
        assert word in choosing, word
    quick = page[page.index(QUICK_SECTION_HEAD) : page.index(JOBS_SECTION_HEAD)]
    for word in ("not a live price", "last stored daily close", "Answer simple questions without a model", "Copy check command", "never logs in", "set", "not set"):
        assert word in quick, word
