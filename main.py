#!/usr/bin/env python3
"""Undervisited Radar: rank the small Roblox games most likely to pass 100,000 visits.

Method in one paragraph: every eligible game (under 25,000 visits) gets a
30-day visit projection built from its own 14-day trajectory -- its current
daily level, a daily growth rate blended from the whole history and from the
last few days (so a spike that is already fading cannot hide behind an old
average), and a fade factor that discounts games whose recent level has
fallen far below their recent peak -- scaled by quality multipliers
(favorites share, session length) and cut down when the recent level rides on
a single spike day. New launches get a launch-phase boost because their
growth phase is still ahead of them, but their measured growth rate is capped:
a two-day launch ramp is not a sustainable rate. Games are ranked by the
projected visits divided by the visits they still need to reach 100,000.
Separately, the platform's established games (25,000+ visits) are read as a
whole: their median trend and last-3-day trend say which kind of week this is,
and the week kind decides how many games may be listed at all -- a full ten
in a viral week, a handful in a normal or quiet week, and an empty list when
the platform reads as a no-breakout week.

Standard library only. Deterministic: no randomness, ties broken by game id.
Reads every ``*.in`` file in MAKEFUN_INPUT_DIR (default ``/input``) and writes
the matching ``*.out`` file in MAKEFUN_OUTPUT_DIR (default ``/output``).
It never creates either directory and never crashes a run: a missing or
malformed input yields an empty ranked list for that case.
"""

import json
import math
import os

# --- task constants -------------------------------------------------------
ELIGIBLE_CAP = 25_000
BREAKOUT_TARGET = 100_000
HORIZON_DAYS = 30

# --- projection tuning ----------------------------------------------------
DENOM_FLOOR = 120.0      # floor under the early level so new launches do not
                         # explode the growth ratio through a near-zero base
GROWTH_CAP = 4.0         # cap on late/early level ratio
RATE_LO = -0.05          # slowest daily growth rate admitted (per day)
RATE_HI = 0.22           # fastest daily growth rate admitted (per day)
PERSISTENCE = 0.55       # share of the measured daily rate assumed to persist
YOUNG_RATE_CAP = 0.15    # fastest rate credited to a game with < 7 active days:
                         # a multi-day launch ramp is real signal (a game that
                         # ramps 316 -> 702 over four days is likelier to keep
                         # growing than one with two flat days), but the rate
                         # is capped well below the measured ramp so a launch
                         # spike cannot masquerade as a sustainable rate; a
                         # measured decline is still believed (the cap only
                         # bites upwards)
YOUNG_LEVEL_CAP = 1200.0  # level credited to a game aged <= 6 days: young
                         # breakouts cluster at 500-900 visits/day, while
                         # young non-breakouts often show 1,000-2,500/day --
                         # a very high level in the first days is more often
                         # a launch spike that fades than a sustainable level
LEVEL_MULT_LO = 0.96     # daily multiplier floor in the 30-day sum
LEVEL_MULT_HI = 1.14     # daily multiplier ceiling in the 30-day sum
FAV_REF = 0.05           # favorites-share anchor for the quality multiplier
SESS_REF = 13.0          # session-length anchor (minutes) for the quality mult
FAV_EXP = 0.35
SESS_EXP = 0.35
FAV_MULT_LO, FAV_MULT_HI = 0.70, 1.25
SESS_MULT_LO, SESS_MULT_HI = 0.75, 1.20
FADE_EXP = 1.5           # exponent on the fade factor: the median of the last
                         # three active days over the max of the four days
                         # before them. A game whose recent level has fallen
                         # far below its level a week ago is fading; a steady
                         # or rising game scores 1. Only defined with at
                         # least one earlier day to compare against.
SPIKE_SHARE = 0.35       # max-day share of the last 7 days above which a game
                         # is treated as spike-carried
SPIKE_EXP = 2.0
SPIKE_FLOOR = 0.20

# Launch-phase boost by days since release, calibrated on the practice
# snapshots' empirical breakout rate by age (12 files, eligible games only):
# age 1 breaks out 11.5% of the time (6/52), age 4 6.8% (5/74), ages 2-3
# 3.3-3.8% (3/79, 3/91), ages 5-6 1.4% (1/70). A game only a few days old
# has not shown its growth phase yet, so its flat projection is scaled up;
# age 1 gets the biggest boost, ages 2-4 share one, ages 5-6 get little.
LAUNCH_BOOST = ((1, 3.0), (2, 2.4), (3, 2.4), (4, 2.4), (5, 1.5), (6, 1.2))

