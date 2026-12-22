# ICICI Direct (Breeze Connect) adapter

Module: `src/athena/brokers/live/icici.py` (`IciciBroker`, broker name `icici`). Delivery limit orders only, long only, NSE only.

## Rules since 1 April 2026
Orders must come from the static IP registered when the API key was obtained; the primary or secondary address can change once a week (the Breeze documentation and SDK page, read 2026-12-22; the page carries no 2026 date and no algo id rule). The documented limits are 100 calls per minute, 5,000 per day and a shared 10 orders per second; market orders are not permitted. **Breeze's order endpoints list NSE and NFO only and the page says BSE-listed securities are not available, so this adapter takes orders on NSE only** (an order on BSE is refused before anything is sent). Athena sends delivery limit, day orders one at a time, each typed at a console, and does not know or check your registered address. See [verification-2026-12.md](verification-2026-12.md) for what was read in the documentation on 2026-12-22, what the offline tests cover, and what only a real account can show. No real order has been sent through this adapter.

## Access steps
1. Register an app at the ICICI Direct API portal (api.icicidirect.com) to get an app key and a secret key. Register the static IP the orders will come from at the same time.
2. Put the three settings below in the settings file (never in code or chat).

## Settings (names only)
- `ICICI_APP_KEY`
- `ICICI_SECRET_KEY`
- `ICICI_SESSION_TOKEN` (changes every day)

## Daily session step
1. Open `https://api.icicidirect.com/apiuser/login?api_key=<url-encoded app key>` and log in.
2. Copy the `API_Session` value from the address bar after login.
3. Call `athena.brokers.live.icici.exchange_api_session(app_key, api_session)`; it returns the session token. Save it as `ICICI_SESSION_TOKEN`.
No browser automation is provided. A 401/403 from the API is reported as an expired session.

## Read in the documentation (2026-12-22; code first read 2026-10-29)
- https://api.icicidirect.com/breezeapi/documents/index.html : endpoints, order body fields, the eleven statuses, checksum rule (SHA256 of timestamp + body + secret key, "token " prefix, UTC ISO timestamp, 60 second tolerance), session flow, the funds sample (`allocated_equity`, `block_by_trade_equity`), `user_remark` rules, limits, the static IP rule, and that order endpoints list NSE and NFO only.
- https://github.com/Idirect-Tech/Breeze-Python-SDK (`breeze_connect.py`, `config.py`): base URL `https://api.icicidirect.com/breezeapi/api/v1/`, endpoints `funds`, `dematholdings`, `portfolioholdings`, `order` (GET list, POST place, DELETE cancel), body sent as raw `data` on every verb.
- Order placement body (cash): `stock_code, exchange_code, product=cash, action, order_type=limit, quantity, price, validity=day, user_remark`.

## Not stated, or not checked
- No real account was used: nothing was sent to any endpoint. All tests use a fake transport.
- Whether API order placement needs a separate activation, and how long a session token lasts: the pages read do not say.
- The `portfolioholdings` response fields (`average_price` is read; 2000-01-01 as from_date is a guess) and the largest length of `user_remark` (the adapter allows 40).
- The zone and format of `order_datetime` (assumed India time), the `{Success, Status, Error}` envelope and the HTTP code of a refusal (not shown in the extracts read), how an empty list is returned (null is treated as empty).
- The security master: the adapter's address `https://directlink.icicidirect.com/MotherAppMaster/SecurityMaster.zip` and the file names `NSEScripMaster.txt` and `BSEScripMaster.txt` are on no page read (the page names `StockScriptNew.csv`).
- Whether the SDK's extra empty body fields (`settlement_id`, `order_segment_code`, `lots`) are required for cash; they are not sent.
- `user_remark` allows no spaces or special characters, so a client order id with a hyphen is sent as `A` + 19 hex characters of its sha256.
