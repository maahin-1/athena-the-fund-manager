import logging
import os
import sys

import logzero
import pytest

from athena.brokers import angel_login as a
from athena.contracts import AthenaError


class FakeConnect:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def __call__(self, api_key):
        self.api_key = api_key
        return self

    def generateSession(self, client, pin, code):
        self.calls.append((client, pin, code))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def getfeedToken(self):
        return "FEED"


GOOD = {"status": True, "data": {"jwtToken": "JWT", "refreshToken": "REF"}}


def test_login_makes_the_code_from_the_secret_and_returns_a_session_that_hides_its_tokens():
    connect = FakeConnect(GOOD)
    session = a.login("key", "A1", "1234", "S3CR3T", connect, lambda secret: "123456")
    assert connect.api_key == "key" and connect.calls == [("A1", "1234", "123456")]
    assert session.jwt_token == "JWT" and session.feed_token == "FEED" and session.client_code == "A1"
    assert "JWT" not in repr(session) and "FEED" not in repr(session) and "A1" in repr(session)


def test_a_refusal_or_a_failure_is_an_error_that_never_holds_the_pin_the_secret_or_a_token():
    with pytest.raises(AthenaError) as info:
        a.login("key", "A1", "1234", "S3CR3T", FakeConnect({"status": False, "message": "Invalid totp"}), lambda s: "1")
    assert "Invalid totp" in str(info.value) and "1234" not in str(info.value) and "S3CR3T" not in str(info.value)
    with pytest.raises(AthenaError) as info:
        a.login("key", "A1", "1234", "S3CR3T", FakeConnect(ConnectionError("1234 S3CR3T")), lambda s: "1")
    assert "ConnectionError" in str(info.value) and "1234" not in str(info.value) and "S3CR3T" not in str(info.value)

    def bad_secret(secret):
        raise ValueError("Non-base32 digit found")

    with pytest.raises(AthenaError) as info:
        a.login("key", "A1", "1234", "S3CR3T", FakeConnect(GOOD), bad_secret)
    assert "TOTP" in str(info.value) and "S3CR3T" not in str(info.value)


def test_main_reports_success_without_printing_a_secret_and_names_what_is_missing(tmp_path, capsys):
    path = tmp_path / "settings"
    path.write_text("ANGEL_API_KEY=key\nANGEL_CLIENT_CODE=A1\nANGEL_PIN=4321\nANGEL_TOTP_SECRET=SHH\n", encoding="utf-8")
    assert a.main(["--check", "--env-file", str(path)], FakeConnect(GOOD), lambda s: "999999") == 0
    out = capsys.readouterr().out
    assert "login works for A1" in out and "4321" not in out and "SHH" not in out and "JWT" not in out and "FEED" not in out
    path.write_text("ANGEL_API_KEY=key\n", encoding="utf-8")
    assert a.main(["--check", "--env-file", str(path)], FakeConnect(GOOD)) == 1
    assert "ANGEL_PIN" in capsys.readouterr().out


# ---- the SDK must never write the login to a log or to stderr ----------------------------------------------------------------------------

PIN, CODE, KEY = "98765432", "246810", "KEY-abcdef123"


class LeakySdk:
    """Does what smartapi-python 1.5.3 does in `SmartConnect.__init__` and `_request` (the real one is not imported: its class body makes a network call): opens `logs/<date>/app.log`
    through logzero and logs the whole request at ERROR level, and also prints it to stderr."""

    def __init__(self, reply=GOOD):
        self.reply = reply
        self.seen_disabled = None

    def __call__(self, api_key):
        os.makedirs(os.path.join("logs", "2026-12-19"), exist_ok=True)
        logzero.logfile(os.path.join("logs", "2026-12-19", "app.log"), loglevel=logging.ERROR)
        logzero.logger.error(f"in the constructor: X-PrivateKey {api_key}")
        print(f"constructor stderr: {api_key}", file=sys.stderr)
        return self

    def generateSession(self, client, pin, code):
        self.seen_disabled = logzero.logger.disabled
        logzero.logger.error(f"Error occurred while making a POST request. Request: {{'clientcode': '{client}', 'password': '{pin}', 'totp': '{code}'}}")
        print(f"stderr: password={pin} totp={code}", file=sys.stderr)
        return self.reply

    def getfeedToken(self):
        logzero.logger.error("feed token read")
        print("stderr: feed", file=sys.stderr)
        return "FEED"


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    """Run in an empty folder, and record every record the logzero logger would hand to a handler."""
    monkeypatch.chdir(tmp_path)

    class Recorder(logging.Handler):
        def __init__(self):
            super().__init__(level=logging.DEBUG)
            self.lines = []

        def emit(self, record):
            self.lines.append(record.getMessage())

    handler = Recorder()
    logzero.logger.addHandler(handler)
    try:
        yield handler.lines
    finally:
        logzero.logger.removeHandler(handler)