# --- week-kind thresholds (from the established games' aggregates) --------
NONE_PLAT = 0.91         # platform score below this -> no-breakout week
VIRAL_FRAC_UP = 0.75     # share of established games rising -> viral week
VIRAL_MED_TREND = 1.15   # median established trend -> viral week
NORMAL_ELIG_TREND = 1.9  # eligible aggregate trend -> normal week
NORMAL_MED_TREND = 0.99  # median established trend -> normal week

# List caps and inclusion bars per week kind.
# Quiet weeks hold 2-4 breakouts, so the list is short: every pick past the
# breakout count dilutes the score, and a 3-pick list with its best pick
# correct already clears the bar. One slot is reserved for a young ticket.
LIST_CAP = {"viral": 10, "normal": 8, "quiet": 3, "none": 0}
RANK_BAR = {"viral": 0.30, "normal": 0.40, "quiet": 0.50}
FILL_BAR = {"viral": 0.20, "normal": 0.30, "quiet": 0.35}
# Young-launch slots RESERVED inside each list: young games are lottery
# tickets (their ratio embeds a speculative launch boost, so it is not
# comparable with an established game's ratio), so they never displace an
# established grower -- they fill their own reserved slots, ranked among
# themselves. Quiet weeks carry about one young breakout each, normal weeks
# up to three, viral weeks up to five; the reserve covers the typical case.
YOUNG_RESERVE = {"viral": 4, "normal": 2, "quiet": 1}
YOUNG_BAR = 0.35         # inclusion bar for a young ticket's own slot
YOUNG_AGE = 6            # a game this age or younger counts as a young launch
FALLBACK_BAR = 0.30      # last resort: list the single best game above this


# --- small helpers --------------------------------------------------------
def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if n == 0:
        return 0.0
    mid = n // 2
    return xs[mid] if n % 2 else (xs[mid - 1] + xs[mid]) / 2.0


