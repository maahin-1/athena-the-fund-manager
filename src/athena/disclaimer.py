"""The "not investment advice" wording shown beside ratings. This is the one Python copy; the web one is ``terminal/web/src/disclaimer.ts``.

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
