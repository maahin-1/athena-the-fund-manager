---
name: athena-backtest
description: Use when the user asks how a trading rule, a named strategy or "buy when ..., sell when ..." would have done on one or more NSE stocks or ETFs, over all the history or between two dates. Turns plain words into a strategy, runs the backtest and reads the comparison.
---

# Backtest a strategy in Athena

A backtest replays a rule day by day against buy and hold. It shows what a rule would have done, not what it will do, and it is not advice. Athena calls no model for this: it needs the network for prices and nothing else. Run every command from the repository root; `AGENTS.md` has the access policy.

## Run it

```
athena backtest SBIN TCS --from 2019-01-01 --to 2023-12-31 --preset golden_cross
```

- Symbols: one to ten, positional. Each is tested on its own against its own buy and hold; nothing is added together.
- `--from` and `--to` (written like 2024-01-31) are both optional. Leave both out for the long history (about eight years), exactly as before.
- Rules: `--rule trend|persona|both` (the built-in rules, the default when nothing else is chosen), `--preset NAME`, `--strategy FILE_OR_JSON`, `--saved NAME`. Add `--text` for a readable report. `--curves` adds the equity curves (large).
- The ready-made names are `breakout_52w`, `golden_cross`, `rsi_reversion` and `bollinger_rebound`. `athena strategies list` shows these and the saved ones, with whether each can run; do not guess a name.
- `python -m athena.backtest SBIN --preset golden_cross --from 2019-01-01` runs one symbol with the same engine. `--years` cannot be combined with `--from` or `--to`.

## Turn plain words into a strategy

The form is version 1: `name`, `entry` (when to buy), `exit` (when to sell) and optional risk options: `stop_atr`, `trailing_stop_atr` (up to 10), `take_profit_pct` (up to 1000), `max_hold_bars` (a whole number up to 1000), `position_pct` (up to 100). Long only. `src/athena/strategies/model.py` and `src/athena/strategies/parse.py` hold the exact rules; the parser names the part that is wrong.

- A condition is `{"op": OP, "left": EXPR, "right": EXPR}` with OP one of `gt`, `ge`, `lt`, `le`, `crosses_above`, `crosses_below`, or `{"all": [...]}`, `{"any": [...]}` (one to eight items) or `{"not": COND}`.
- An expression is `{"price": "close"}` (open, high, low, close, volume), `{"const": 30}`, an indicator `{"ind": "sma", "params": {"length": 50}}` (also `ema`, `wma`, `bbands`, `sar`, `channel`, `rsi`, `macd`, `stoch`, `adx`, `atr`, `obv`, `cci`, `mfi`, `willr`, `roc`; a `line` such as `"lower"` picks one of its lines), `{"rolling": "max", "of": EXPR, "window": 252}` (max, min or mean), or `{"arith": "div", "left": EXPR, "right": EXPR}` (add, sub, mul, div). Any of them takes `"shift": 1` to mean one bar earlier.

A golden cross, "buy when the 50-day average crosses above the 200-day, sell when it crosses back":

```json
{
  "version": 1,
  "name": "Golden cross by hand",
  "entry": {"op": "crosses_above", "left": {"ind": "sma", "params": {"length": 50}}, "right": {"ind": "sma", "params": {"length": 200}}},
  "exit": {"op": "crosses_below", "left": {"ind": "sma", "params": {"length": 50}}, "right": {"ind": "sma", "params": {"length": 200}}}
}
```

An RSI rule with a stop, "buy when RSI(14) is under 30, sell when it is over 55, and stop out 2 average true ranges below the entry":

```json
{
  "version": 1,
  "name": "RSI dip with a stop",
  "entry": {"op": "lt", "left": {"ind": "rsi", "params": {"length": 14}}, "right": {"const": 30}},
  "exit": {"op": "gt", "left": {"ind": "rsi", "params": {"length": 14}}, "right": {"const": 55}},
  "stop_atr": 2
}
```

Pass it as `--strategy` (a file path inside the Athena folder, or the JSON text). To keep it, `athena strategies save NAME STRATEGY` (add `--replace` to overwrite one of your own) takes a name and the same strategy; the dashboard's strategy builder then lists it, and `--saved NAME` runs it. A name uses letters, digits, spaces, `_` and `-`, up to 60 characters. Saving never replaces something typed in the dashboard.

## Read the answer

- Dates: bars before the start only warm the indicators. When too little history exists before the start, the start is moved to the first day that has enough, and the answer says so in the symbol's window note: tell the user the real window.
- Several symbols give a comparison table, one row per symbol and rule. A row marked as measured over other days or another number of bars is not like for like with the others.
- A symbol that failed is listed with its reason and the others still ran. Symbols the time limit came before are listed as not run: offer to run them again.
- The blinding check reruns each rule with the ticker hidden and the dates shifted. DIFFERENT trades mean the rule depends on the name or the price level: say so.
- Prices are adjusted with today's corporate actions, and symbols come from today's instrument list, so a basket of today's names flatters the past. The answer's limitations say this; repeat it.
- An answer carries a `disclaimer`: pass it on with any figure you repeat.
