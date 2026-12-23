"""The dashboard's model settings operations, run by the terminal helper: how models are reached, store a provider key,
delete one. A key arrives as an argument of one request on the helper's stdin, is written to the key store and is never
printed, logged or put in a message."""
from __future__ import annotations

import contextlib
import sys
from collections.abc import Sequence

from athena.agent import tools
from athena.agent.envelope import dumps, fail, ok
from athena.llm import store
from athena.llm.envfile import DEFAULT_ENV_FILE as ENV_FILE
from athena.llm.router import PROVIDERS

PROVIDER_KEYS: dict[str, str] = {name: PROVIDERS[name].key_name for name in ("openrouter", "nvidia", "openai")}
KEYS_PATH = store.KEYS_PATH  # a seam the tests replace
_EXPECTED = f"one of {', '.join(PROVIDER_KEYS)}"


def _print(result: dict) -> int:
    print(dumps(result))
    return 0  # a refusal is an answer: the server shows its message


def _store_fault(error: str, hint: str) -> int:
    """A failure that is the key store's, not the caller's: the server answers it as its own error."""
    return _print({**fail(error, hint), "fault": "store"})


def models_status(argv: Sequence[str]) -> int:
    """The ``models_status`` tool's envelope. Whatever a library prints goes to stderr, not into the reply."""
    with contextlib.redirect_stdout(sys.stderr):
        tools.load_all()
        result = tools.call("models_status", {})
    return _print(result)


def key_set(argv: Sequence[str]) -> int:
    """``[provider, value]``: store the key. No answer repeats an argument, which may be the key in the wrong place."""
    if len(argv) != 2 or argv[0] not in PROVIDER_KEYS:
        return _print(fail("expected a provider and a key", _EXPECTED))
    provider, value = argv
    try:
        store.key_value(PROVIDER_KEYS[provider], value)
    except ValueError as error:  # the store's messages never hold the value
        return _print(fail(str(error), "paste the key as one word, without spaces or line breaks"))
    try:
        store.set_key(PROVIDER_KEYS[provider], value, KEYS_PATH)
    except ValueError as error:  # the value passed, so this is the store
        return _store_fault(str(error), "fix or delete the key store")
    except OSError as error:
        return _store_fault(f"the key store could not be written: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    return _print(ok({"provider": provider, "key": "set"}))


def oauth_start(argv: Sequence[str]) -> int:
    """``[callback base]``: begin the OpenRouter sign-in and answer with the URL to open. The argument is never echoed."""
    from athena.llm import oauth

    if len(argv) != 1:
        return _print(fail("expected the callback base", "http://127.0.0.1:<port>"))
    try:
        url = oauth.start(argv[0], path=oauth.PENDING_PATH)
    except ValueError:  # its message names the rule, not the value
        return _print(fail("the callback base is not accepted", "http://127.0.0.1:<port>"))
    except OSError as error:
        return _store_fault(f"the sign-in could not be saved: {type(error).__name__}", "check that .athena can be written")
    return _print(ok({"url": url}))


def oauth_finish(argv: Sequence[str]) -> int:
    """``[state, code]``: finish the sign-in and store the key. No answer repeats an argument or the key."""
    from athena.llm import oauth

    if len(argv) != 2:
        return _print(fail("expected the state and the code", "start the sign-in again"))
    try:
        oauth.finish(argv[0], argv[1], path=oauth.PENDING_PATH, keys_path=KEYS_PATH)
    except oauth.OAuthError as error:  # fixed text
        return _print(fail(str(error), "start the sign-in again"))
    tools.reset_secret_cache()
    return _print(ok({"provider": "openrouter", "key": "set"}))


def key_delete(argv: Sequence[str]) -> int:
    """``[provider]``: forget the stored key, and say whether the environment settings still set one."""
    if len(argv) != 1 or argv[0] not in PROVIDER_KEYS:
        return _print(fail("expected a provider", _EXPECTED))
    provider = argv[0]
    name = PROVIDER_KEYS[provider]
    try:
        store.delete_key(name, KEYS_PATH)
    except ValueError as error:
        return _store_fault(str(error), "fix or delete the key store")
    except OSError as error:
        return _store_fault(f"the key store could not be written: {type(error).__name__}", "check that .athena can be written")
    tools.reset_secret_cache()
    try:
        still = bool(store.environment_key(name, ENV_FILE))
    except OSError:  # the key is deleted; only what the environment settings say is unknown
        still = None
    return _print(ok({"provider": provider, "key": "not set", "still_set_in_environment": still}))
