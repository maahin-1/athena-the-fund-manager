# Connecting your broker

Athena places orders through one broker-neutral desk. You choose the broker; nothing else changes. Paper trading is the default and needs no account.

| Broker | Key | Guide | Status |
|---|---|---|---|
| Groww | `groww` | [groww.md](groww.md) | adapter written from the published API docs |
| Zerodha (Kite Connect) | `zerodha` | [zerodha.md](zerodha.md) | adapter written from the published API docs |
| Angel One (SmartAPI) | `angelone` | [angelone.md](angelone.md) | adapter written from the SDK source (its docs site cannot be read by a script) |
| ICICI Direct (Breeze) | `icici` | [icici.md](icici.md) | adapter written from the published API docs and SDK |
| Upstox | `upstox` | [upstox.md](upstox.md) | adapter written from the published API docs |
| All five | | [verification-2026-12.md](verification-2026-12.md) | dated report of December 2026: what each adapter does, what the documentation said, what the offline tests cover, what only a real account can show |

These are the five largest brokers by NSE active clients (September 2026). **None of them has been tried with a real account yet.** Each guide lists what was read in the documentation and what
could not be, and the dated report [verification-2026-12.md](verification-2026-12.md) sets out, for all five, what the adapter does, what the published documentation said on 2026-12-22, what the offline tests cover and what only a real account can show. Start with paper trading, then send the smallest real order you can through one broker and read the result before trusting it with more.

## Rules since 1 April 2026

From the SEBI circulars of 4 February 2025 and 30 September 2025 (which moved the start to 1 April 2026) and the brokers' own pages, read in public documents on 2026-12-22 (details and URLs in [verification-2026-12.md](verification-2026-12.md)):

- **Static IP.** API orders are accepted only from an IP address registered with the broker (Angel One, Zerodha, Upstox and ICICI Direct say so on their own pages; for Groww only a blog page says so). Up to two addresses (a primary and a secondary), changeable about once a week. Reads are not restricted at Zerodha and Upstox.
- **Order-rate threshold.** The pages give 10 orders per second (a broker page for Angel One and Upstox; ICICI Direct's shared order limit; Zerodha's figure is from a blog post). Above it an algorithm must be registered with the exchange and carry an algo or registration id.
- **Market and IOC orders.** Angel One says they are prohibited for algorithmic trading; Upstox blocks market orders for API users; the other pages read say nothing.
- **Your own account.** One address maps to one client (Angel One), and Zerodha's terms (clause 13) forbid a third party using the registered address. Use Athena for your own account only.
- **Zerodha's terms (clause 2e)** say the APIs are not meant for fully automated trades without manual intervention. Athena sends nothing without a person typing the order at a console; whether that satisfies the clause is for you to decide.

What Athena does about it: it sends delivery **limit** orders with validity DAY only, one at a time, each typed back by a person at a console, which keeps it far below any threshold, and it sends no algo id. What it does **not** do: it does not know which address you registered and does not check it. Angel One's adapter sends `ANGEL_PUBLIC_IP` when you set it and otherwise this machine's own local address as the public-IP header, and sends the order either way; an order from an unregistered address is for the broker to refuse (decision BR3, an order refusal in the adapter, was not built and is left to the owner).

## Turning on real orders

Real orders are off. All of the following must be true. A script or an assistant running a command through a pipe cannot do the steps that need a console; the end of this section says what that does not stop:

1. **Settings.** Put your broker's settings in the settings file (`.env`, see `.env.example`) and run `python -m athena.brokers check`: it logs in and reads your funds, and places nothing.
2. **Limits file.** Edit `.athena/broker.json` by hand:
   ```json
   { "mode": "live_delivery", "broker": "zerodha", "allowlist": ["SBIN", "TCS"],
     "max_order_value": 5000, "max_orders_per_day": 2, "max_deployed": 20000, "max_daily_loss": 500 }
   ```
   Only the shares on `allowlist` can be ordered. Defaults are small on purpose.

   Two more things a real order needs, because Athena cannot measure them for a real broker:
   - **Daily loss.** A real broker reports no realised loss per order, so `max_daily_loss` cannot be measured or enforced and is shown as UNAVAILABLE, never as passed. By default (`"daily_loss_enforcement": "enforced"`)
     that **refuses** real orders. Add `"daily_loss_enforcement": "advisory"` only if you accept watching your broker's own loss report yourself; the preview then lists the limit as UNAVAIL and not enforced.
   - **Exchange holidays.** Keep the exchange's trading holidays in `.athena/broker/holidays.json` as `{"dates": ["2026-10-02", "2026-11-10"]}` (the exchange publishes the list each year). Without that file
     a real order is refused (an open market cannot be confirmed); paper trading falls back to weekdays and says the holidays are not loaded.
