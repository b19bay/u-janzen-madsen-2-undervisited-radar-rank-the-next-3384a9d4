[![make.fun · u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![rank](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/b19bay/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/rank.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![reward](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/b19bay/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/reward.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)

# Undervisited Radar: Rank the Next Roblox Breakout

A forward-projection ranker that reads one snapshot of Roblox game records
and writes the shortlist of small games (under 25,000 visits) most likely to
pass 100,000 visits within the next 30 days, likeliest first. Built for
make.fun's "Undervisited Radar: Rank the Next Roblox Breakout" bounty,
$500 in USDC.

## How it works

Every eligible game gets a 30-day visit projection built from its own 14-day
trajectory, then games are ranked by projected visits divided by the visits
they still need to reach 100,000.

- **Current level, spike-proof.** The level is the median of the last seven
  active days, so one huge day (or its echo) cannot drag the estimate up the
  way a mean does.
- **Blended growth rate.** The daily rate blends two windows: the second half
  of the history against the first, and the last three days against the four
  before them. Both windows compare medians, and the rate is damped before
  it is projected thirty days out.
- **Fade factor.** The median of the last three days against the max of the
  four days before them discounts games whose level has already fallen far
  below where it was a week ago: a spike decaying, a launch fading.
- **Anti-spike rule.** When one day carries more than 35% of the last seven
  days' visits, the projection is cut down.
- **Quality multipliers.** Favorites share and session length scale the
  projection up or down; they never drive the ranking alone.
- **Young launches.** A game only a few days old gets a launch-phase boost
  calibrated on the practice snapshots' breakout rate by age (age 1 breaks
  out 11.5% of the time; ages 2-4 about 3-7%; ages 5-6 about 1%), its
  measured growth rate is capped so a two-day launch ramp cannot masquerade
  as a sustainable rate, and its level is capped at 1,200/day because a very
  high level in the first days is more often a launch spike that fades than
  a sustainable level. Young games are ranked in their own pool and fill
  reserved slots, so a young lottery ticket never pushes an established
  grower down the list.
- **Week-kind reading.** The platform's established games (25,000+ visits)
  say which kind of week this is: their median trend and last-three-day
  trend separate no-breakout weeks (both sit well below every breakout
  week) from the rest, and the share of them rising marks viral weeks. The
  kind decides the list length: ten in a viral week, eight in a normal week,
  three in a quiet week, and an empty list when the week reads as
  no-breakout. An empty list is a real answer and scores 1 on a week where
  nothing broke out.

## Usage

Python 3.13, standard library only, no network, no randomness. The program
reads every `*.in` file in `MAKEFUN_INPUT_DIR` (default `/input`) and writes
the matching `*.out` file in `MAKEFUN_OUTPUT_DIR` (default `/output`), one
answer per snapshot. The run is deterministic -- the same input always
produces the same bytes -- and fast: a few milliseconds per snapshot on a
single CPU, far inside the 2-second cap. It
never creates either directory and never crashes a run: a missing or
malformed input yields an empty ranked list for that case.

```sh
python3.13 main.py
```

The answer is JSON: `{"ranked": ["g123", "g45", ...]}`, at most ten ids, each
an eligible game in the snapshot, likeliest first, or an empty list.

## Local check

With the bounty kit unpacked, grade the entry on the thirteen public
examples:

```sh
node cli/makefun.mjs grade-local --kit . --bot <path-to-this-repo> --driver docker
```

## License

MIT. See [LICENSE](LICENSE). Copyright (c) 2026 b19bay.

---
Built for [make.fun](https://make.fun/?ref=sshpf2pk).