def _files(root):
    return [str(p) for p in root.rglob("*") if p.is_file()]


def test_the_sdk_cannot_write_the_pin_the_code_or_the_key_to_a_log_file_or_stderr(recorded, tmp_path, capsys):
    sdk = LeakySdk()
    session = a.login(KEY, "A1", PIN, "S3CR3T", sdk, lambda secret: CODE)
    assert session.jwt_token == "JWT" and session.feed_token == "FEED"  # the login itself is untouched
    assert sdk.seen_disabled is True  # the logger was off while the SDK ran
    assert recorded == []  # no handler (the stderr one included) was given a record
    seen = capsys.readouterr()
    assert PIN not in seen.err and CODE not in seen.err and KEY not in seen.err and "stderr" not in seen.err
    assert PIN not in seen.out and CODE not in seen.out
    assert _files(tmp_path) == []  # no logs/<date>/app.log (the SDK's folder may exist; no file is written in it)


def test_a_refused_or_failed_login_writes_nothing_either(recorded, tmp_path, capsys):
    with pytest.raises(AthenaError):
        a.login(KEY, "A1", PIN, "S3CR3T", LeakySdk({"status": False, "message": "Invalid totp"}), lambda s: CODE)

    class Raises(LeakySdk):
        def generateSession(self, client, pin, code):
            logzero.logger.error(f"Request: {pin} {code}")
            print(f"stderr {pin} {code}", file=sys.stderr)
            raise ConnectionError(f"{pin} {code}")

    with pytest.raises(AthenaError) as info:
        a.login(KEY, "A1", PIN, "S3CR3T", Raises(), lambda s: CODE)
    assert PIN not in str(info.value) and CODE not in str(info.value)
    assert recorded == [] and _files(tmp_path) == []
    assert PIN not in capsys.readouterr().err


def test_a_constructor_that_raises_is_a_login_failure_without_its_text(recorded):
    def broken(api_key):
        logzero.logger.error(f"X-PrivateKey {api_key}")
        raise OSError(f"cannot reach with {api_key}")

    with pytest.raises(AthenaError) as info:
        a.login(KEY, "A1", PIN, "S3CR3T", broken, lambda s: CODE)
    assert "OSError" in str(info.value) and KEY not in str(info.value)
    assert recorded == []


@pytest.mark.parametrize("was", [False, True])
def test_the_logger_and_the_log_file_function_are_put_back_afterwards(recorded, was):
    real_logfile = logzero.logfile
    logzero.logger.disabled = was
    try:
        a.login(KEY, "A1", PIN, "S3CR3T", LeakySdk(), lambda s: CODE)
        assert logzero.logger.disabled is was and logzero.logfile is real_logfile
        with pytest.raises(AthenaError):
            a.login(KEY, "A1", PIN, "S3CR3T", LeakySdk({"status": False, "message": "no"}), lambda s: CODE)
        assert logzero.logger.disabled is was and logzero.logfile is real_logfile
        with pytest.raises(RuntimeError), a.quiet_sdk():
            raise RuntimeError("a failure inside the guard")
        assert logzero.logger.disabled is was and logzero.logfile is real_logfile
    finally:
        logzero.logger.disabled = False


def test_a_file_handler_an_earlier_sdk_object_left_behind_gets_nothing(recorded, tmp_path):
    earlier = tmp_path / "earlier.log"
    logzero.logfile(str(earlier), loglevel=logging.ERROR)  # as an earlier SmartConnect left it
    try:
        a.login(KEY, "A1", PIN, "S3CR3T", LeakySdk(), lambda s: CODE)
    finally:
        logzero.logfile(None)
    text = earlier.read_text(encoding="utf-8")
    assert PIN not in text and CODE not in text and KEY not in text
