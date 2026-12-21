from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from athena.backtest.engine import WARMUP_BARS
from athena.contracts import Bar
from athena.trading_calendar import ist_date

DEFAULT_YEARS = 8  # the fetch a request with no dates makes, as it always has
MIN_WINDOW_BARS = 20  # a window shorter than this says nothing: fewer than a month of trading days

# How far before a requested start the bars must be fetched so that WARMUP_BARS trading days exist before it.
# 330 trading days are 330 weekdays less the weekdays the exchange is shut. The exchange has never shut on more than about
# twenty weekdays in a year (the 2020s calendars run 14 to 16, with a day or two added at short notice), and the stretch is a
# year and a half at most, so forty weekday holidays are allowed for: (330 + 40) weekdays are 74 weeks, 518 calendar days. Two
# weeks of slack cover a range that begins or ends mid-week. A fetch that reaches back further than needed costs only a longer
# download; one that stops short silently moves the user's start date, so the margin is on the generous side.
HOLIDAY_WEEKDAYS_ALLOWED = 40
WARMUP_CALENDAR_DAYS = math.ceil((WARMUP_BARS + HOLIDAY_WEEKDAYS_ALLOWED) * 7 / 5) + 14


def fetch_since(start: date | None, end: date | None, today: date, years: int = DEFAULT_YEARS) -> date:
    """The first calendar day to fetch bars from. With no start it is today's rule, `years` of 365 days back from the end
    (or from today when there is no end), the warm-up inside; with a start, the warm-up comes from before it."""
    if start is None:
        return (end or today) - timedelta(days=365 * years)
    return start - timedelta(days=WARMUP_CALENDAR_DAYS)


@dataclass(frozen=True)
class Window:
    requested_start: date | None
    requested_end: date | None
    start: date  # the first day of the evaluation window: the day of bar `start_index`
    end: date  # the last bar's day
    start_index: int  # into `bars`: the bars before it only warm the indicators
    bars: tuple[Bar, ...]  # every bar up to `end`, none after it
    moved: str | None  # a sentence, when the start had to move later
    clipped: str | None  # a sentence, when the end was after the last bar there is


def plan_window(bars: Sequence[Bar], start: date | None, end: date | None, warmup_bars: int = WARMUP_BARS) -> Window:
    """Where a run on `bars` starts and ends. Bars after `end` are dropped here, before any signal is built, so that nothing after
    it can reach a decision. Bars before `start` stay: they are the warm-up. A start with fewer than `warmup_bars` bars before it
    moves to the first bar that has them (and says so); a start on a day with no bar goes to the next bar, with no note, as a
    holiday or a weekend is not a surprise. Raises ValueError, in words and numbers, when no sensible window exists."""
    if start is not None and end is not None and start > end:
        raise ValueError(f"the start {start} is after the end {end}")
    ordered = sorted(bars, key=lambda bar: bar.timestamp)
    days = [ist_date(bar.timestamp) for bar in ordered]
    fetched_until = days[-1] if days else None  # before anything is cut: whether `end` lies beyond the data there is
    if end is not None:
        cut = bisect_left(days, end + timedelta(days=1))  # the first bar after `end`
        ordered, days = ordered[:cut], days[:cut]
    if not ordered:
        raise ValueError("there are no price bars" + (f" up to {end}" if end is not None else ""))
    last = days[-1]
    clipped = None
    if end is not None and fetched_until is not None and end > fetched_until:
        clipped = f"The end {end} is after the last price bar, {fetched_until}; the window ends on {last}."
    if start is None:
        index = warmup_bars
        moved = None
    else:
        if start > last:
            raise ValueError(f"the start {start} is after the last price bar, {last}")
        index = bisect_left(days, start)  # the first bar on or after the start
        moved = None
        if index < warmup_bars:
            if warmup_bars >= len(ordered):
                raise ValueError(
                    f"only {len(ordered)} price bars up to {last}; a start needs {warmup_bars} bars of history before it "
                    f"and {MIN_WINDOW_BARS} bars after"
                )
            index = warmup_bars
            moved = (
                f"The start {start} was moved to {days[index]}: only {bisect_left(days, start)} trading days of history exist "
                f"before {start}, and the strategies need {warmup_bars}, so the first possible start is {days[index]}."
            )
    length = len(ordered) - index
    if index >= len(ordered) or length < MIN_WINDOW_BARS:
        have = max(length, 0)
        needed = f"{warmup_bars} bars of history and {MIN_WINDOW_BARS} to trade in" if start is None else f"{MIN_WINDOW_BARS} to trade in"
        raise ValueError(
            f"the window has {have} trading days "
            + (f"from {days[index]} to {last}" if index < len(ordered) else f"after the {warmup_bars} bars of history")
            + f"; at least {MIN_WINDOW_BARS} are needed ({len(ordered)} bars in all, {needed})"
        )
    return Window(start, end, days[index], last, index, tuple(ordered), moved, clipped)
