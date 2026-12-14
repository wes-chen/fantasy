# API notes for the trade board engine

## Sleeper (public, no auth)

- League: `GET https://api.sleeper.app/v1/league/{league_id}`
  - `roster_positions`: slot list (`QB`, `RB`, `WR`, `TE`, `FLEX`, `SUPER_FLEX`, `BN`, `IR`…)
  - `scoring_settings.rec`: 1.0 full PPR, 0.5 half
- Rosters: `GET /v1/league/{id}/rosters` → `players[]` (Sleeper player IDs),
  `reserve[]` (IR), `settings.wins/losses`, `settings.waiver_position`,
  `owner_id`, `roster_id`
  - `settings.waiver_position` is LIVE post-spend order, not the weekly
    order: after a manager spends claims it drops to the back until the
    weekly reset (snapusa showed 14/14 on 2026-10-27 while reverse
    standings put Wesley 11th). Both leagues run `waiver_type=1`
    (reverse standings, reset weekly); `reset_waiver_priority()` derives
    the reset order (worst-first by wins, then points-for) and the board
    prints it in WAIVER PRIORITY COST whenever it differs from the live
    slot — Monday claims price off the reset order.
  - IR slots are NOT in `roster_positions` — they live in
    `settings.reserve_slots` (league-level count) + each roster's `reserve[]`
    (occupants). A player in `players[]` may already be in `reserve[]`
    (i.e. in the IR slot, not on the bench) — always check `reserve[]`
    before recommending any IR move. (Learned 2026-09-23: both of Wesley's
    leagues show no IR in roster_positions but have `reserve_slots: 1`.)
- Users: `GET /v1/league/{id}/users` → `user_id` → `display_name`
- Transactions: `GET /v1/league/{id}/transactions/{round}` (rounds 1–18).
  `type == "trade"` + `status == "complete"`. `adds`: player_id → receiving
  roster_id. `drops` mirrors it.
- Players DB: `GET https://api.sleeper.app/v1/players/nfl` (~15MB).
  Cache it (Sleeper asks you to); refresh weekly. Keys are Sleeper IDs.
