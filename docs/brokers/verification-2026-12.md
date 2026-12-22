# Broker verification, December 2026

Status: skeleton. The "Implements" parts below are read from the code only (the adapters under `src/athena/brokers/live/`). The "Checked against the published documentation" parts are filled in a later step and are empty now. Nothing in this report comes from a real account: no login, no funds read, no order was made, by a person or by a test.

Date of the code read: 2026-12-22, branch `feat/broker-report`.

## Summary

| Broker | Adapter | Documentation checked on | Differences found | Fixed | Offline tests | Real-account test |
|---|---|---|---|---|---|---|
| Angel One | `athena.brokers.live.angelone.AngelOneBroker` | not yet | not yet | not yet | not yet | none |
| Zerodha | `athena.brokers.live.zerodha.ZerodhaBroker` | not yet | not yet | not yet | not yet | none |
| Groww | `athena.brokers.live.groww.GrowwBroker` | not yet | not yet | not yet | not yet | none |
| ICICI Direct | `athena.brokers.live.icici.IciciBroker` | not yet | not yet | not yet | not yet | none |
| Upstox | `athena.brokers.live.upstox.UpstoxBroker` | not yet | not yet | not yet | not yet | none |

## Angel One (key `angelone`)

### Implements

- Class: `AngelOneBroker` in module `athena.brokers.live.angelone`.
- Settings names: `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET`; optional `ANGEL_PUBLIC_IP`, `ANGEL_MAC_ADDRESS`.
- Host: `https://apiconnect.angelone.in`.
- funds: GET `/rest/secure/angelbroking/user/v1/getRMS`
- holdings: GET `/rest/secure/angelbroking/portfolio/v1/getAllHolding`
- orders: GET `/rest/secure/angelbroking/order/v1/getOrderBook`
- place: POST `/rest/secure/angelbroking/order/v1/placeOrder`
- cancel: POST `/rest/secure/angelbroking/order/v1/cancelOrder` (the order's variety is read from the order book first; none known means nothing is sent)
- Order shape sent: variety NORMAL, order type LIMIT, product DELIVERY, duration DAY, price to two decimals, BUY or SELL, NSE or BSE, `ordertag` set.
- Status mapping: 18 mapped strings (15 open, complete, cancelled, rejected); any other status raises. An order is `filled` only when the broker says complete and the filled quantity equals the order quantity, else it raises.
- Client order id: used as the tag when 1 to 20 characters, else the first 20 characters of its SHA-256.
- Skips (before reading status or price): orders that are not DELIVERY, not LIMIT, or not on NSE or BSE.
- Time zone: update times carry no zone and are read as India time (+05:30).
- Caches under `.athena/broker/` (names only): `angelone-scrip-master.json` (instrument file, refreshed once per India-time day) and the write-ahead ledger `angelone-orders.json`.
- Login and expiry: the token comes from the login helper `athena.brokers.angel_login` on first use and is kept in memory; the adapter has no expiry check of its own and raises what the broker answers. The sent headers include a public IP: `ANGEL_PUBLIC_IP` when set, otherwise this machine's local address. Nothing is refused when it is unset, and the code cannot know which address the broker has registered (decision BR3: not built; the rule itself is read in a later step).

### Checked against the published documentation

_Not yet filled._

### Could not be checked

_Not yet filled._

### Offline tests

_Not yet filled._

### The paper path

_Not yet filled._

### Needs a real account

_Not yet filled._

### Defects found and fixed

- Finding 1 (open, fixed in a later step): an invalid-token answer is raised without naming the daily login step. Test: `test_an_expired_token_or_session_says_so_and_names_the_daily_step`.
- Finding 2 (open, fixed in a later step): a short credential echoed in a broker's error body is not removed from the error text. Test: `test_no_credential_appears_in_any_error_text`.

## Zerodha (key `zerodha`)

### Implements

- Class: `ZerodhaBroker` in module `athena.brokers.live.zerodha`.
- Settings names: `KITE_API_KEY`, `KITE_ACCESS_TOKEN`; optional `KITE_API_SECRET` (the daily login step only).
- Host: `https://api.kite.trade`.
- funds: GET `/user/margins/equity`
- holdings: GET `/portfolio/holdings`
- orders: GET `/orders`
- place: POST `/orders/{VARIETY}` (variety is `regular`; form body)
- cancel: DELETE `/orders/{VARIETY}/{order_id}` (the order id must match a plain id pattern, else nothing is sent)
- Order shape sent: product CNC, order type LIMIT, validity DAY, price to two decimals, BUY or SELL, NSE or BSE, `tag` set.
- Status mapping: 14 mapped strings (11 open, complete, cancelled, rejected); any other status raises. A complete order whose filled quantity differs from the order quantity raises.
- Client order id: the tag is "A" plus the first 19 hex characters of its SHA-256 (always, never the id itself); the tag is not read back, so listed orders carry no client order id.
- Skips (before reading status or price): orders that are not CNC, not LIMIT, or not on NSE or BSE.
- Time zone: `order_timestamp` carries no zone and is assumed to be India time (+05:30).
- Caches under `.athena/broker/` (names only): the write-ahead ledger `zerodha-orders.json`; no other cache.
- Login and expiry: the access token is a setting set by the daily login helper `athena.brokers.kite_login`; HTTP 403 is reported with a message that names the daily login step.

### Checked against the published documentation

_Not yet filled._

### Could not be checked

_Not yet filled._

### Offline tests

_Not yet filled._

### The paper path

_Not yet filled._

### Needs a real account

_Not yet filled._

### Defects found and fixed

- Finding 2 (open, fixed in a later step): a short credential echoed in a broker's error body is not removed from the error text. Test: `test_no_credential_appears_in_any_error_text`.

## Groww (key `groww`)

### Implements

- Class: `GrowwBroker` in module `athena.brokers.live.groww`.
- Settings names: `GROWW_ACCESS_TOKEN`; no optional settings.
- Host: `https://api.groww.in`.
- funds: GET `/v1/margins/detail/user`
- holdings: GET `/v1/holdings/user`
- orders: GET `/v1/order/list` (segment CASH, page size 100; a full page raises because no paging is built)
- place: POST `/v1/order/create`
- cancel: POST `/v1/order/cancel`
- Order shape sent: segment CASH, product CNC, order type LIMIT, validity DAY, BUY or SELL, NSE or BSE, `order_reference_id` set.
- Status mapping: 13 mapped strings (7 open, 3 filled, cancelled, rejected, failed read as rejected); any other status raises. An executed order whose filled quantity differs from the order quantity raises.
- Client order id: used as the reference when it is 8 to 20 alphanumeric characters with at most two hyphens, else "AT" plus 18 hex characters of its SHA-256.
- Skips (before reading status or price): orders that are not CNC, not LIMIT, or not on NSE or BSE.
- Time zone: times without a zone are read as India time (+05:30).
- Caches under `.athena/broker/` (names only): the write-ahead ledger `groww-orders.json`; no other cache.
- Login and expiry: the access token is a setting the person replaces each day; the adapter has no expiry check of its own and raises what the broker answers.

### Checked against the published documentation

_Not yet filled._

### Could not be checked

_Not yet filled._

### Offline tests

_Not yet filled._

### The paper path

_Not yet filled._

### Needs a real account

_Not yet filled._

### Defects found and fixed

- Finding 1 (open, fixed in a later step): an HTTP 401 is raised without naming the daily token step. Test: `test_an_expired_token_or_session_says_so_and_names_the_daily_step`.
- Finding 2 (open, fixed in a later step): a short credential echoed in a broker's error body is not removed from the error text. Test: `test_no_credential_appears_in_any_error_text`.

## ICICI Direct (key `icici`)

### Implements

- Class: `IciciBroker` in module `athena.brokers.live.icici`.
- Settings names: `ICICI_APP_KEY`, `ICICI_SECRET_KEY`, `ICICI_SESSION_TOKEN`; no optional settings.
- Host: `https://api.icicidirect.com/breezeapi/api/v1/`; every call is signed (checksum header) and its JSON body is sent as raw data, also on GET and DELETE.
- funds: GET `funds`
- holdings: GET `dematholdings` (then one GET `portfolioholdings` per held stock, for its average price)
- orders: GET `order` (asked once for NSE and once for BSE, for today's India date)
- place: POST `order`
- cancel: DELETE `order` (the exchange is taken from the order list; an order not listed today sends nothing)
- Order shape sent: product cash, order type limit, validity day, price to two decimals, buy or sell, NSE or BSE, `user_remark` set.
- Status mapping: 11 mapped strings (5 open, executed, 4 cancelled, rejected); any other status raises. Filled quantity is the order quantity minus the broker's pending and cancelled quantities (a missing one raises); an executed order whose filled quantity differs from the order quantity raises.
- Client order id: used as the remark when it is 1 to 40 letters and digits, else "A" plus 19 hex characters of its SHA-256.
- Skips (before reading status or price): orders that are not product cash or not order type limit; a row with no product or order type raises instead.
- Time zone: `order_datetime` carries no zone and is assumed to be India time (+05:30).
- Caches under `.athena/broker/` (names only): `icici-security-master.json` (symbol to stock code table, kept for 7 days) and the write-ahead ledger `icici-orders.json`.
- Login and expiry: the session token is a setting obtained by the daily browser login and `exchange_api_session`; HTTP 401 or 403 is reported with a message that names the daily step.

### Checked against the published documentation

_Not yet filled._

### Could not be checked

_Not yet filled._

### Offline tests

_Not yet filled._

### The paper path

_Not yet filled._

### Needs a real account

_Not yet filled._

### Defects found and fixed

- Finding 2 (open, fixed in a later step): a short credential echoed in a broker's error body is not removed from the error text. Test: `test_no_credential_appears_in_any_error_text`.

## Upstox (key `upstox`)

### Implements

- Class: `UpstoxBroker` in module `athena.brokers.live.upstox`.
- Settings names: `UPSTOX_ACCESS_TOKEN`; optional `UPSTOX_API_KEY`, `UPSTOX_API_SECRET`, `UPSTOX_REDIRECT_URI` (the daily login step only).
- Hosts: `https://api.upstox.com` for reads, `https://api-hft.upstox.com` for place and cancel.
- funds: GET `/v2/user/get-funds-and-margin`
- holdings: GET `/v2/portfolio/long-term-holdings`
- orders: GET `/v2/order/retrieve-all`
- place: POST `/v3/order/place`
- cancel: DELETE `/v3/order/cancel` (order id as a query parameter)
- Order shape sent: product D (delivery), order type LIMIT, validity DAY, BUY or SELL, not an after-market order, not sliced, `tag` set, instrument key looked up in the instrument file.
- Status mapping: 17 mapped strings (13 open, complete, 2 cancelled, rejected); any other status raises. A complete order whose filled quantity differs from the order quantity, or has no average price, raises.
- Client order id: used as the tag when 1 to 40 letters, digits, hyphen or underscore, else the first 40 hex characters of its SHA-256.
- Skips (before reading status or price): orders that are not product D, not LIMIT, or not on NSE or BSE.
- Time zone: times without a zone are read as India time (+05:30).
- Caches under `.athena/broker/` (names only): `upstox-instruments-NSE.json` and `upstox-instruments-BSE.json` (refreshed once per India-time day) and the write-ahead ledger `upstox-orders.json`.
- Login and expiry: the access token is a setting made by the daily login (`authorize_url`, `exchange_auth_code`); the adapter has no expiry check of its own and raises what the broker answers.

### Checked against the published documentation

_Not yet filled._

### Could not be checked

_Not yet filled._

### Offline tests

_Not yet filled._

### The paper path

_Not yet filled._

### Needs a real account

_Not yet filled._

### Defects found and fixed

- Finding 1 (open, fixed in a later step): an HTTP 401 is raised without naming the daily login step. Test: `test_an_expired_token_or_session_says_so_and_names_the_daily_step`.
- Finding 2 (open, fixed in a later step): a short credential echoed in a broker's error body is not removed from the error text. Test: `test_no_credential_appears_in_any_error_text`.

## The agent guard

_Not yet filled._

## What nobody has done

_Not yet filled._

## The owner's checklist

_Not yet filled._
