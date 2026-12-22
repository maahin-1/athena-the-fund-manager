# Zerodha (Kite Connect v3) live adapter

Code: `src/athena/brokers/live/zerodha.py`. Delivery (CNC) limit orders only, long only.

## Rules since 1 April 2026
A static IP is required for API order placement from 1 April 2026; reads and the order book work from any address; one or two addresses, changeable once per calendar week (Zerodha's support article on static IP, read 2026-12-22). The terms (https://kite.trade/terms, clause 2e) say the APIs are not meant for fully automated trades without manual intervention, a static IP may be registered only by retail clients who meet SEBI's "tech-savvy" description, and no third party may use the registered address (clause 13). Athena sends delivery LIMIT, DAY orders one at a time, each typed at a console; it does not know or check your registered address, and whether a typed confirmation is the "manual intervention" of clause 2e is for you to decide. See [verification-2026-12.md](verification-2026-12.md) for what was read in the documentation on 2026-12-22, what the offline tests cover, and what only a real account can show. No real order has been sent through this adapter.

## Getting API access
1. Have a Zerodha trading account, then create a developer app at https://developers.kite.trade (needs the account login).
2. Set the app's redirect URL to `http://127.0.0.1:5000/` (what the login helper listens on).
3. Copy the app's API key and secret into the settings file.

## Settings (names only)
- `KITE_API_KEY` (required)
- `KITE_ACCESS_TOKEN` (required; renewed daily)
- `KITE_API_SECRET` (optional for the adapter; the daily login step needs it)

## Daily step
The access token expires every morning (about 6 AM). Each trading day run:

    python -m athena.brokers.kite_login --listen

An expired token shows up as HTTP 403 TokenException; the adapter turns it into an error that says the daily token expired and names this command.

## Cost
Per the user's note and not re-verified here: orders work on the free Personal plan; market data (quotes, historical candles) needs the paid Connect plan. The current price was not read from the docs page (https://kite.trade/docs/connect/v3/ gave no pricing), so check the developer portal.

## How the API is mapped
- Header: `Authorization: token api_key:access_token`, `X-Kite-Version: 3`.
- Funds: `GET /user/margins/equity`; cash = `available.cash`, reserved = `utilised.debits` (equals `net`/`live_balance` in the docs' example). Collateral is not counted.
- Holdings: `GET /portfolio/holdings`; quantity = `quantity` (settled, T+2) + `t1_quantity` (T+1 quantity), so freshly bought shares count as owned. Pledged shares are not added.
- Orders: `GET /orders` (today only). `OPEN`, `TRIGGER PENDING`, `UPDATE`, `MODIFIED`, `PUT ORDER REQ RECEIVED`, `VALIDATION PENDING`, `OPEN PENDING`, `MODIFY VALIDATION PENDING`, `MODIFY PENDING`, `CANCEL PENDING`, `AMO REQ RECEIVED` = open; `COMPLETE` = filled; `CANCELLED`; `REJECTED`. Any other status is an error. A partly filled open order stays open with `filled_quantity`. Non-CNC orders (the person's own) are left out.
- Place: `POST /orders/regular`, form body with `tradingsymbol, exchange, transaction_type, quantity, product=CNC, order_type=LIMIT, price, validity=DAY, tag`.
- `tag`: docs say alphanumeric, max 20 characters; the tag is `A` + 19 hex characters of sha256(client order id).
- Cancel: `DELETE /orders/regular/:order_id`.
- `order_timestamp` has no zone in the string; the response-structure page says timestamps are India time, and it is read as +05:30. The order's `tag` is read back and mapped to the client order id.

## Read in the documentation (2026-12-22; code first read 2026-10-29)
- https://kite.trade/docs/connect/v3/orders/ (endpoints, form fields, `tag` of up to 20 alphanumeric characters, the statuses)
- https://kite.trade/docs/connect/v3/portfolio/ (holdings fields), /user/ (margins, `Authorization: token`, token ends 6 AM next day)
- https://kite.trade/docs/connect/v3/exceptions/ (error body, TokenException with 403, **rate limits**: orders 10 per second, 400 per minute, 5,000 per day, 25 modifications per order, HTTP 429)
- https://kite.trade/docs/connect/v3/response-structure/ (form-encoded POST, timestamps in India time)
- https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip (static IP) and https://kite.trade/terms (clauses 2a, 2e, 4b, 13)

## Not stated, or not checked
- Nothing has touched a real account or any live endpoint; the tests use a fake transport with fixtures shaped like the docs.
- The rate limits are published but the adapter enforces none (nor do the other four).
- Whether holdings `quantity` already includes `collateral_quantity`; the status `UPDATE` (in the adapter's open set, on no page read); the `X-Kite-Version` header on the pages read; any ban on market or IOC orders and any algo id rule (none found on the Kite Connect pages); plan prices.