- Trending: `GET /v1/players/nfl/trending/add?lookback_hours=24&limit=25`
  (Sleeper-WIDE add counts across all leagues, not league-specific —
  a proxy for waiver urgency, never presented as his league's adds).
  G3 velocity = this scan's 24h adds vs the 24h adds ending at the
  previous scan (both trailing-24h windows, so the ratio is clean;
  a baseline less than an hour old is too overlapping to use).
  Snapshots persisted at `hidden_files/trending_snapshots.json` (kept
  after every successful scan). No usable baseline, or player absent
  from it (or at zero there) → NEW (never faked). **Exactly one
  trending call per scan** (standing rule).

## nflverse (bulk CSVs, no auth — verified 2026-09-22)

Release-tagged flat files (nflverse/nflverse-data on GitHub). The engine
caches them 24h (`nflverse_paths()`); every consumer degrades to a
marked stub when the fetch fails.

- Player weekly stats: release `player_stats`, file
  `stats_player_week_2026.csv.gz` — `target_share`, `air_yards_share`,
  `receiving_air_yards`, `receiving_epa`, `targets`, fantasy points.
  Powers G1 (usage-gap radar) and G5 (defensive strength allowed by
  position).
- Snap counts: release `snap_counts`, file `snap_counts_2026.csv` —
  `offense_snaps`, `offense_pct`. G1 snap proxy + G6 INFERRED fallback.
- Depth charts: release `depth_charts`, file `depth_charts_2026.csv`
  (~52MB) — daily snapshots; dedupe by latest `dt` PER GSIS ID, not per
  name (names change between snapshots; name-keying leaves phantom
  duplicates). Powers G6 handcuff map.
- Schedules: release `schedules`, file `games.csv.gz` (NOT
  `sched_2026.csv` — that path 404s). Carries ESPN event IDs per game.
  Powers G5 (W15-17 opponents) and G10 (weekly event IDs).
  TWO GOTCHAS (both were real bugs): the regular-season column is
  `game_type`, not `season_type` (player_stats uses `season_type`);
  and the file spans 1999-present, so every reader filters
  `season == "2026"` — unfiltered reads blend 28 years of slates.
  Bye detection uses the fixed 32-team NFL set; a playoff week with no
  schedule rows is UNSUPPORTED (marked neutral), never 32 phantom byes.

HARD LIMIT: route participation is in NONE of the free sources
(nflverse, PFR, FTN). Never synthesize it — target share + air-yards
share + snap% are the route proxies and are labeled as such everywhere
they appear.

Join to Sleeper IDs on normalized (name, team, pos): ~95% of his
skill-position roster matched on 2026-09-22 (Sleeper's own GSIS
coverage is only ~31%, so name+team+pos is the working join).

## ESPN odds (core API — verified 2026-09-22, re-verified 2026-09-26)

- The public scoreboard endpoint
  (`site.api.espn.com/apis/site/v2/sports/nfl/scoreboard`) returns 403
  from this network despite a browser User-Agent. Do not use it.
- Working path:
  `https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/events/{eventId}/competitions/{eventId}/odds`
  (no `?limit` needed). Game IDs come from nflverse `games.csv.gz` (ESPN
  event IDs). Parse the DraftKings provider entry (`provider.name ==
  "DraftKings"`; the code matches `"draft"` case-insensitively and falls
  back to any item carrying a `spread`). Re-verified 2026-09-26 on NFL
  Week 3: 16/16 games priced, zero errors.
- GAME-LEVEL ONLY: spread, total, moneylines. No player props exist in
  free data. G10 turns these into start/sit script + shootout signals
  (line >= 7.0 → positive script for the favorite's pieces; total >=
  48.0 → shootout watch; total <= 41.5 → grind fade; underdog catching
  >= 7.0 → negative script; total moved >= 2.0 from open → market-moved
  note).
- Degraded path: keep the last good `hidden_files/game-odds.md`, exit
  nonzero, print "No pricing data available today".

Wesley: username `weslchen`, user_id `1264143735290081280`.

## FantasyCalc (public, no auth) — objective value baseline

`GET https://api.fantasycalc.com/values/current?isDynasty=false&numQbs={1|2}&numTeams={n}&ppr={0|0.5|1.0}`

Match to league settings: `numQbs=2` for Superflex (this is what prices
the QB premium), `numTeams` = league size, `ppr` from scoring settings.
Redraft: `isDynasty=false`.

Entry shape: `{"player": {"sleeperId", "name", "position", ...},
"value": <int>, "positionRank": <int>, "overallRank": <int>, "trend30Day": ...}`.
Note: `positionRank`/`overallRank` are top-level entry keys, NOT inside
`player`. Join to Sleeper data on `str(player.sleeperId)`.

Startable cutoffs used by the engine (positional rank that fills league
starting slots + flex depth): QB = teams×2.2 (SF) or ×1.3 (1QB),
RB = teams×2.6, WR = teams×3.0, TE = teams×1.5. Tune if they drift.

## RotoTrade / calculators

Wesley has used rototrade-style calculators. They underweight roster
context (the hole a trade creates) and league-specific markets — that is
exactly what the persona's judgment layers add on top.

## FantasyPros rest-of-season ECR + bye weeks (scraped, no auth)

`GET https://www.fantasypros.com/nfl/rankings/ros-ppr-overall.php`
(full-PPR leagues) or
`GET https://www.fantasypros.com/nfl/rankings/ros-half-point-ppr-overall.php`
(half-PPR). The page embeds
`var ecrData = {...}` JSON: `players[]` with `player_name`,
`player_bye_week`, `rank_ecr`, `pos_rank`, `tier`, `player_owned_avg`.

Notes (verified 2026-09-28):
- No API key needed, but the anonymous `partners.api.fantasypros.com`
  endpoint is unreachable from this network — page scrape is the working
  path. Send a browser User-Agent.
- Do NOT use the `{ppr|half}-ppr-cheatsheets.php` URLs (gh #24): they
  302 into the PRESEASON draft cheatsheet (`ranking_type_name: "draft"`,
  title "2026 Fantasy Football Draft Rankings") — comparing live
  FantasyCalc values to August draft ranks makes every buy-low/sell-high
  verdict stale by construction. The true ROS pages carry
  `ranking_type_name: "ros"` and `type` "ROS PPR"/"ROS Half PPR".
- `ecrData.week` is 0 on the ROS pages too (FantasyPros leaves it unset),
  so `week` is NOT a staleness signal — `last_updated` (e.g. "9/28") is.
  The engine rejects any non-`ros` page and degrades to "unavailable
  this run" rather than printing draft ranks as ROS ECR.
- Join to Sleeper IDs on normalized names (lowercase, strip periods /
  apostrophes / suffixes Jr/Sr/II/III/IV/V). On collisions prefer a
  player WITH an NFL team first, then `active`, then the lowest
  `search_rank` (2026-11-23: the old active-first key resolved "Josh
  Johnson" to a teamless legacy WR, search_rank 446, over the ARI QB,
  search_rank 544 — the real player's ECR/bye/tier silently attached to
  a player who never appears on any board surface; 9 collisions in the
  live DB resolved that way).
- Bye weeks power the engine's bye audit: clusters of 3+ on one bye are
  flagged, and swaps that stack onto a 2+ bye week get `[BYE-STACK]`.
- `rank_ecr` vs FantasyCalc `overallRank`: |diff| >= 12 spots is flagged
  as a buy-low/hold (ECR higher) or sell-high (calc higher) candidate.

### FantasyPros ROS ranks for K/DST (gh #20)

FantasyCalc publishes no K/DEF values, so the waiver engine prices K/DEF
by FantasyPros ROS rank instead of the value gate (verified the source
2026-10-04: `ros-k.php` 38 kickers, `ros-dst.php` 32 defenses, both
`ranking_type_name: "ros"`). `get_fp_kdef()` scrapes both pages (same
`var ecrData` embed, same browser UA, same ros-type guard as the overall
feed) and joins to Sleeper IDs on normalized names — DEFs via
`"first_name last_name"` since Sleeper stores them with `full_name=None`
(player_id is the team abbrev, e.g. `HOU`). Suggestion gates
(`KDEF_STREAM_TOP=12`, `KDEF_RANK_GAP=8`): only name a swap for a top-12
ROS unit at least 8 ranks better than his current one — the 1.4x churn
spirit, no rank-25-vs-rank-33 churn on the 14-team wire. A hurt current
unit is always a forced replacement (top healthy FA, any rank). Degrades
to forced-replacement-only when the FP fetch fails.

### K/DEF bye-week forced replacement (#30, 2026-10-25)

The same `ros-k.php`/`ros-dst.php` pages carry `player_bye_week` (a
string; a few kickers omit it — reads None, never a phantom week).
`get_fp_kdef()` now returns `{sid: (rank, bye_week)}`; the board derives
`kdef_byes` from it. Sleeper's players DB carries no bye_week for K/DEF
(verified 2026-10-25: 0/32 DEFs, 0/192 Ks), so FantasyPros is the only
bye source here. A rostered K/DEF whose bye is the current NFL week
scores zero but is neither hurt nor a decisive-upgrade case, so the old
code stayed silent (the Oct 23 JAX Week-7 bye was handled by hand):
now the roster line carries `[ON BYE W..]` and the waiver branch names a
forced replacement — the best-ranked healthy FA who is NOT on bye this
week, any rank (`kdef_bye_replacement()`). No fall-through to the
upgrade gate: a bye-week FA scores zero too. When every healthy FA is
also on bye, no swap is named — the tag still warns.

Cover suppresses the forced replacement (2026-12-09): both forced
branches (#20 hurt, #30 bye) priced only the keeper, so the Dec 8
weekend-warriors board read "ADD Ka'imi Fairbairn (K) / DROP Brandon
Aubrey (K) — your K is on bye W14 (scores zero)" while Tyler Bass
(FP-ROS #7, bye passed) was rostered precisely to cover Aubrey's bye.
The slot was never scoring zero, and the move would have dropped the
#3 ROS kicker (set-and-forget) for a one-week fill already owned —
`duplicate_kdef_drops()` already treated the duplicate as cover, the
suggestion branch did not. `kdef_cover()` returns the first other
unit that can start this week (not HURT, not on bye; Questionable is
playable); with cover present there is no forced move and no
fall-through to the upgrade gate (that gate drops the keeper too).
Same run, test-only: the teamless-waiver pin's name→team map let a
teamless namesake overwrite a teamed one (Antonio Williams WR WAS
13301 vs teamless RB 7203, DB order decided) and red-flagged a teamed
top-FA player; a teamed namesake now always wins the name, mirroring
`fp_collision_key`.

### Empty K/DEF slot forced add (2026-12-08)

The limiting case of #20/#30: NO unit rostered at all. Wesley dropped
Brandon McManus on Dec 7 to free a waiver slot and had no kicker; the
K/DEF waiver branch required a current unit to compare against
(`if mine and _hfa`), so the board printed `K: (none rostered)` in
YOUR ROSTER and then said nothing — a guaranteed zero reading as
silence. `kdef_empty_slot_pick()` reuses the bye-replacement pick
(best healthy FA not on bye this week, any rank) with one difference:
a claim-pending top pick falls through to the next FA, because the
slot scores zero while the claim pends (the bye branch instead skips
the position). Claim-pending FAs ranked ahead of the pick are counted
into the claim-pending skip note, mirroring `pick_waiver_candidate` —
the first suite run caught the fall-through silently eating that
note (the pending-claims fixture's suppression target became the
empty-slot kicker). The move line reads "ADD X
(K) / DROP Y — you have no K rostered (empty slot scores zero)"; the
DROP is the cheapest droppable bench player from the shared pool
(creates-gap and divergence tags apply) when the roster is FULL, no
drop when a bench slot is open, and an explicit "a drop is required
first" when FULL with no droppable bench. Forced moves (hurt / bye /
empty) now sort ahead of value-edge churn in the suggested moves:
they carry edge 0, so edge-desc alone could push a zero-scoring slot
off the printed top-5. Same run, test-only: the #19 fairness-gap pin
went deadline-aware — snapusa's Week 13 deadline has passed too, so
both boards print only the suppression note and the pin's
rows-or-no-fits-stub condition red on a correct board (the Nov 24
deadline pass missed it while snapusa still had live rows).

### Teamless players never surface on waiver lines (2026-11-11)

Sleeper keeps cut players `active: true` with `team: null` (verified
2026-11-11: Younghoe Koo, cut by the Jets 2026-06-03, still active and
teamless — and the Nov 10 board recommended him as a K add; he sat #2
on the top-FA K line as "(unpriced)" on Nov 11). The old FA-pool filter
checked `active` only, so teamless players flowed into the top-FA lines,
the K/DEF bye replacement, and the upgrade/suggestion gates. A player
with no NFL team cannot score fantasy points, so the pool build now
also requires a truthy `team` (DEFs carry their team abbrev, so the
filter does not touch them), and `ir_stash_candidates()` applies the
same guard — a teamless IR/Out player has no return to stash for. The
golden suite pins the invariant live (no teamless name on any top-FA
line or suggested ADD, either league) plus a unit check on the stash
filter. Note the trending-velocity line is a raw Sleeper-adds signal,
not a recommendation surface, and is not filtered.

### Top-FA CLAIM tag (2026-11-12)

The mirror case ADV-FF-18 left open: the suggested-move lines already
carried `[CLAIM — clears ..., burns #N]` for waiver-locked players, but
the top-FA lines — the first surface a reader scans — printed them as
plain free agents. Live case Nov 10: Eddy Pineiro, dropped Mon 23:34
PT and locked until Wed 11:34pm PT, sat on the top-FA K line with no
indication, and chat called him "still free league-wide" (the Sleeper
rosters API shows unrostered, not waiver status). The `_path` /
`_pathtag` helpers are now hoisted above the top-FA loop, and a single
`_claimtag()` helper renders the CLAIM text for both surfaces, so the
ETA can never drift between them; the top-FA formatter appends it
when `acquisition_path()` says claim, and FA NOW players stay untagged
(the default). Tag only, never a veto or a reselection. The tag reads
`[CLAIM — <eta>; burns #N]` — semicolon, not comma, before "burns":
the top-FA lines are comma-joined and the golden pins split segments
on ", ", so a comma inside the tag fragments the segment (the first
run broke the P-tag pin exactly this way). Live cases
2026-11-12: snapusa McGowan / Harrison Jr. / Worthy / Brian Thomas
Jr. / Smack, WW Jeanty / Likely. The golden suite pins the
biconditional live per league (tag iff the recent-drop recompute says
claim) plus a source-count pin on the shared helper. Note the
trending-velocity line stays untagged — same reasoning as the teamless
note above, it is a signal line, not a recommendation surface.

### Game lock on the waiver path (2026-11-19)

The drop clock was only half the model. `acquisition_path()` /
`claim_eta()` now apply TWO independent locks, and either one means
a claim: (1) the drop clock — dropped within `waiver_clear_days`
(2, read live from league settings); (2) the game lock — an unowned
player whose NFL team has kicked off stays locked until the next
weekly Tue run (snapusa 00:05 PT, WW 00:02 PT, `WAIVER_RUN_MINUTE`),
whatever the drop clock says. `claim_eta()` renders the LATER of the
two clears: a drop expiry past the run renders the drop-cooldown ETA,
a run past the drop expiry renders the weekly-run label.

Live case Nov 16: Monday evening's "FA NOW" adds — Hutchinson
(dropped Thu 11/12 9:29am PT), Perine (dropped Mon 11/2 11:11pm PT),
Meyers (dropped Sat 10/10 2:27pm PT), Fields (dropped Mon 11/9
4:53pm PT) — all went through as waiver claims (Sleeper type=waiver)
and burned snapusa priority #10 to #14, because their teams (HOU,
CIN, CIN, NYG) had all played Sunday/Thursday and the Tue run had
not happened. The old drop-only model called all four FA NOW. The
positive control is Jordan Addison: dropped Sun 11/15 9:53am PT,
MIN @ GB Sun 1:00pm ET, a free agent at the Tue 11/17 9:55am check —
both locks lifted (run 00:05 + drop expiry 09:53), so he was a true
FA add. The 48h drop clear itself is real (WW Ja'Marr Chase: dropped
Tue 10/13 12:59pm PT, cleared Thu ~12:02pm PT; snapusa Chase
McLaughlin: dropped Wed 10/21 10:19am PT, added as a free agent Fri
10/23 6:05pm PT) — the game lock is the missing second half, not a
replacement.

Mechanics: `fi.load_game_kickoffs()` reads {team: kickoff epoch ms}
for the current week from the cached nflverse `games.csv.gz`
(`gameday` + `gametime` parsed as America/New_York; a bye-week team
has no row and is never locked). `tb.game_clear_ms()` returns the
next Tue run after the kickoff, or None when no lock applies;
`tb.game_locked()` is the boolean over it, consulted by
`acquisition_path()`, and `claim_eta()` takes the max of the drop
expiry and the game clear. The board loads kickoffs once in the
waiver section and degrades to the drop clock alone if the schedule
file is unavailable — never a crash, never a faked schedule. The
golden suite pins the predicate, both helpers, the Nov 16 backtest
(real Week-10 kickoffs + real drop timestamps, all four claim;
Addison Tue 9:55am fa), and the live top-FA CLAIM biconditional
recompute now passes kickoffs too, so it cannot false-fail on a
Sun–Tue board. The trending-velocity line stays untagged — a signal
line, not a recommendation surface.

### Duplicate K/DEF is droppable (2026-11-15)

The drop pool is built from the QB/RB/WR/TE bench only, and the G8
clog audit never names an unpriced player as a drop — so a second
kicker (or defense) was unnameable in both surfaces even when it was
the cheapest, most droppable spot on the roster. Live case: snapusa
carries Eddy Pineiro (FP-ROS #7, starting) and Chase McLaughlin
(FP-ROS #9, bench, on bye W10); the Nov 14 ADD Daniels / DROP
McLaughlin call had to be hand-derived because the engine printed
"(no FA beats your droppable bench)" with no DROP CANDIDATES line at
all. `duplicate_kdef_drops()` (trade_board.py, next to the other K/DEF
helpers) picks the keeper by best FantasyPros ROS rank (None rank sorts
last, then list order — the same stable fallback the K/DEF branch uses)
and returns the other units, but only when the keeper is healthy and
not on bye this week — otherwise the duplicate is the cover, not dead
weight — and never a starter. The call site feeds the set into
`waiver_drop_pool(..., extra=...)` (same legal + protected filters,
re-sorted by value so the val-0 duplicate lands first) and into
`clog_audit(..., droppable_unpriced=...)` (the `val > 0` guard gains
the duplicate exception; contingent 0 <= val 0 still applies), so the
two sections keep agreeing on who is droppable. A lone K/DEF is
unchanged: never a drop in either surface. The golden suite pins it
with unit checks (keeper hurt / on bye / better-ranked bench keeper /
missing ranks / pool ordering / protected + reserve extras / clog
exception) and a live biconditional per league derived from the board's
own roster lines (FP ranks + [ON BYE]/[!STATUS] tags). Live after the
change, snapusa suggests ADD Estime / Harrison Jr. / Higbee, all
DROP McLaughlin, and DROP CANDIDATES names him; WW (single K, single
DEF) is unchanged.

### G8 clog audit: set-form contingency args (2026-11-22)

`clog_audit()` documented its contingency args as `{sid: True}` dicts
but read them with `.get()` — and the board passes `handcuff_of` as a
set. The `or {}` guard masked it only while the set was empty; the
first time a handcuff backup landed on the roster (WW: Emmett Johnson
behind Kenneth Walker III, added Nov 20), the whole G8 section crashed
with `'set' object has no attribute 'get'` and the board printed
`(unavailable: ...)` instead of the droppable-bench ranking and DROP
CANDIDATES. The multiplier now uses membership tests, so dicts and sets
are both accepted; the docstring says so. Golden tests: set-form unit
checks (same weights as dicts, drops unchanged) plus a live pin that
the G8 section never renders the crash stub. Same run: the Garoppolo
`[hold]` live pin is now conditional — a held player who is a
projected starter has no clog line (clog lines cover bench only), so
the tag asserts only when a line exists; the DROP-exclusion pins are
the live guarantee in that case.

### K/DEF branch uses the keeper, not roster order (2026-11-16)

The adjacent gap named above is now built: the K/DEF suggestion
branch took `mine[0]` (roster order) as the current unit, but K/DEF
carry no FantasyCalc value, so the val sort feeding `mine` is a no-op
and list order decided. `kdef_keeper()` (trade_board.py, next to the
other K/DEF helpers) picks the best FP-ROS rank (None rank sorts last,
then list order — the same stable fallback the duplicate audit uses),
and the branch now takes its current unit from it; `duplicate_kdef_drops()`
calls the same helper, so the two definitions can never drift. The
upgrade gate, the hurt/bye forced-replacement branches, and the
pending-claim bye exemption all compare against the keeper now. The
old failure modes: an FA worse than the keeper could pass the gate off
the bench unit's rank (churning a waiver slot for a bench cover that
never starts), and a hurt/on-bye bench unit could trigger a forced
replacement the healthy keeper never needed. Pinned with unit checks
(best-ranked-when-listed-second / missing ranks / unranked-never-beats-
ranked / sid-keyed / empty) plus a source-count pin and a live pin per
league (every suggested K/DEF move drops the keeper; upgrade moves
clear the gate against the keeper's rank).

### Suggested-move bye-week tag (2026-10-26)

The mirror case #30 left open: the RECOMMENDED player on bye, not his
own unit. The WAIVER WIRE top-FA lines already showed each FA's bye via
`_btag`, but the suggested-move lines — the lines Wesley acts on — did
not, so a Monday claim for a player who can't start Sunday hid the one
fact that changes the claim decision. `on_bye_this_week_tag()` now
appends `[ON BYE W.. — scores zero this week]` to every suggested ADD
(skill positions via the FP overall feed's `player_bye_week`, K/DEF via
`kdef_byes`) whose bye is the current NFL week. Tag only, never a
veto or a reselection: unlike the K/DEF replacement case, a bye-week
skill player can still be the right claim for rest-of-season value —
the tag prices the week, it doesn't kill the move.

### Swap-row bye-week tag (2026-11-02)

Same gap on the trade side: CANDIDATE SWAPS and 2-FOR-1 rows printed
`[bye N]` for the incoming player via `_btag`, but only the explicit
tag says he scores zero THIS week — a bare bye number needs the reader
to know the current NFL week. `on_bye_this_week_tag()` (FP overall
feed's `player_bye_week` vs current week) now appends
`[ON BYE W.. — scores zero this week]` to the incoming player on both
proposal row types. Tag only, never a veto or a reselection — same
reasoning as the waiver tag. Live case: the top snapusa row on
2026-11-02 sent Okonkwo for Chris Olave, bye 8 in NFL Week 8.

### Swap-row injury tag (2026-11-03)

Same gap, different axis: proposal rows printed clean names even for
an injured player — the top 2026-11-03 snapusa row offered Michael
Wilson (Questionable) and row 3 offered Carnell Tate (Questionable)
with no indication, while top-FA and trending lines already carry
`[!STATUS]`. `injury_tag()` (module-level pure helper; `_itag()`
closure in `main()` resolves Sleeper `injury_status` from the players
cache) now appends `[!STATUS]` to every side of every 1-for-1 and
2-for-1 row, right after that player's values. Tag only, never a veto
or reselection: Questionable is playable, and Out/IR/Doubtful/
Suspended are already E5-discounted in the lineup delta — the tag
names why the delta moved, and flags the game-time risk on the player
the row says "starts".

### Roster + hole-line injury tag (2026-11-04)

Same gap, remaining surfaces: YOUR ROSTER lines and HOLE-CREATING
lines still printed clean names — the at-a-glance view and the
hole-pricing surface, which the persona reads before any proposal row.
The same `_itag()` closure now appends `[!STATUS]` to every roster
line (all six positions, K/DEF included) and every hole-creating line.
Tag only, never a veto or reselection, same as the swap-row tag. Live
cases on the 2026-11-04 snapusa board: Joe Fagnano `[!Out]` and
Davante Adams `[!IR]` on the roster lines; the hole line (Dak
Prescott, healthy) correctly untagged.

### Waiver P-tag (2026-11-05)

Same gap, waiver side: the G5 `[P+ soft]`/`[P- brutal]` tag lived only
on YOUR ROSTER lines and inside swap deltas, while the waiver lines —
the Monday-claim surface — showed value alone. On Nov 4 Wesley had to
ask for a manual rerun to rank wire options by playoff schedule; under
that lens Brian Thomas Jr. jumped to #1 over Chris Bell on
Jacksonville's soft W15-17 WR slate. The existing `ptag_of()` closure
now appends the tag to every top-FA segment (`_fa_fmt`) and to the ADD
segment of every skill-position suggested move (K/DEF lines are a
no-op: G5 never tags those positions). Tag only, never a veto or a
reselection, and it never moves the suggestion ranking — the tag
thresholds (narrow band [P+] >= 1.05 / [P-] <= 0.95; wide band
>= 1.10 / <= 0.90) only fire on extreme slates, so a mildly soft slate
like BTJ's 1.026 stays untagged. Live cases on the 2026-11-05 WW board
(wide band): Trevor Lawrence, Dak Prescott, Matthew Golden, Dalton
Kincaid `[P+ soft]`, Josh Jacobs `[P- brutal]`; the snapusa wire was
all-neutral that day. The legend line now says waiver ADDs carry the
same tag.

### Radar injury tag (2026-11-06)

Same gap, radar surface: the G1 usage-gap lines (HOLD/SHOP/TARGET/
WIRE) printed bare names even for a Questionable player — the veto
already excludes Out/IR/Doubtful/Suspended from the radar, so a tag
here can only be Questionable, but a buy-the-usage line on a player
who may not play reads very differently untagged. The `_u1`
formatter now appends `injury_tag()` (Sleeper `injury_status` via
`sid_of_nkey`) right after the `(POS,TEAM)` parenthetical, plus a
legend line in the radar header. Tag only, never a veto or a
reselection — Questionable is playable, and the usage signal is still
real; the tag names the game-time risk on the buy-low. Live cases on
the 2026-11-06 boards: A.J. Brown `[!Questionable]` (missed Week 8,
DNP Wed, TBD vs GB Sun) on both boards, Dontayvion Wicks
`[!Questionable]` on snapusa.

### G8 clog-audit + divergence injury tag (2026-11-07)

Same gap, last two bare-name surfaces: the G8 roster-clog lines
(incl. DROP CANDIDATES) and the value-divergence lines still printed
clean names — the drop surface and the sell-high surface, which the
persona reads before any proposal row. The G8 render appends
`injury_tag()` (designation already carried in the ranked dicts'
`"inj"` field) after the contingent-value parenthetical, and the
DROP CANDIDATES line rebuilds its names from the ranked dicts so the
tag follows there too; `value_divergences()` appends the tag right
after the player's name, plus a legend line under the section header.
Tag only, never a veto or a reselection. The divergence veto already
excludes Out/IR/Doubtful/Suspended, so a tag there is Questionable;
a G8 line can show Out (an Out bench player is droppable, but the
tag names why he is cheap). Live cases on the 2026-11-07 boards: A.J.
Brown `[!Out]` on the WW clog audit (and on the DROP CANDIDATES line
— he was Questionable when the radar tagged him yesterday; the knee
flare-up has since ruled him out); the snapusa divergence lines were
all-healthy today, with 1 injured player excluded by the veto.

### Pending-offer STALE flag (2026-11-08)

The PENDING OFFERS section printed every open offer the same way,
with no age — a dead offer kept blocking trades silently. Registry
history: offers resolve in 0-2 days normally (Sep 20-29 rejections
within 2 days, Nov 5 feeler countered same day); the longest-lived
resolved offer, the Oct 28 Harrison counter, resolved on day 7. So
`offer_is_stale()` (with `offer_age_days()`, both fail-open on
unparsable/future dates) flags an offer open 7+ days, and the render
appends `<-- STALE (open Nd — verify still open in-app; only chat
resolves the row)` to its line. Display only — the ON-BLOCK stays,
same as the pending-claims STALE pattern; only chat edits the
registry, never auto-clear. Live case: the Nov 5 Jeanty+Vele→Lawrence
counter died at its 5:15pm lock that evening but was still `pending`
on Nov 8, keeping Jeanty on-block on the snapusa board; the flag
would have surfaced it for resolution on day 7 (Nov 12) at the
latest, and the Tuesday worker now sees the age on every open offer.

## Sleeper news trigger (zero-auth, for the interrupt-driven news scan)

The players DB carries `news_updated` (ms epoch) per player. Diff the
live `GET https://api.sleeper.app/v1/players/nfl` against the cached
copy for Wesley's rostered players: a newer `news_updated` means fresh
news on his guy — then use web search to find what it actually is.
402 players had news in the preceding 48h on 2026-09-21, including his
own (Stevenson, Daniel Jones). Headline text itself needs a FantasyPros
v2 API key (not yet obtained) — search is the fallback.

## Sleeper season clock

`GET https://api.sleeper.app/v1/state/nfl` → `week` (also `season`).
League `settings.trade_deadline` (snapusa 13, WW 11 as of Nov 17, 2026 —
the setting is live and moved once, never hardcode it). The engine maps
week → posture: W1-4 ACQUIRE TALENT, W5-8 BALANCED, W9 through the
league's deadline week WIN NOW, past deadline: waivers only. Past deadline the CANDIDATE SWAPS and
2-FOR-1 sections print only a suppression note (headers kept for the
Tuesday parser); the gate is `tb.proposals_suppressed()` on the ADV-FF-14
boundary (legal through Week N, locked at N+1), same boundary as the
posture line. Since 2026-12-11 the same gate also suppresses
HOLE-CREATING OPTIONS and G1 TARGET lines and relabels G1 SHOP /
divergence buy-low/sell-high labels (see the dated section at the end).

## Superflex QB coverage gap (2026-10-31)

`fi.coverage_gaps(..., is_sf=True)` flags a Superflex roster with no QB
beyond the QB + SUPER_FLEX slots — the Drew Lock lesson position. A QB
scratch there drops SUPER_FLEX to a flex player (a lineup hit, not a
forced zero like the TE gap), and the line carries `[EXPOSED:
<designation>]` when a QB starter is Questionable or worse. A waiver QB
add that closes it is tagged `[closes QB coverage gap]` via the same
`tb.closes_coverage_gap()` predicate as TE. Live in snapusa from the
Cousins trade on (Dak + Jones only, no QB3); skipped in wire-rich
(<=6-team) leagues like the rest of the audit.

The mirror (2026-11-20): `tb.creates_coverage_gap()` recomputes
`fi.coverage_gaps()` on the post-move roster (drop removed, add
inserted; add_pos None for an E15 stash ADD, which goes to IR and adds
no active cover) and returns the TE/QB gaps that were not already
present — FLEX-POOL excluded, same as the close tag. A suggested move
or stash ADD/DROP carrying a new gap is tagged `[CREATES <POS>
COVERAGE GAP]` (tag only, never a veto). The live case: the Nov 20
snapusa board printed ADD RB/TE / DROP Jimmy Garoppolo — dropping
Wesley's only QB3 (3 QBs for 2 slots) — with no warning, while ADD QB
/ DROP Garoppolo keeps 3 QBs and creates nothing.

## Partner-fit mirror on 1-for-1 swaps (2026-11-13)

The old 1-for-1 gate was the coarse `need_score` thinness flag: the
partner had to be thin (fewer startable players than slots+1) at the
sent player's position. Thin is not fit, in both directions. The live
cases from the Nov 10 board: the Olave holder's RB need read 0 (Kaelon Black
patched their room) yet Derrick Henry would still start for them — the
engine printed "(no clean 1-for-1 fits)" while the persona overrode it
with Henry→Olave; and the Nov 13 board's top 12 rows were all Chig
Okonkwo (133) for 583–1380 players at 77–90% UNFAIR gaps — +986 for
Wesley, deeply negative for the partner, who would never say yes.

The gate is now the partner's own lineup-points delta: `swap_delta`
with the roles reversed (partner sends `theirs`, receives `mine`) on
the same injury-discounted, G5 playoff-weighted basis, against the
partner's discounted projected lineup (computed once per partner).
Rows require it > 0 and print it as `[their lineup +N]` right after
the `[lineup ...]` bracket. Rows failing it are dropped with a count
note mirroring the lateral-drop note ("sent player couldn't crack
their projected starting lineup"). The partner's bye-cluster veto is
NOT applied: the 20% 3-starter penalty is already inside their delta,
and their bye week is their problem, not a reason to hide the row.
Golden tests: synthetic role-reversed `swap_delta` checks
(deep-but-weak partner still gains; the one-sided trap loses 35) plus
live pins that every 1-for-1 row carries a positive tag and the
partner-dropped note matches the mirror format.

## Partner-fit mirror, 2-for-1 extension (2026-11-14)

The 2-for-1 section kept the coarse `need_score` gate (both pieces
must be a position they need) after the 1-for-1 mirror landed — and
the Nov 13 WW board showed why that was the next trap: all five rows
sent Puka Nacua [!IR] (out to Week 15, value stale) for Gibbs, Allen,
Bowers, or McCaffrey — +4071 at best for Wesley, deeply negative for
the partner, who loses an elite for a player scoring zero until Week 15.

The gate is now `swap_delta_2for1_partner` (module-level, next to
`swap_delta`): the partner sends the elite and receives both pieces,
on the same injury-discounted, G5 playoff-weighted basis, against the
partner's discounted projected lineup (computed once per partner). A
discounted piece counts at its discounted value for them too, so an
IR headliner can't carry a package. Rows require it > 0 and print it
as `[their lineup +N]` right after the `[lineup ...]` bracket; rows
failing it drop with a count note mirroring the 1-for-1 one
("package couldn't crack their projected starting lineup"). Same
bye rule as the 1-for-1 mirror: the 20% 3-starter penalty applies
per incoming piece inside their delta, never a veto. Live after the
change: all five Puka rows dropped (23 partner-dropped total) and the
section tops out at honest two-sided rows (Golden+Hubbard→McCaffrey,
+1792 for Wesley, +763 for them). Golden tests: synthetic
`swap_delta_2for1_partner` checks (two cracking pieces gain +25;
weak pieces lose 50; lateral package gains 0; IR-discounted headliner
loses 15; bye-cluster penalty 25 − 22 = 3, never a veto) plus live
pins that every 2-for-1 row carries a positive tag, the header states
the rule, and the partner-dropped note matches the mirror format.

## Divergence-aware drop pool (2026-11-18)

The waiver drop pool drops the cheapest droppable bench player by raw
FantasyCalc value — and a stale-high number shields its owner from ever
being the drop. The live case: the Nov 17 WW board suggested DROP
healthy Patrick Mahomes (2150) for Burden/Likely/Skattebo while keeping
Drake Maye (2158), out indefinitely with a fractured ankle — but Sleeper
still carried no injury designation for Maye, so no E5 discount applied
and the raw value ordered the pool. (FantasyCalc repriced Maye to 0 the
next day, so the Nov 18 board already drops him; the hole is structural,
not the one player — the next slow reprice will do the same thing.)

The fix prices a CALC HIGHER-flagged bench player at his ECR-implied
value for pool ordering, the churn gate, and the hold-vs-spend edge:
`tb.divergence_adjusted_value(sid, fp, fval, players, rank_value)`
returns the FantasyCalc value of the player at the ECR-implied overall
rank (nearest rank when no player sits exactly there), built from the
run's own settings-matched fval. Same gate as the divergence section:
|FC rank − ECR rank| ≥ 12, CALC HIGHER direction only, and the same HURT
veto — an Out/IR/Doubtful/Suspended player's divergence is a repricing
artifact, not a signal (#28); Questionable stays adjustable, like the
section itself. The adjustment never exceeds the raw value (a
non-monotonic rank curve returns None, not a discount). The discount
scales with the divergence by construction: a 12-spot gap discounts a
little, a 110-spot gap (Daniel Jones, Nov 18: ECR 253 vs FC #143) a lot.

`tb.waiver_drop_pool(..., adj={sid: implied})` attaches the adjusted
value as `dval` on shallow copies and sorts/gates on it; `val` stays the
raw FantasyCalc number for display. The move line carries
`[CALC HIGHER: ECR-implied N]` via `tb.div_adjust_tag` at both DROP
render sites (suggested moves and the IR stash hunt — the stash DROP
draws from the same pool). K/DEF have no FC value and no ECR in fp, so
they adjust to nothing, and an empty fp degrades to a no-op. The G8
clog audit is untouched: it ranks by contingent value, a different
concept, so the two sections can order a flagged player differently —
the suggestion engine is the decision surface. Golden tests: unit
checks for the helper (CALC HIGHER / ECR HIGHER / sub-threshold /
exactly-12 boundary / HURT veto / Questionable / missing ECR or rank /
nearest-rank fallback / never-exceeds-raw / empty map), pool-ordering
checks (the Maye/Mahomes flip, dval carried with raw untouched,
protected exclusion still wins), tag checks, source-count pins (helper
call sites == 2, tag call sites == 3), and a live pin that any tagged
DROP names a CALC HIGHER-flagged player (vacuous Nov 18 — no flagged
player is a chosen DROP on either board).

## Protected holds (2026-11-21)

Wesley said Nov 18 to hold Jimmy Garoppolo — the Patriots were exploring
QBs during their bye (Maye out, Garoppolo played for McDaniels), a lottery
ticket, not a drop — and the Nov 20 board still suggested dropping him
twice (ADD Drew Lock / ADD Kaleb Johnson, both DROP Garoppolo), because no
registry recorded the correction. The chat-driven registries already
covered claims, plans, and offers; holds are the fourth: a standing
instruction about a player, not a transaction.

`protected_holds.md` (LOCAL-ONLY, never pushed — same as the other three
registries) carries one row per hold: `player_id | name | pos | date |
status | league | reason`, status `hold` (any other status is resolved
history). `tb.load_protected_holds(path, league=None)` mirrors
`load_pending_claims` exactly (per-league scoping, gh #26 logic; legacy
rows with no league column apply in every league; missing file -> {}).

Wiring: the hold ids join the G8 protected set (`_prot |= set(holds)`,
next to the on-block union), so `waiver_drop_pool()` excludes them from
the suggested moves and the IR stash hunt's ADD/DROP line — the same set
already fed both — and the clog audit call passes
`onblock=set(onblock) | set(holds)`, so a held player never reaches DROP
CANDIDATES; his clog line carries a `[hold]` tag. A `=== PROTECTED
HOLDS ===` section prints each open hold with its live status (HOLDING —
on his roster / GONE — no longer on any roster, or now on another
manager's roster — resolve the row), so the Tuesday worker can see why
the usual val-0 drop is gone. Holds gate waiver drops only, never
trades: a held player can still appear in a swap row — in practice a
val-0 bench player never cracks a partner's lineup, so no swap row names
him, but the hold itself is not a trade veto.

Live effect, Nov 21: with Garoppolo held, the snapusa board prints no
suggested moves at all — the next-cheapest droppable bench (McGowan,
245, Out) costs more than the top FAs (Lock 135, Johnson 44), so the
churn gate kills them. That is the hold working as instructed, not a
regression: the engine may not fund an add with a player Wesley said to
keep. Golden tests: loader unit checks (parse / released ignored /
per-league / legacy / missing file), source-count pins (loader def + one
call site, `_prot` union, clog-audit union), live pins per league
(section renders, no suggested DROP, `[hold]` clog tag, never in DROP
CANDIDATES, ww silent on a snapusa-scoped row), and a fixture-swap that
holds the live DROP CANDIDATE and asserts he leaves DROP CANDIDATES and
renders HOLDING, then restores the registry byte-identical.

## Rising-role wire (2026-11-25)

Nov 24, Wesley asked whether any RB was rising on the wire or if Week 13
had to come via trade. The chat scan said the wire was dry — and was
wrong: Ty Johnson (BUF passing-down back, 1 carry + 7 catches on 8
targets for 55 yds = 12.7 PPR W11, season-high snaps) was a free agent
the whole time. Root cause, two layers: (1) the ad-hoc scan used Sleeper
matchup `players_points`, which omits free agents never rostered in the
league; (2) the board itself had no breakout signal on the waiver
surface — suggested ADDs only ever consider the top-valued FA per
position, and the G1 WIRE line only catches usage-vs-output gaps
(buy-low), not a role breakout. Johnson's FantasyCalc value was ~0, so
he was invisible while the board suggested Dobbins, whose snap share
had collapsed 36% -> 1% (the Dobbins half — a snap-cliff avoid on
suggested ADDs — is built; see Snap-cliff avoid below).

Fix: `fi.load_usage()` now records `last_pts` (PPR of the most recent
stats week, alongside `last_touches`/`last_snap`), and
`tb.rising_role_wire(usage, nfl_week, sid_of, players, rostered, claims,
top_fa_sids)` selects free agents (RB/WR/TE) whose last game, within 2
weeks, shows >= 8 touches AND >= 8 PPR, ranked by last-game PPR, capped
at 3. It is the breakout half of the recent-role shield: same window and
games floor, but the touches branch only — the snap branch alone is
blocking-TE noise (1 touch, 59% snaps) — plus the PPR floor, so empty
touches (8 touches, 1.5 PPR) don't surface. Exclusions mirror the other
waiver surfaces: rostered, pending-claim, top-4 FA at his position
(already surfaced above), no NFL team (Koo lesson), HURT (G1 #28 veto).
Missing `last_pts` (rows built before the field existed) reads as 0 and
fails the gate — never a crash, never a guess. The board prints one
`rising role (...)` line in the WAIVER WIRE section with last-game
touches + PPR, the FC value, and the acquisition-path tag — line only,
never a suggested move, never a veto. Degrades to no line when the
nflverse fetch fails.

Golden tests: `load_usage` fixture pin (`last_pts` is the newest week's
PPR, 3.0, not the W5 breakout 15.8); selector unit checks (Johnson live
case ranked by last-game PPR; Dobbins collapse / empty touches /
snap-only / stale / one-game / QB excluded; PPR boundary inclusive at
8.0; top-FA / rostered / claimed / HURT / teamless exclusions; cap of 3;
empty/None usage; missing `last_pts`); live pins per league (every name
on the line is a free agent with a team, passes the HURT veto, is not a
top-4 FA, and recomputes to >= 8 touches and >= 8 PPR in the last 2
weeks from nflverse — vacuous when no free agent qualifies).

Live effect, Nov 25: snapusa prints Evan Engram (TE, DEN — 8 touches,
13.4 PPR W11, FC 0), Tai Felton (WR, MIN — 12 touches, 10.2 PPR W11,
FC 0), and Ronnie Rivers (RB, LA — 15 touches, 8.1 PPR W10, FC 0); the
4-team board prints Jack Bech (9 touches, 22.8 PPR W11), Antonio
Williams (11 touches, 21.2 PPR W11), and Blake Corum (21 touches, 20.9
PPR W10). The first cut excluded only the top-1 FA per position, and the
live pin caught the duplication — Ja'Kobi Lane (top-4 FA WR on snapusa),
Jeanty and Moore (top-4 FAs on the 4-team board) were on both lines;
the call site now excludes the full top-4 shown. Near-misses the gates
correctly hold out: Fehoko (8 touches, 7.9 PPR — just under the floor),
Ekeler (10 touches, 6.4 PPR), Estime (8 touches, 2.1 PPR, Out), Vele
(7 touches despite 14.6 PPR).

## Snap-cliff avoid (2026-12-01)

The other half of the Nov 24 Dobbins lesson. The rising-role wire (above)
is the breakout half; this is the collapse half. On Nov 24 the board
suggested ADD J.K. Dobbins / DROP Daniel Jones while Dobbins' snap share
had collapsed 36% -> 1% — Jonah Coleman had taken the Denver job in Week
11 (1 snap, 1 carry, 0 yards) and Dobbins' FantasyCalc value (168) hadn't
repriced the lost role. The injury veto couldn't catch it: Dobbins was
healthy at suggestion time (he was suspended later).

Fix: `fi.load_usage()` now records `prev_snap` (average snap share over
the games before the most recent one) and `snap_n` (games of snap
history), and `fi.snap_cliff(u, nfl_week)` fires when the last game is
<= 5% snaps after a >= 20% prior-game average, with >= 3 snap games of
history and the game within 2 weeks (one bye) — the mirror of the
recent-role shield's window, inverted. QBs included (a benched starter
reads the same way); K/DEF have no usage rows and never trip. A bench
player who never had a role (low prior average) or a one-game cameo (no
history) never trips it. The call site is `tb.pick_waiver_candidate()`
(2026-12-02 fall-through): a snap-collapsed top FA is skipped and the
next FA at the position is priced instead — same shape as the HURT veto,
with a skip-count note. The player
still shows on the top-FA lines, just never as a suggested ADD. Lookup
is by exact nkey only; an LA/LAR-style team mismatch fails open (no
veto) rather than attaching another team's snaps.

Calibration, W13 nflverse scan (last game W11+): 12 players trip the
gate league-wide, all plausibly role-dead — Winston (NYG, benched for
Dart's return), Mariota (WAS, Daniels back), Shedeur Sanders (CLE),
Dobbins (DEN), Legette (CAR), Raheim Sanders (CLE), Keaton Mitchell
(LAC), Demercado (HOU), Skyy Moore (GB), Reggie Virgil (ARI), Cade
Stover (HOU), Theo Wease (LAC). No live top FA in either league trips
it today (Dobbins is Suspended, so the HURT veto already excludes him),
so today's live effect is nil — the veto is insurance for the next
role collapse, carried by the unit tests and the live pin.

Golden tests: `load_usage` fixture pin (`prev_snap` 0.45 / `last_snap`
0.01 / `snap_n` 3 on a 0.50-0.40-0.01 series); selector unit checks
(Dobbins live case; QB benched-starter case; last/prior boundaries
inclusive at 0.05/0.20; low-prior, short-history, stale, K/DEF, and
missing-field negatives; empty/None; constants; one-call-site pin with
the skip-count note); live pin per league (no suggested ADD is
snap-collapsed — vacuous when a board suggests no moves).

Baseline note: the Dec 1 suite run was RED before this change on the
rising-role live pin — the pin's `split("; ")` cut Dulcich's entry in
two on the semicolon inside his `[CLAIM — clears ~Thu 12:12am PT (2d
drop cooldown); burns #11]` tag and failed on the phantom
"burns #11][P- brutal]" piece while the board line was correct. The pin
now splits only on "; " followed by a new entry start (`Name
(POS,TEAM)` lookahead), with a unit check on the Dulcich line. The
engine was not at fault; the pin was.

## Waiver fall-through to the next FA (2026-12-02)

The old suggestion loop priced only the top FA per position (QB/RB/WR/
TE) and skipped the whole position when that player was HURT,
snap-collapsed, or claim-pending — hiding the #2. Live case: A.J.
Brown (767, IR) sat atop snapusa's WR wire while Brandon Aiyuk (249,
+249/30d, healthy) was a real add the board never named. `tb.pick_
waiver_candidate(cands, claims, usage, key_of, nfl_week)` returns the
first candidate in value order passing every veto (value > 0, not HURT,
not snap-collapsed, not claim-pending) with the skip counts, or (None,
counts) when all are blocked — the same shape the K/DEF branch already
used for its top-healthy-FA pick. The churn gate still applies per
candidate, so a weak #2 can't surface on a thin edge; HURT skips stay
silent (no note), cliff/claim skips keep their count notes. Live effect
today: snapusa suggests ADD Aiyuk (WR) and ADD Kaleb Johnson (RB, 19 —
McGowan/Henderson/Dobbins all HURT above him), both vs the same
cheapest drop; WW unchanged.

Baseline note: the Dec 2 suite run was RED before this change on three
[!STATUS] pins — the name-keyed designation map kept whichever of two
same-named players iterated last, so Antonio Williams (WR WAS,
Questionable) read as the teamless RB's empty designation while the
board (id-keyed) correctly printed [!Questionable]. The pins now build
the map through `_inj_name_map()`, which drops colliding names (same
rule as the top-FA CLAIM pin's `_nm2pidcl`): a name that maps to 2+
players counts as unresolvable, never as a failure. Engine was not at
fault; the pins were.

Golden tests: `pick_waiver_candidate` fixture checks (healthy top;
HURT/cliff/claim top falls to #2 with counts; all blocked -> None;
zero-value/empty/None -> None; usage None fails open; one-call-site
pin); live pins per league (no suggested ADD is HURT or claim-pending;
fall-through firing pin — vacuous when no position has a HURT top FA
and a suggestion at once).

## Week-aware drop protection (2026-12-03)

The Dec 1 lesson: the board named Ty Johnson as a waiver DROP while he
was the W13 RB2 — Henry and Jeanty were both on bye (BAL/LV), so the
ROS-based drop pool couldn't see that a bench player was starting this
week. A ROS upgrade that costs a starting slot this week is a bad
recommendation even when the ROS math is right.

`tb.this_week_lineup_ids(bypos, eff_slots, flex_slots, bye_of, inj_of,
nfl_week)` replays the projected-lineup slot-fill (base slots, then
flex from the best remaining RB/WR/TE, same value order and tie-breaks)
over this-week-eligible players only: not Out/IR/Doubtful/Suspended and
not on bye this week (FantasyPros bye; an unknown bye is eligible, so a
missing feed degrades to the injury filter only). Questionable is
eligible — playable, and the roster/radar lines already tag it. The
call site takes the bench players in that lineup (`_tw_starters`,
ROS starters excluded) into the shared protected set, so the waiver
drop pool, the E15 stash hunt's drop, and the G8 DROP CANDIDATES all
agree; `fi.clog_audit(..., this_week=...)` excludes them from drops
and flags the ranked dicts so the board tags the lines
`[starts-this-week]`, and a count note names the protected players
under the suggested moves. The ADD at the same position would refill
the slot in theory, but the pool is shared across positions and the ADD
may himself be on bye — protect first, the next-cheapest drop is the
safe spend. Trade swaps are untouched: this is a waiver-DROP
protection, not a lineup-value change.

Live effect today: snapusa protects Caleb Douglas, Xavier Hutchinson,
and Will Shipley (ROS starters Adams/Williams/Loveland are all HURT,
so the three cover WR/flex slots this week); no suggested move changes
— all three snapusa moves DROP Mac Jones, who is not a this-week
starter (Flacco holds the Superflex QB2 slot on the 0-0 value tie).
Weekend warriors protects nobody (no ROS starter hurt or on bye W13).
The note firing with no move change is the expected shape most weeks;
the protection bites on bye-crater weeks, when the cheapest drop
would otherwise be the cover player.

Golden tests: `this_week_lineup_ids` selector checks (ROS-equal when
healthy; bye/HURT starter -> bench fills; Questionable stays; bye
bench never fills; IR/Doubtful/Suspended excluded; K/DEF never slotted;
empty/None and unknown-bye degrade; one-call-site + wiring pins) and
`clog_audit this_week` checks (excluded from drops, still ranked with
the flag, None/set degrade, combines with on-block); live pins per
league (no protected name is a DROP anywhere on the board; no
[starts-this-week] line is a DROP CANDIDATE; note count matches the
names — vacuous when nothing is protected).

## Starts/sits [!STATUS] mirror (2026-12-04)

The Dec 4 snapusa board's top swap rows read "Antonio Williams starts,
Mac Jones sits" while Williams is Out for multiple weeks (knee) and
Jones is Questionable — the row's sent/incoming names already carried
[!STATUS] (2026-11-03), but the "X starts, Y sits" fragment was the
last bare-name surface on a proposal row. An Out player named as
"starts" reads as a live starter and the E5-discounted delta credits
his value as one; the tag names the game-time risk on the line Wesley
acts on, same as the five prior [!STATUS] mirrors.

`tb.swap_delta(..., inj_of=None)`: optional sid -> Sleeper designation
lookup; when given, the sits/starts names carry `injury_tag()` (the
tag itself, not the designation — empty designation tags nothing).
Callers `sd` and `_pd` pass the board's players lookup; direct callers
without inj_of keep bare names (back-compat). `swap_delta_2for1`
(nested, in main scope) tags sits/starts via `_itag`, and `show_2for1`'s
fit fragment tags the incoming elite's name the same way.
`swap_delta_2for1_partner` is intentionally untouched: its sits/starts
are discarded at the call site, never printed.

Live effect today: all six snapusa swap rows now read "Antonio
Williams[!Out] starts, Mac Jones[!Questionable] sits". Weekend
warriors has no swap rows (deadline passed, proposals suppressed), so
its live pin is vacuous.

Golden tests: `swap_delta` fixture checks (tagged starts/sits,
back-compat bare names without inj_of, empty designations tag
nothing; one call-site pin for sd/_pd + the 2-for-1 sits/fit) and a
live pin per league — roster-sourced name->designation map for names
on Wesley's roster (the fragment draws from it, so the DB's
same-name collisions can't bite), DB map as fallback for the incoming
player, biconditional per resolvable name.

Queued, not built: the trending-velocity teamless filter (11 days
without a firing case — top-25 trending names all teamed; retire the
queue item if it stays unfired through the trade deadline, since the
board's trending surface matters less once trades close Dec 10).

## Starter-for-starter 1-for-1 pool (2026-12-05)

The 1-for-1 pool was surplus-only (`tradable()` — startable players
beyond the effective starters), so starter-for-starter deals were
invisible on both sides. The Dec 1 log records it: the engine missed
the live Henry deals by design (Henry/Jeanty/Shakir for
Javonte/Moore/Hutchinson — all projected starters), and the Dec 4
Moore -> Hampton shape is the same class. The gates already encoded
the safety logic (lineup delta, partner fit, bye veto); the pool only
decided what got priced.

`tb.swappable_pool(bypos, eff_slots, cutoff, lineup)` returns
[(player, thins, hole)]: surplus first (the old tradable order and
flags, untouched), then projected starters in lineup order, no
duplicates. thins: sending leaves zero startable depth beyond the
effective slots (the old first-surplus flag, generalized). hole:
sending leaves fewer startable players than effective slots — the
send creates a hole the persona must price. Only the lineup's
ids/positions are read, so the call sites pass the DISCOUNTED lineup
(`_my_lineup_d` / `_p_lineup`, the same lineup the delta baseline
uses); the returned entries are always the raw bypos dicts, so
displayed values and fairness gaps stay on raw FantasyCalc numbers.
K/DEF never enter (not in eff_slots). The 2-for-1 section is
untouched — it still takes surplus pieces by design (E3).

The call sites are the 1-for-1 loop only: mine (built after
`_my_lineup_d`, on-block still filters both halves) and per partner
(their hole flag is discarded — their depth is their problem, the
partner delta is the gate). A hole-creating send carries
`[CREATES YOUR POS HOLE]` on the row via `show_swap(..., hole=True)`
(the tag existed but was never passed); tag only, never a veto, same
as the other mirrors. The section legend states the pool and the tag.

Live effect today: snapusa goes from 5 rows to 12 — Loveland,
Davante Adams, and DJ Moore all appear as sent starters (Moore ->
Nix, 25% STRETCH, is the new shape that matters: a starting WR for
a starting QB at his thinnest position). No row carries the hole tag
today (no hole-creating send cleared the gates — Dak/Gibbs/Javonte
sends don't). Moore -> Hampton still does not generate: the partner
delta is -286 for ahf2101 (Hampton is their RB2, Moore only a flex
for them) — that deal is a Week-13 timing play on Wilson's bye, not
a ROS lineup gain, so the partner-fit gate correctly keeps it out;
the persona can still override with the timing argument. Dropped
counts grow with the pool (210 lateral / 465 partner-dropped today,
was 40) — count notes only, same format.

Golden tests: `swappable_pool` fixture checks (order + flags,
discounted-lineup-in/raw-dicts-out, empty/None degrade, K/DEF +
ghost + non-startable handling, 2 call sites + legend pin) and live
pins per league (hole-tag biconditional off TEAM NEEDS counts +
effective slots + the players DB; starter-send firing pin from the
raw-value lineup — vacuous when no starter deal clears the gates).

## Actionable bye tag (2026-12-10)

`_btag` printed every FantasyPros bye forever, so the Week-14 boards
carried a wall of dead warnings — Gibbs `[bye 6] [BYE-STACK W6]`,
Mahomes/Walker/Hubbard `[BYE-STACK W5]`, audit CLUSTER flags for
W5/W6/W11 — while the players actually on bye THIS week (Dak Prescott
and Javonte Williams in snapusa, CeeDee Lamb in weekend warriors)
carried only a bare `[bye 14]`: the explicit `[ON BYE]` tag existed
only for roster K/DEF (#30), suggested ADDs (2026-10-26), and incoming
swap players (2026-11-02). Scanning for who scores zero Sunday meant
filtering past noise and doing the week arithmetic by hand, in the
exact weeks (playoff push, both trade deadlines passed) where the
roster/waiver surfaces are the whole board.

New pure helper `tb.bye_tag(bye_week, nfl_week, stack_count=0)`:
past bye -> `""` (stack or not); current bye -> `[bye N]` plus
`[ON BYE WN — scores zero this week]`; future bye -> `[bye N]`;
`[BYE-STACK WN]` rides only on current/future byes at 2+ roster
mates. Unknown current week degrades to the old bare tag (never hide
a bye we cannot date); missing/garbage bye renders nothing. `_btag`
is the single wiring point — roster lines all six positions (K/DEF
bye falls back to `kdef_byes` when the overall FP feed omits the
unit), top-FA lines (WW's top-FA Dak Prescott now reads ON BYE W14
before anyone claims him), and both sides of 1-for-1 / 2-for-1 rows
(the sent side tags its own current bye too; the old duplicate
`_obt`/`_onbye` appends are gone). Suggested-move lines keep their
own `on_bye_this_week_tag` append (they never used `_btag` for the
ADD). The BYE WEEK AUDIT lists upcoming weeks only, printing
`(no upcoming byes)` when every bye has passed; header unchanged for
the Tuesday parser.

Golden tests: 8 `bye_tag` unit/wiring checks (past/current/future/
stack/missing/string/unknown-week, single-wiring-point + audit
source pins), the #30 pin updated to the new tag format, the
swap-row pin made segment-scoped (the sent side can now carry its
own ON BYE), and a live pin per league: no past-week
`[bye N]`/`[BYE-STACK WN]`/audit week anywhere on the board, and the
roster `[ON BYE W]` count equals the roster `[bye W]` count.

Queued-item note: the trending-velocity teamless filter reached its
Dec 10 retire date still unfired (today's trending names all teamed;
both trade deadlines passed, trending is a waiver-only surface) —
retired, not built. Reopen only if a teamless name actually trends.

## Post-deadline trade-framing cleanup (2026-12-11)

The Oct 30 suppression gate covered CANDIDATE SWAPS and 2-FOR-1, but
three trade-framed surfaces kept printing after both deadlines passed
(snapusa Week 13, weekend warriors Week 11; boards now Week 14):
HOLE-CREATING OPTIONS ("trading him leaves you with N startable..."),
G1 TARGET lines (buy the usage from another manager — no acquisition
path exists), and the G1 SHOP / value-divergence labels ("sell the TD
luck", "sell-high candidate", "buy-low window"). A Tuesday worker
reading those lines could surface a deal Wesley cannot legally make —
the same trap class as the original suppression.

Fix, all gated on the existing `deadline_passed` flag: HOLE-CREATING
prints only the suppression note (header kept for the parser); TARGET
lines are counted and suppressed ("N TARGET line(s) suppressed — trade
deadline passed; rostered players can't be acquired"); SHOP relabels
to REGRESSION RISK (start/sit caution — the TD-luck signal still
matters, the sell doesn't); `value_divergences(..., deadline_passed=)`
relabels ECR HIGHER to plain "hold" and CALC HIGHER to "calc
overvalues: drop-pool discount applies; no sell — deadline passed"
(the CALC HIGHER drop-pool discount itself is unchanged). HOLD and
WIRE lines are untouched — both are still actionable post-deadline.
Live on the Dec 11 snapusa board: Gibbs SHOP -> REGRESSION RISK, 4
TARGET lines suppressed, Dak CALC HIGHER relabeled.

Golden tests: divergence label unit checks (pre-deadline labels
byte-identical, post-deadline actions gone), a wiring source pin, live
no-trade-lines pins per league when past deadline, and fake-week e2e
pins (hole section is exactly the suppression note; no
SHOP/TARGET/trading-him/sell-high/buy-low anywhere). The G1 candidate
pin now also accepts REGRESSION RISK lines.

## Post-deadline pending offers are moot (2026-12-12)

The Dec 11 cleanup gated the trade-framed proposal surfaces, but the
pending-offers registry still acted post-deadline: roster lines
carried `[ON-BLOCK: pending offer to ...]`, PENDING OFFERS printed
as "never propose", and — the real harm — the on-block set feeds
the shared waiver-drop protection set, so a bench player named in
a stale `pending` row was silently removed from the suggested-move
DROP pool and the G8 DROP CANDIDATES during playoff waiver
decisions. Live case: the Dec 6 Moore/Adams/Jacobs/Charbonnet and
Loveland/Shipley/Fehoko/Odunze rows were still `pending` on Dec 12
(the Moore/Adams deal processed Dec 8) with both deadlines passed
(snapusa Week 13, WW Week 11; boards Week 14) — no trade could
land, yet the block and the drop protection stayed.

Fix: `tb.effective_onblock(onblock_raw, deadline_passed)` — the
effective map that gates roster tags, swap/hole filters, and drop
protection is empty past the deadline and passes through untouched
before it. The PENDING OFFERS section keeps its header and lists
the raw rows with a `MOOT (trade deadline passed — no ON-BLOCK, no
drop protection; only chat resolves the row)` suffix (STALE still
renders alongside it); the board never edits the registry, chat
resolves the rows. Pre-deadline behavior is byte-identical.

Golden tests: effective_onblock unit checks (empty post-deadline,
identity pre-deadline), a wiring source pin, the ADV-FF-07 live
pin made deadline-aware (MOOT + no `[ON-BLOCK` tag past the
deadline, flagged before it), and a MOOT biconditional on the
pending-offers fixture board against its own printed clock.

## G1 WIRE acquisition tag (2026-12-13)

The usage-gap radar's WIRE line ("free agents, buy the usage") was
the last recommendation surface with no acquisition path: top-FA
lines, the rising-role line, and suggested moves all carry
`[FA NOW]` / `[CLAIM — clears ..., burns #N]`, but a WIRE name
printed bare — so on a Monday board, when every Sunday player is
game-locked until the Tue run, "buy the usage" read as an instant
add (the Pineiro trap one surface later; the Nov 16 game-lock cases
were exactly this shape). Live Dec 13 snapusa WIRE names (Sutton,
Pierce, Worthy) were all genuinely FA NOW on Sunday morning — the
tag now says so instead of leaving it to inference, and will flip
to CLAIM on Monday's board when their teams have kicked off.

Fix: the ADV-FF-18 helpers (`_path` / `_pathtag` / `_claimtag`,
kickoff load, waiver slot) hoisted from the waiver section to above
the G1 radar (recent_drops is already complete there); `_u1(b,
wire=True)` appends `[CLAIM-PENDING]` when a claim is already filed
plus the shared `_pathtag` rendering. HOLD / SHOP / TARGET name
rostered players and stay untagged; the trending-velocity line
stays untagged by design (signal line, not a recommendation — see
the 2026-11-12 note). Tag only, never a veto or reselection.

Golden tests: a source wiring pin (helpers defined once, above the
G1 header; WIRE wired through `_u1(wire=True)`) and a live
biconditional per league reusing the top-FA CLAIM recompute —
every WIRE entry carries `[CLAIM — ...; burns #N]` iff the
drop-clock + game-lock recompute says claim, else `[FA NOW ...]`,
split on the Dec 1 rising-role entry splitter.

## Wire-board beneficiary freshness gate (2026-12-14)

Sleeper `injury_status` Questionable is sticky: it stays on starters
who already played a full role. Live Dec 14 wire board ranked Devin
Singletary #3 on the x1.25 beneficiary boost for Cam Skattebo
[!Questionable] — but Skattebo played W14 (12 touches) while
Singletary collapsed 10->4; Wesley had already withdrawn the
Singletary case by hand the night before. Same shape on the same
board: Chris Brooks boosted for Josh Jacobs [!Questionable] (22
touches W14), Savion Williams for Christian Watson [!Questionable]
(11), Jerry Jeudy for KC Concepcion Jr. [!Questionable] (10).

Fix in `bin/wire_board.py`: `beneficiary_detail()` returns the
starter id/status/team; `beneficiary_freshness()` gates the boost.
Out/Doubtful/IR is a declared absence, always fresh. Questionable
is fresh only when the starter did not play a full role
(>= 6 touches, QB-scaled to 12 attempts) in his team's latest
PLAYED week in the 3-week stats window (team-played derived from
any gp player that week, so a Monday-night team not yet kicked off
reads its prior week, never a phantom miss). Q-but-missed
(Waller/Tremble) and Q-but-exited-early keep the boost. Stale flags
lose the x1.25 and the evaluating-heir multiplier and print
`[BENEFICIARY STALE: <starter> played W.. (N tch) — no boost]` so
the demotion is auditable and chat can override on fresh news.

Golden tests: Singletary/Waller/early-exit/IR/MNF-unplayed/QB-scale
fixtures for `beneficiary_freshness` + detail-shape pin.
