# Using Athena safely

**What Athena is.** Open-source research software for Indian stocks, run on your own computer. It is not advice, not a research report, and not a SEBI-registered service. The people who wrote it are not registered advisers or research analysts.

**What the ratings mean.** Buy, Sell, Hold and Review come from written rules applied to what several language models said about figures computed in code. Conviction is cut down because the models have not beaten simple baselines in our tests. Treat a rating as a starting point for your own reading.

**What leaves your computer.**
- To your model provider (OpenRouter, NVIDIA, OpenAI, or a coding agent you pick): the figures, filing passages and headlines used for an analysis; your chat messages; and, only if you turn on broker tools, your funds, holdings and orders. Free tiers may keep or train on what you send. OpenRouter lets you turn that off in its privacy settings. NVIDIA's free catalogue is meant for evaluation.
- To your broker: logins and orders, from your own account.
- To public websites (NSE, news sites, Wikipedia, SEBI, RBI): ordinary requests for public pages and files. NSE's terms restrict automated collection; you are responsible for how you use it.
- Nothing is sent to the Athena authors. There is no telemetry.

**Coding agents as models.** If you pick Claude Code, Codex or Gemini CLI, Athena runs your own installed copy under your own account and that vendor's terms. Some vendors do not allow subscription sign-ins to be used by other software; use an API key where the vendor asks for one.

**Real orders.** Paper is the default. Real orders need a limits file you write, a static IP registered with your broker (required since 1 April 2026), and a confirmation you type at a console. Athena sends delivery limit orders only, one at a time. Do not run it for other people's accounts.

**Keys.** Stored in `.athena/keys.json` on this computer, shown back only as "set" or "not set", and sent only to their own provider. Delete them from the settings panel.
