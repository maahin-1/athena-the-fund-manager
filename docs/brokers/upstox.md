# Upstox live adapter

Code: `src/athena/brokers/live/upstox.py` (`UpstoxBroker`, registry key `upstox`). Delivery (product `D`) limit orders, `DAY` validity, NSE/BSE equity, long only.

## Rules since 1 April 2026
From 1 April 2026 place, modify, cancel and similar calls need a registered static IP (one primary, one secondary, IPv4 or IPv6, one change per calendar week); holdings, positions and funds are not restricted. Algorithms above 10 orders per second must be registered and carry an algo id; an order from an Algo App must carry the configured name in `X-Algo-Name`. Market orders are blocked for API users (UDAPI1158). Source: Upstox's algo-trading circular page and the place-order page, read 2026-12-22. Athena sends delivery LIMIT, DAY orders one at a time, each typed at a console, sends no algo name, and does not know or check your registered address. See [verification-2026-12.md](verification-2026-12.md) for what was read in the documentation on 2026-12-22, what the offline tests cover, and what only a real account can show. No real order has been sent through this adapter.

## Access steps
1. Open an Upstox account, create an app in the Upstox developer console (My Apps), set a redirect URL you control.
2. Register a static IP (one primary, one secondary) in the app. Order calls from any other IP are rejected. Reads are not restricted.
3. Put the settings below in the settings file (never in code or chat).

## Settings (names only)
- `UPSTOX_ACCESS_TOKEN` (required): today's token.
- `UPSTOX_API_KEY`, `UPSTOX_API_SECRET`, `UPSTOX_REDIRECT_URI` (optional): only the daily login helpers need them.

## Daily token step
The token dies at 03:30 the next morning, whatever time it was made; there is no refresh token for trading. Each trading day: open `authorize_url(api_key, redirect_uri, state)`, log in, copy `code` from the redirect (check `state` matches), call `exchange_auth_code(api_key, api_secret, code, redirect_uri)`, and store the result in `UPSTOX_ACCESS_TOKEN`. No browser automation.

## Behaviour
- Place and cancel use the v3 order API (host `api-hft.upstox.com`), which Upstox documents as the current one. Reads use v2.
- `tag` carries the client order id (max 40 characters). An id that is longer, or has characters outside letters, digits, `-` and `_`, is replaced by a 40-character hash; the ledger still maps it.
- Symbols resolve through the instruments file (`NSE.json.gz`), equity (`NSE_EQ`, type `EQ`) only, cached at `.athena/broker/upstox-instruments-<EXCH>.json` and fetched again after each 6 AM India-time refresh of Upstox's files. Unknown or ambiguous symbol: error, nothing sent.
- Statuses: all 17 of the appendix are mapped (pending/open/modify/cancel-pending -> `open`, `complete` -> `filled`, `cancelled*` -> `cancelled`, `rejected`). Any other text raises.
- `order_timestamp` has no zone in the docs (the order-book page does not state one); it is read as IST (+05:30) and written as ISO-8601 with that offset.
- Order-book rows that are not delivery limit orders on NSE/BSE are left out of `orders()`.
- Limits: order APIs 10/s, 500/min, 2000 per 30 min; other APIs 50/s, 500/min, 2000 per 30 min. Order window 05:30 to 24:00 IST. No paid plan is named on the pages read.

## Read in the documentation (pages read 2026-12-22; code first read 2026-10-29)
- https://upstox.com/developer/api-documentation/v3/place-order/ (URL, body, `tag` max 40, response `data.order_ids`; market orders blocked; `is_amo` is ignored and an after-market order is inferred from the session, which the adapter notes in a comment)
- https://upstox.com/developer/api-documentation/v3/cancel-order/ (DELETE, `order_id` query)
- https://upstox.com/developer/api-documentation/get-order-book/ (URL, fields)
- https://upstox.com/developer/api-documentation/get-holdings/
- https://upstox.com/developer/api-documentation/get-user-fund-margin/ (funds, `data.equity.available_margin`, `used_margin`; a v3 funds endpoint with a different shape also exists)
- https://upstox.com/developer/api-documentation/appendix/order-status/ (all 17 statuses)
- https://upstox.com/developer/api-documentation/get-token/ and /authentication/ (token until 03:30 next day)
- https://upstox.com/developer/api-documentation/instruments/ (files refreshed daily at around 6 AM)
- https://upstox.com/developer/api-documentation/rate-limiting/ and /error-codes/ (UDAPI100050 invalid token, HTTP 401)
- https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/ (static IP, algo id, `X-Algo-Name`)

## Not stated, or not checked
- The time zone of `order_timestamp`; the character set of `tag` (only the 40-character limit is given); the shape of an error body (the error codes page points to a page not read).
- Whether an order from a personal app below 10 orders per second needs `X-Algo-Name` (the adapter sends none).
- Authorize dialog host (the page gives the path only); the `BSE.json.gz` name and BSE trading-symbol form.
- Whether `quantity` in holdings includes `t1_quantity`; whether a bare-array or wrapped order-book answer is current (both accepted).
- The funds page names no end date for v2 while a v3 endpoint exists.
- Never run against a live account; nothing here has touched the real trading endpoints.
