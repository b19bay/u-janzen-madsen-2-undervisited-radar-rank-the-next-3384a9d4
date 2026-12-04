#!/usr/bin/env python3
"""Undervisited Radar: rank the next Roblox breakout.

Reads one snapshot of game records from the input directory and writes a
ranked shortlist (at most 10 game ids) to the output directory. The entry
reads /input/<id>.in and writes /output/<id>.out; the two directories may
be overridden with MAKEFUN_INPUT_DIR / MAKEFUN_OUTPUT_DIR for local runs.

Method (fitted on the 12 public practice snapshots, validated walk-forward
by week kind; see README for the numbers):

  * A game's recent level is the winsorised mean of its last 3 daily
    counts, after flattening one-day spikes: a day that jumps more than
    4x over the previous day is replaced by that day's value, because
    spikes fade within days while real growth persists.
  * Growth is the log-linear slope of the daily counts. The 30-day
    projection is level * 30 * exp(slope) ** 10, i.e. recent level held
    with growth compounding for about ten days and then flattening.
  * Staying power multiplies the projection: the favorites rate is the
    stronger signal (a 5x breakout-rate spread among fast growers),
    session length the weaker one. Both are capped so outliers cannot
    dominate.
  * Brand-new launches (four or fewer days of history) are scored on
    their launch level instead of a slope fit over two or three points,
    and a launch whose first days already exceed 1,500 visits/day is
    penalised: very hot launches in the practice set never broke out.
  * The week kind is read off the established games (25,000+ visits):
    their median recent/early daily ratio separates viral weeks (1.19+)
    from normal (about 1.00), quiet (0.92-0.97) and no-breakout weeks
    (0.84-0.86). The list length adapts to the kind -- viral weeks want
    a full 10, quiet weeks only the surest 3 -- and a no-breakout week
    answers with an empty list, which is worth a full point there.

Only the standard library is used. The program is deterministic: equal
scores break ties by game id, and no randomness or wall-clock reading
happens anywhere.
"""

import json
import math
import os
import sys

INPUT_DIR = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
OUTPUT_DIR = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")

ELIGIBLE_VISITS = 25000
BREAKOUT_VISITS = 100000
MAX_PICKS = 10

# Week-kind cuts on the established games' median recent/early ratio.
NONE_CUT = 0.90      # below this: nothing breaks out, answer []
QUIET_CUT = 0.98     # below this: quiet week, 2-4 breakouts
NORMAL_CUT = 1.08    # below this: normal week, 4-8 breakouts; else viral
PICKS_BY_KIND = {"quiet": 3, "normal": 6, "viral": 10}