3. **Pin the limits.** `python -m athena.brokers pin-limits` at a console. Any later change to the file, by anyone, stops real orders until you pin it again.
4. **Preview, then confirm at a console.** `preview` checks every rule and gives a one-time code. `confirm CODE` then asks you to type the order back (for example `BUY 5 SBIN 101.00`). A script, a
   scheduler or an assistant running a command through a pipe has no console, so that command cannot send the order.
5. **Audit log.** Every step is written to `.athena/broker/audit.jsonl`, each line chained to the one before and signed with a key kept outside the project (in your user folder).
   `python -m athena.brokers audit --verify` checks it.

The kill switch (`python -m athena.brokers kill`) refuses every order and cancels what is open. It is written first and at once, then it waits (up to 20 seconds) for an order already being sent, and tells
you what happened to it: cancelled, **filled** (a file cannot undo a fill: sell at your broker if you want out) or **unresolved** (its outcome is not known: look at your broker's own order list). An order
is reported as cancelled only when the broker's own order book says so: a cancel the broker merely accepted is looked for in the book for up to 10 seconds, and what is still open after that is reported as
**failed**, what cannot be found or read as **unresolved**, an order that filled while its cancel was in flight as **filled**, and a part-fill as **part-filled** (the filled part stays).

An agent's `trade_kill` tool does less. In live mode it writes the same switch and cancels nothing, so run the command above yourself to cancel what is open.

A send whose outcome is not known (a timeout or lost answer, a failure after the order may have been accepted, the program stopped mid-send, or an order placed whose audit line could not be written) is
kept on record, and so is anything in the broker adapter's own lost-answer ledger (`python -m athena.brokers unresolved`). While either exists, `resume` and every new order, whatever it is, are refused, and
a ledger that cannot be read counts as unknown. A person looks at the broker's order list and runs `python -m athena.brokers resolve-send --note "what you checked"`, at a console: it clears both together
and writes one line in the audit log. Nothing retries an unknown send by itself. The one failure that needs no such step is a refusal the broker answered with (an HTTP 4xx): nothing was placed.

What this does **not** protect against: a program running as you that reads your settings file and calls your broker directly. Keep the settings file private, and use the smallest limits that suit you.

The console check is not a barrier against a local program either. Where Athena asks for a person (`confirm`, `pin-limits`, `resolve`, `resolve-send`), `ask` in `src/athena/brokers/human.py` only asks whether input and output are a terminal, and a program running as the same user can satisfy that: it can open a terminal of its own and type the answer. `python -m athena.brokers cancel`, `kill` and `resume` ask for no console at all, so any program that can run a command as you can cancel your open orders or switch trading back on. Keep live mode off while coding agents run on the same account.

## Limits worth knowing

- Delivery (CNC) limit orders on NSE and BSE only (ICICI Direct: NSE only, because Breeze does not offer BSE), long only. No market orders, no intraday, no F&O.
- The daily-loss limit works from the realised profit and loss the desk records, so it is measured for paper trading only. Real brokers do not give it per order: for a real broker it is UNAVAILABLE (see
  above), and the limits that bite are order value, orders per day, money deployed and the allow-list. Check your broker's own report. Nothing here reconciles a real account's loss; that needs a separately
  authorised live programme and has not been done.
- Prices for the "is this limit price sane" check come from the terminal's live stream (Angel One's feed today), whichever broker you trade with. The terminal must be running.
- Tokens expire every day (Groww at 6 AM, Zerodha, Upstox, ICICI and Angel One each in their own way). An expired token is reported as such and nothing is sent.
- If the connection drops while an order is being sent, the order may or may not have reached the broker. The desk records this and refuses to send it again; look at your broker's order list.

## Adding another broker

Write one subclass of `athena.brokers.live.base.LiveBroker` (five methods that talk to the broker's API and map its answers to `Funds`, `Holding` and `Order`), add a line to `ADAPTERS` in
`athena/brokers/live/__init__.py` and a row in `athena/brokers/registry.py`. The desk, limits, audit log and confirmation step apply to it unchanged. Test it offline with a fake transport, as the
tests in `tests/test_broker_*.py` do. Take the existing adapters as the pattern, and say in the guide what you could not confirm.

Athena is a personal research tool, not investment advice, and the authors are not responsible for orders placed with it.