# --- per-game projection --------------------------------------------------
def project_game(game):
    """Return the projected-30-day-visits / visits-still-needed ratio.

    Zero means the game cannot plausibly break out. Higher is likelier.
    """
    visits = game.get("visits") or 0
    if visits >= ELIGIBLE_CAP:
        return 0.0
    daily = game.get("daily_visits") or []
    if not daily:
        return 0.0

    active = [d for d in daily if d > 0]
    if not active:
        return 0.0

    n = len(active)
    # Current level: the MEDIAN of the last up-to-7 active days. A median
    # level is spike-proof: one huge day (or its echo) cannot drag the level
    # estimate up the way a mean does, which is what lets spike games look
    # like rockets. A steadily growing game pays a small lag for this (its
    # median sits a couple of days behind its current level); the short
    # growth window below recovers the momentum.
    tail = active[-7:]
    level = _median(tail)

    # A very high level in a game's first days is more often a launch spike
    # that fades than a sustainable level (young breakouts cluster at
    # 500-900/day; young non-breakouts often show 1,000-2,500/day), so cap
    # the credited level for young launches.
    age = game.get("days_since_release") or n
    if age <= YOUNG_AGE:
        level = min(level, YOUNG_LEVEL_CAP)

    # Daily growth rate, blended from two windows so that a spike which is
    # already fading cannot hide behind an old average:
    #   long  -- second half of the history against the first half;
    #   short -- the last three active days against the four before them.
    # Both windows compare medians, so a spike day cannot inflate either
    # side. Each window's rate is clipped first; the blend is clipped again.
    def _rate(first, second, span):
        if not first or not second or span <= 0:
            return 0.0
        early = _median(first)
        late = _median(second)
        growth = _clamp(late / max(early, DENOM_FLOOR), 0.3, GROWTH_CAP)
        return _clamp(growth ** (1.0 / span) - 1.0, RATE_LO, RATE_HI)

    if n >= 7:
        half = n // 2
        long_rate = _rate(active[:half], active[half:], max(1, half))
        short_rate = _rate(active[-7:-3], active[-3:], 3.5)
        rate = _clamp(0.5 * long_rate + 0.5 * short_rate, RATE_LO, RATE_HI)
    elif n >= 4:
        half = n // 2
        rate = _rate(active[:half], active[half:], max(1, half))
        rate = min(rate, YOUNG_RATE_CAP)
    else:
        rate = 0.0
    mult = _clamp(1.0 + rate * PERSISTENCE, LEVEL_MULT_LO, LEVEL_MULT_HI)

    # 30-day geometric sum of the daily level under the damped multiplier.
    if abs(mult - 1.0) < 1e-9:
        span_sum = float(HORIZON_DAYS)
    else:
        span_sum = mult * (mult ** HORIZON_DAYS - 1.0) / (mult - 1.0)

    # Fade factor: the median of the last three active days against the max
    # of the four days before them. A game whose recent level has fallen far
    # below its level a week ago (a spike decaying, a launch fading) is
    # discounted steeply; a steady or rising game scores 1. Using the median
    # of the last three days (not their mean) means one noisy dip day cannot
    # fake a fade, and comparing against the earlier window's max (not the
    # recent max) means a spike inside the last three days cannot fake
    # health. Needs at least one earlier day; a game with three or fewer
    # active days has no earlier window and is not faded.
    fade = 1.0
    earlier = active[-7:-3] if n >= 4 else []
    if earlier:
        recent_med = _median(active[-3:])
        prior_peak = max(earlier)
        if prior_peak > 0:
            fade = _clamp(recent_med / prior_peak, 0.05, 1.0) ** FADE_EXP

    # Quality multipliers: staying power shows, noisily, in favorites share
    # and session length. They scale the projection, never drive it alone.
    fav_rate = (game.get("favorites") or 0) / visits if visits > 0 else 0.0
    fav_mult = _clamp((fav_rate / FAV_REF) ** FAV_EXP, FAV_MULT_LO, FAV_MULT_HI)
    sess = game.get("avg_session_min") or 0.0
    sess_mult = _clamp((sess / SESS_REF) ** SESS_EXP, SESS_MULT_LO, SESS_MULT_HI)

    # Anti-spike: when the recent level rides on a single calendar day,
    # discount the projection. Only meaningful with a full week of history.
    spike_mult = 1.0
    if n >= 7:
        last7 = daily[-7:]
        total7 = sum(last7)
        if total7 > 0:
            share = max(last7) / total7
            if share > SPIKE_SHARE:
                spike_mult = max((SPIKE_SHARE / share) ** SPIKE_EXP, SPIKE_FLOOR)

    # Launch-phase boost for games only a few days old (age already read
    # above for the young level cap).
    launch = 1.0
    for max_age, boost in LAUNCH_BOOST:
        if age <= max_age:
            launch = boost
            break

    projected = (level * span_sum * fade * fav_mult * sess_mult
                 * spike_mult * launch)
    need = BREAKOUT_TARGET - visits
    if need <= 0:
        return 0.0
    return projected / need


# --- week-kind reading ----------------------------------------------------
def read_week_kind(games):
    """Classify the week from the platform aggregates.

    Returns (kind, platform_score). Established games (25,000+ visits) carry
    the signal: in a no-breakout week their median trend and last-3-day
    trend both sit well below every breakout week; in a viral week most of
    them rise at once.
    """
    established = [g for g in games if (g.get("visits") or 0) >= ELIGIBLE_CAP]
    eligible = [g for g in games if (g.get("visits") or 0) < ELIGIBLE_CAP]

    def agg_trend(pool, days):
        first = sum(sum((g.get("daily_visits") or [])[:days]) for g in pool)
        last = sum(sum((g.get("daily_visits") or [])[-days:]) for g in pool)
        return last / first if first > 0 else 1.0

    def median_trend(pool):
        ratios = []
        for g in pool:
            d = g.get("daily_visits") or []
            first = sum(d[:7])
            last = sum(d[-7:])
            if first > 0:
                ratios.append(last / first)
        return _median(ratios) if ratios else 1.0

    est_med = median_trend(established) if established else 1.0
    est_last3 = agg_trend(established, 3) if established else 1.0
    elig_trend = agg_trend(eligible, 7) if eligible else 1.0
    if established:
        up = sum(
            1 for g in established
            if sum((g.get("daily_visits") or [])[-7:])
            > sum((g.get("daily_visits") or [])[:7])
        )
        frac_up = up / len(established)
    else:
        frac_up = 0.0

    platform = (est_med + est_last3) / 2.0
    if platform < NONE_PLAT:
        return "none", platform
    if frac_up >= VIRAL_FRAC_UP or est_med >= VIRAL_MED_TREND:
        return "viral", platform
    if elig_trend >= NORMAL_ELIG_TREND or est_med >= NORMAL_MED_TREND:
        return "normal", platform
    return "quiet", platform


