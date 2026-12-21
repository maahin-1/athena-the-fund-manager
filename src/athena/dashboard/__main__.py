"""`python -m athena.dashboard` opens the dashboard in the browser on 127.0.0.1; extra arguments go to Streamlit,
for example `--server.port 8600` or `--server.headless true`. An explicit `--server.address` wins."""
from __future__ import annotations

import sys
from pathlib import Path

APP = Path(__file__).with_name("app.py")
LOCAL_ADDRESS = "127.0.0.1"


def streamlit_argv(extra: list[str]) -> list[str]:
    """The command line for `streamlit run`: bound to 127.0.0.1 unless the caller names an address."""
    named = any(arg == "--server.address" or arg.startswith("--server.address=") for arg in extra)
    bind = [] if named else ["--server.address", LOCAL_ADDRESS]
    return ["streamlit", "run", str(APP), *bind, *extra]


def main(extra: list[str] | None = None) -> int:
    from streamlit.web import cli

    sys.argv = streamlit_argv(sys.argv[1:] if extra is None else extra)
    return cli.main()


if __name__ == "__main__":
    raise SystemExit(main())
