import io
import json
import sys

from athena import terminal_helper


def fake_ops():
    def page(args):
        sys.stdout.write(json.dumps({"symbol": args[0], "price": args[-1]}))
        return 0

    def broken(args):
        raise RuntimeError("store locked")

    def refuses(args):
        raise SystemExit(2)

    return {"page": page, "valuation": broken, "chart_bars": refuses}


def test_each_request_gets_what_the_command_prints_and_failures_are_replies_not_crashes():
    lines = io.StringIO(
        "\n".join(
            [
                json.dumps({"id": 1, "op": "page", "args": ["TCS", "--price", "3200"]}),
                json.dumps({"id": 2, "op": "valuation", "args": ["TCS"]}),
                json.dumps({"id": 3, "op": "chart_bars", "args": []}),
                json.dumps({"id": 4, "op": "rm", "args": []}),
                json.dumps({"id": 5, "op": "page", "args": ["x" * 400]}),
                "not json",
            ]
        )
        + "\n"
    )
    out = io.StringIO()
    terminal_helper.serve(lines, out, fake_ops())
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert replies[0] == {"ready": True}
    assert replies[1]["ok"] is True and json.loads(replies[1]["out"]) == {"symbol": "TCS", "price": "3200"}
    assert replies[2] == {"id": 2, "ok": False, "error": "RuntimeError"}
    assert replies[3] == {"id": 3, "ok": False, "error": "exit 2"}
    assert replies[4]["error"] == "bad request" and replies[5]["error"] == "bad request"
    assert replies[6] == {"id": None, "ok": False, "error": "bad request"}


def test_the_real_operations_are_the_commands_the_server_ran():
    ops = terminal_helper.operations()
    from athena.flow import board
    from athena.fundamentals import page
    from athena.valuation import page as valuation
    from athena.warehouse import chart_bars

    chat = {name: ops[name] for name in terminal_helper.CHAT_OPERATIONS}
    jobs_ops = {name: ops[name] for name in terminal_helper.JOBS_OPERATIONS}
    connection_ops = {name: ops[name] for name in terminal_helper.CONNECTIONS_OPERATIONS}
    picker_ops = {name: ops[name] for name in terminal_helper.PICKER_OPERATIONS}
    ack_ops = {name: ops[name] for name in terminal_helper.ACK_OPERATIONS}
    assert {name: ops[name].__name__ for name in terminal_helper.OAUTH_OPERATIONS} == {"oauth_openrouter_start": "oauth_openrouter_start", "oauth_openrouter_finish": "oauth_openrouter_finish"}
    ops = {name: op for name, op in ops.items() if name not in terminal_helper.OAUTH_OPERATIONS}
    assert ops == {"page": page.main, "valuation": valuation.main, "chart_bars": chart_bars.main, "flow_board": board.main, "portfolio": terminal_helper.portfolio,
                   "models_status": terminal_helper.models_status, "models_key_set": terminal_helper.models_key_set, "models_key_delete": terminal_helper.models_key_delete, **chat, **jobs_ops,
                   **connection_ops, **picker_ops, **ack_ops}
    assert set(connection_ops) == {"connections_status", "broker_guide", "agent_login"} and all(op.__name__ == name for name, op in connection_ops.items())
    assert set(jobs_ops) == {"jobs_view", "jobs_set", "jobs_run"} and all(op.__name__ == name for name, op in jobs_ops.items())
    assert set(chat) == {"chat_history", "chat_clear", "chat_settings_get", "chat_settings_set", "models_settings_save", "setup_status"}


def test_picker_operations_registered():
    names = ("models_picker", "models_picks_save", "models_custom_save", "models_custom_delete", "models_custom_key_set", "models_custom_key_delete")
    assert terminal_helper.PICKER_OPERATIONS == names
    ops = terminal_helper.operations()
    assert all(name in ops and ops[name].__name__ == name for name in names)


def test_ack_operations_registered(tmp_path, monkeypatch):
    from athena import connections, terminal_models

    assert terminal_helper.ACK_OPERATIONS == ("agent_ack_set", "agent_ack_delete")
    ops = terminal_helper.operations()
    assert all(name in ops and ops[name].__name__ == name for name in terminal_helper.ACK_OPERATIONS)
    monkeypatch.setattr(connections, "ACKS_PATH", tmp_path / "agent_acks.json")
    monkeypatch.setattr(terminal_models, "MODELS_PATH", tmp_path / "models.json")
    monkeypatch.setattr(terminal_models, "CHECKS_PATH", tmp_path / "checks.json")
    for op, args in (("agent_ack_set", ["codex", "codex-2026-12-24"]), ("agent_ack_delete", ["codex"])):
        reply = terminal_helper.handle(ops, {"id": 9, "op": op, "args": args})
        assert reply["ok"] is True and json.loads(reply["out"])["ok"] is True, op


def test_picker_operations_answer_through_the_helper(tmp_path, monkeypatch):
    from athena import terminal_models

    for attribute, name in (("MODELS_PATH", "models.json"), ("KEYS_PATH", "keys.json"), ("CHECKS_PATH", "checks.json"), ("HEALTH_PATH", "health.json")):
        monkeypatch.setattr(terminal_models, attribute, tmp_path / name)
    reply = terminal_helper.handle(terminal_helper.operations(), {"id": 7, "op": "models_custom_delete", "args": ["id=ghost"]})
    assert reply["ok"] is True and json.loads(reply["out"])["data"] == {"id": "ghost", "deleted": True, "picks_cleared": []}
    too_many = terminal_helper.handle(terminal_helper.operations(), {"id": 8, "op": "models_picks_save", "args": ["x"] * 17})
    assert too_many == {"id": 8, "ok": False, "error": "bad request"}


def test_warming_runs_a_page_and_a_valuation_and_ignores_their_failure():
    called = []
    ops = {"page": lambda a: called.append(("page", a)) or 0, "valuation": lambda a: (_ for _ in ()).throw(RuntimeError("locked"))}
    terminal_helper.warm(ops)
    assert called == [("page", ["TCS"])]
