"""The "not investment advice" wording shown beside ratings; the web copy is ``terminal/web/src/disclaimer.ts``.

An older, shorter line, ``DISCLAIMER`` in ``orchestrator/report.py`` (and its copy in ``backtest/cli.py``), still ends the command-line report, the backtest
text and the Streamlit captions.

It is added to what a person or a coding agent reads. It is not stored with a verdict and not sent to a model.
"""
from __future__ import annotations

# under a printed rating
VERDICT_NOTICE = (
    "Software-generated rating from public data, not investment advice or a recommendation. "
    "Not shown to beat simple baselines. Check the figures yourself; any trade is your decision."
)
# the ``disclaimer`` field of an agent tool's answer
ENVELOPE_NOTICE = "Software-generated rating from public data, not investment advice or a recommendation; not shown to beat simple baselines."