# --- selection ------------------------------------------------------------
def select_picks(scored, kind):
    """Pick the ranked list from (ratio, age, id) triples sorted best-first.

    Established games and young launches are ranked in separate pools: a
    young game's ratio embeds a speculative launch boost, so it is not
    comparable with an established game's ratio, and a young ticket must
    never push an established grower down the list. Each week kind reserves
    slots for young tickets (quiet 2, normal 2, viral 4); established games
    fill the rest. Unfilled reserved slots fall back to the next established
    games above the fill bar, so a week with no good young ticket still lists
    its best established games. In a viral week the extra picks are free
    (11+ breakouts cap the divisor at 10), so any unfilled slot takes the
    next best game of either pool above the fill bar.
    """
    cap = LIST_CAP[kind]
    if cap == 0 or not scored:
        return []
    reserve = YOUNG_RESERVE[kind]
    bar = RANK_BAR[kind]
    fill = FILL_BAR[kind]

    old = [s for s in scored if s[1] > YOUNG_AGE]
    young = [s for s in scored if s[1] <= YOUNG_AGE]

    picks = []
    for ratio, _age, gid in old:
        if len(picks) >= cap - reserve:
            break
        if ratio < bar:
            break
        picks.append(gid)

    taken_young = 0
    for ratio, _age, gid in young:
        if taken_young >= reserve:
            break
        if ratio < YOUNG_BAR:
            break
        picks.append(gid)
        taken_young += 1

    for ratio, _age, gid in old:
        if len(picks) >= cap:
            break
        if gid in picks or ratio < fill:
            continue
        picks.append(gid)

    for ratio, _age, gid in young:
        if len(picks) >= cap:
            break
        if gid in picks or ratio < fill:
            continue
        picks.append(gid)

    if not picks and scored[0][0] >= FALLBACK_BAR:
        picks.append(scored[0][2])
    return picks


def _write_out(out_path, payload):
    """Write an answer file with mode 0644, whatever the umask is."""
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(payload)
    try:
        os.chmod(out_path, 0o644)
    except OSError:
        pass


# --- case driver ----------------------------------------------------------
def run_case(in_path, out_path):
    try:
        with open(in_path, "r", encoding="utf-8") as fh:
            snapshot = json.load(fh)
    except Exception:
        snapshot = None

    ranked = []
    if isinstance(snapshot, dict):
        games = snapshot.get("games") or []
        kind, _platform = read_week_kind(games)
        scored = []
        for game in games:
            if not isinstance(game, dict):
                continue
            if (game.get("visits") or 0) >= ELIGIBLE_CAP:
                continue
            gid = game.get("id")
            if not isinstance(gid, str) or not gid:
                continue
            ratio = project_game(game)
            if ratio > 0:
                # Same age rule as project_game: fall back to the number of
                # active days when days_since_release is missing, so the
                # young-launch cap sees the same age the boost used.
                age = game.get("days_since_release") or sum(
                    1 for d in (game.get("daily_visits") or []) if d > 0
                )
                scored.append((ratio, age, gid))
        # Best ratio first; game id breaks ties so the run is deterministic.
        scored.sort(key=lambda item: (-item[0], item[2]))
        ranked = select_picks(scored, kind)

    payload = json.dumps({"ranked": ranked}, separators=(",", ":"))
    _write_out(out_path, payload + "\n")


def main():
    in_dir = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    try:
        names = os.listdir(in_dir)
    except OSError:
        return
    for name in sorted(names):
        if not name.endswith(".in"):
            continue
        in_path = os.path.join(in_dir, name)
        out_path = os.path.join(out_dir, name[:-3] + ".out")
        try:
            run_case(in_path, out_path)
        except Exception:
            # A single bad case must never crash the run: answer empty.
            try:
                _write_out(out_path, '{"ranked":[]}\n')
            except OSError:
                pass


if __name__ == "__main__":
    main()