SCORE_FLOOR = -1.2   # a pick must clear this projected log-ratio
GROWTH_POWER = 10.0  # exp(slope) compounding horizon, in days
FAV_WEIGHT = 1.0     # favorites rate is the strong quality signal
SESS_WEIGHT = 0.5    # session length is the weaker quality signal
SPIKE_JUMP = 4.0     # a day jumping more than this over its predecessor
LAUNCH_DAYS = 4      # at most this many days of history: a new launch
LAUNCH_HOT = 1500.0  # a launch hotter than this/day is penalised


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    if n % 2:
        return float(ordered[n // 2])
    return (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0


def _log_slope(days):
    """Log-linear slope per day over the nonzero daily counts."""
    xs, ys = [], []
    for i, v in enumerate(days):
        if v > 0:
            xs.append(i)
            ys.append(math.log(v))
    if len(xs) < 3:
        return 0.0
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom


def _flatten_spikes(days):
    """Replace one-day spikes with the previous day's level.

    A spike is a day more than SPIKE_JUMP times its predecessor. Real
    growth climbs day by day; a spike jumps and then fades, so the
    flattened series is what the game is actually sustaining.
    """
    out = list(days)
    prev = None
    for i, v in enumerate(days):
        if v > 0 and prev is not None and prev > 0 and v > SPIKE_JUMP * prev:
            out[i] = prev
        if v > 0:
            prev = v
    return out


def _recent_level(days):
    """Winsorised mean of the last three days (spikes capped)."""
    nonzero = sorted(v for v in days if v > 0)
    if not nonzero:
        return 0.0
    med = nonzero[len(nonzero) // 2]
    cap = max(3.0 * med, 50.0)
    last3 = days[-3:]
    return sum(min(v, cap) for v in last3) / 3.0


def _quality(game):
    """Staying-power multiplier from favorites rate and session length."""
    visits = max(game.get("visits", 0), 1)
    fav_rate = game.get("favorites", 0) / visits
    fav = min(max(fav_rate / 0.05, 0.4), 2.5)
    sess = min(max(game.get("avg_session_min", 0) / 13.0, 0.5), 1.6)
    return (fav ** FAV_WEIGHT) * (sess ** SESS_WEIGHT)


def _projected_total(game):
    """Projected visits after 30 days, as a log-ratio to the breakout bar."""
    days = game.get("daily_visits") or []
    nonzero = [v for v in days if v > 0]
    visits = game.get("visits", 0)
    # The most recent day with any visits at all: a launch whose last
    # calendar day is a zero still launched on this value.
    last_real = nonzero[-1] if nonzero else 0
    if len(nonzero) <= 2:
        # A launch with one or two days of history: level is the last
        # day itself; there is no slope worth fitting.
        level = float(last_real)
        trend = 0.0
    else:
        level = _recent_level(_flatten_spikes(days))
        trend = min(max(_log_slope(days), -0.05), 0.25)
    projection = level * 30.0 * (math.exp(trend) ** GROWTH_POWER)
    total = visits + projection * _quality(game)
    score = math.log(max(total, 1.0) / BREAKOUT_VISITS)
    if len(nonzero) <= LAUNCH_DAYS and last_real > LAUNCH_HOT:
        # Very hot launches fade: in the practice set no launch above
        # 2,000/day broke out, so discount the excess level.
        score -= math.log(last_real / LAUNCH_HOT)
    return score


def _platform_growth(games):
    """Median recent/early daily ratio over the established games.

    Established games (25,000+ visits) carry the week's drift: viral
    weeks lift the whole platform, quiet weeks drag it down. Returns
    1.0 when there are no established games to read.
    """
    ratios = []
    for game in games:
        if game.get("visits", 0) < ELIGIBLE_VISITS:
            continue
        days = game.get("daily_visits") or []
        if len(days) < 7:
            continue
        early = sum(days[:7]) / 7.0
        recent = sum(days[-7:]) / 7.0
        if early > 0:
            ratios.append(recent / early)
    return _median(ratios) if ratios else 1.0


def rank_snapshot(snapshot):
    """Return the ranked list of game ids for one snapshot."""
    games = snapshot.get("games") or []
    growth = _platform_growth(games)
    if growth < NONE_CUT:
        return []
    kind = "quiet" if growth < QUIET_CUT else "normal" if growth < NORMAL_CUT else "viral"
    limit = PICKS_BY_KIND[kind]
    scored = []
    for game in games:
        if game.get("visits", 0) >= ELIGIBLE_VISITS:
            continue
        gid = game.get("id")
        if not isinstance(gid, str) or not gid:
            continue
        scored.append((_projected_total(game), gid))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [gid for score, gid in scored[:limit] if score > SCORE_FLOOR]


def _case_ids(input_dir):
    try:
        names = os.listdir(input_dir)
    except OSError:
        return []
    return sorted(n[:-3] for n in names if n.endswith(".in"))


def main():
    for case_id in _case_ids(INPUT_DIR):
        in_path = os.path.join(INPUT_DIR, case_id + ".in")
        try:
            with open(in_path, "r", encoding="utf-8") as handle:
                snapshot = json.load(handle)
        except (OSError, ValueError):
            snapshot = {"games": []}
        ranked = rank_snapshot(snapshot if isinstance(snapshot, dict) else {"games": []})
        out_path = os.path.join(OUTPUT_DIR, case_id + ".out")
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump({"ranked": ranked}, handle)
            handle.write("\n")
        os.chmod(out_path, 0o644)
    return 0


if __name__ == "__main__":
    sys.exit(main())
