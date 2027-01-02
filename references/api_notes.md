# API notes for the trade board engine

Endpoints, joins, engine invariants for `bin/trade_board.py` /
`bin/wire_board.py` (persona/output: `SKILL.md`). Wesley: `weslchen`,
user_id `1264143735290081280`.

## Sleeper (public, no auth)

- League: `GET https://api.sleeper.app/v1/league/{league_id}` —
  `roster_positions`, `scoring_settings.rec` (1.0 full / 0.5 half PPR),
  `settings.reserve_slots`, `settings.trade_deadline`.
- Rosters: `GET /v1/league/{id}/rosters` → `players[]`, `reserve[]`
  (IR), `settings.wins/losses`, `settings.waiver_position`,
  `owner_id`, `roster_id`. Users: `GET /v1/league/{id}/users` →
  `user_id` → `display_name`.
- Transactions: `GET /v1/league/{id}/transactions/{round}` (1–18);
  `type == "trade"` + `status == "complete"`; `adds` player_id →
  receiving roster_id, `drops` mirrors.
- Players DB: `GET https://api.sleeper.app/v1/players/nfl` (~15MB;
  cache, refresh weekly; keys are Sleeper IDs). Its `news_updated`
  (ms epoch): diff live vs cached for rostered players — newer stamp
  means fresh news, then web-search what it is (headline text needs a
  FantasyPros v2 key, not obtained).
- Season clock: `GET /v1/state/nfl` → `week`, `season`.
  `trade_deadline` is live and has moved once (snapusa 13, weekend
  warriors 11 as of 2026-11-17) — never hardcode. Posture W1-4 ACQUIRE
  TALENT, W5-8 BALANCED, W9–deadline WIN NOW, past it waivers only.
  Legal through deadline week N, locked N+1 (`proposals_suppressed()`,
  ADV-FF-14 boundary, same as posture line). Past it, LEAGUE TRADE
  HISTORY / MANAGER TRADE PROFILES print one-line stubs (2026-12-21,
  headers + trade count kept); the transactions loop itself stays
  ungated — it also collects `recent_drops` for waiver CLAIM tags.

Two fields mislead:

- `settings.waiver_position` is LIVE post-spend order, not the weekly
  order: after a manager spends claims it drops to the back until the
  weekly reset. Both leagues run `waiver_type=1` (reverse standings,
  reset weekly); `reset_waiver_priority()` derives the reset order
  (worst-first by wins, then points-for) and the board prints it in
  WAIVER PRIORITY COST whenever it differs from the live slot. Monday
  claims price off the reset order.
- IR slots are NOT in `roster_positions` — they are
  `settings.reserve_slots` (league count) + each roster's `reserve[]`.
  A player in `players[]` may already be in `reserve[]` (in IR, not on
  the bench); always check `reserve[]` before recommending an IR move.
- Reserve eligibility is per-league: `settings.reserve_allow_out /
  _doubtful / _sus / _na / _dnr / _cov` (1 = that designation may sit in
  reserve; IR/PUP always may). There is no `reserve_allow_questionable` —
  a Questionable occupant is ineligible everywhere and locks the roster
  (no moves process until activated/dropped; 2026-12-30 Charbonnet).
  Verified live 2026-12-31: snapusa out/doubtful/sus/cov = 1, weekend
  warriors all 0. `tb.ir_lock_occupants()` encodes this; both boards
  print ROSTER LOCKED. Players DB `injury_status` values seen:
  IR/PUP/Out/Doubtful/Questionable/NA/Sus/COV (note `Sus`, not
  `Suspended`, in the DB).

Trending: `GET /v1/players/nfl/trending/add?lookback_hours=24&limit=25`
is Sleeper-WIDE add counts, not league-specific — a proxy for waiver
urgency, never presented as his league's adds. G3 velocity = this
scan's trailing-24h adds vs the trailing 24h ending at the previous
scan (clean ratio; a baseline under an hour old is too overlapping).
Snapshots persist at `hidden_files/trending_snapshots.json` after every
successful scan. No usable baseline, or player absent/zero there →
NEW, never faked. Exactly one trending call per scan.

## nflverse (bulk CSVs, no auth)

Release-tagged flat files (nflverse/nflverse-data on GitHub), cached
24h (`nflverse_paths()`); every consumer degrades to a marked stub
when the fetch fails.

- `player_stats` / `stats_player_week_2026.csv.gz`: `target_share`,
  `air_yards_share`, `receiving_air_yards`, `receiving_epa`, `targets`,
  fantasy points → G1 usage radar, G5 defense-by-position.
- `snap_counts` / `snap_counts_2026.csv`: `offense_snaps`,
  `offense_pct` → G1 snap proxy, G6 INFERRED fallback.
- `depth_charts` / `depth_charts_2026.csv` (~52MB, daily): dedupe by
  latest `dt` PER GSIS ID, not name (name-keying leaves phantoms) → G6.
- `schedules` / `games.csv.gz` (NOT `sched_2026.csv`, 404s): ESPN event
  IDs → G5, G10. Gotchas: regular-season column is `game_type`, not
  `season_type` (player_stats uses `season_type`); file spans
  1999-present, so filter `season == "2026"`. Bye detection: fixed
  32-team set; a playoff week with no rows is UNSUPPORTED (neutral),
  never 32 phantom byes.

Route participation is in NONE of the free sources (nflverse, PFR,
FTN) — never synthesize it; target/air-yards share + snap% are the
labeled proxies.

Join nflverse to Sleeper IDs on normalized (name, team, pos) — the
working join (Sleeper's GSIS coverage is only ~31%).

## ESPN odds (core API)

- The public scoreboard endpoint
  (`site.api.espn.com/apis/site/v2/sports/nfl/scoreboard`) returns 403
  from this network despite a browser User-Agent. Do not use it.
- Working path:
  `https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/events/{eventId}/competitions/{eventId}/odds`
  (no `?limit` needed); game IDs from nflverse `games.csv.gz`. Parse
  the DraftKings entry (`provider.name == "DraftKings"`; code matches
  `"draft"` case-insensitively, falls back to any item with a `spread`).
- Game-level only: spread, total, moneylines. No player props exist in
  free data. G10 signals: line >= 7.0 → positive script for the
  favorite's pieces; total >= 48.0 → shootout watch; total <= 41.5 →
  grind fade; underdog catching >= 7.0 → negative script; total moved
  >= 2.0 from open → market-moved note.
- Degraded path: keep the last good `hidden_files/game-odds.md`, exit
  nonzero, print "No pricing data available today".

## FantasyCalc (public, no auth) — value baseline

`GET https://api.fantasycalc.com/values/current?isDynasty=false&numQbs={1|2}&numTeams={n}&ppr={0|0.5|1.0}`

Match settings: `numQbs=2` Superflex (QB premium), `numTeams`,
`ppr`, redraft `isDynasty=false`. `positionRank`/`overallRank`/`value`/
`trend30Day` are top-level entry keys, NOT inside `player`. Join on
`str(player.sleeperId)`. No K/DEF values (FantasyPros below).

Startable cutoffs (slots + flex depth): QB = teams×2.2 (SF) or ×1.3 (1QB), RB = teams×2.6,
WR = teams×3.0, TE = teams×1.5. Tune if they drift.

Rototrade-style calculators underweight roster hole and league
market; persona judgment layers add exactly that.

## FantasyPros rest-of-season ECR + bye weeks (scraped, no auth)

`GET https://www.fantasypros.com/nfl/rankings/ros-ppr-overall.php`
(full PPR) or `.../ros-half-point-ppr-overall.php` (half). The page
embeds `var ecrData = {...}`: `players[]` with `player_name`,
`player_bye_week`, `rank_ecr`, `pos_rank`, `tier`, `player_owned_avg`.
Send a browser User-Agent; the anonymous
`partners.api.fantasypros.com` endpoint is unreachable from this
network — page scrape is the working path.

- Do NOT use the `{ppr|half}-ppr-cheatsheets.php` URLs (gh #24): they
  302 into the PRESEASON draft cheatsheet (`ranking_type_name:
  "draft"`). True ROS pages carry `ranking_type_name: "ros"` and type
  "ROS PPR"/"ROS Half PPR". The engine rejects any non-`ros` page and
  degrades to "unavailable this run" rather than printing draft ranks
  as ROS ECR.
- `ecrData.week` is 0 on ROS pages — not a staleness signal;
  `last_updated` (e.g. "9/28") is.
- Join to Sleeper IDs on normalized names (lowercase, strip periods /
  apostrophes / suffixes Jr/Sr/II/III/IV/V). On collisions prefer a
  player WITH an NFL team, then `active`, then lowest `search_rank`.
- `rank_ecr` vs FantasyCalc `overallRank`: |diff| >= 12 spots flags a
  buy-low/hold (ECR higher) or sell-high (calc higher) candidate.
  Out/IR/Doubtful/Suspended players are vetoed from divergence and G1
  radar (feeds reprice the same injury at different speeds; the gap is
  a staleness artifact). Questionable stays, tagged `[!STATUS]`.

K/DST: `ros-k.php` / `ros-dst.php` (same embed, UA, ros guard).
`get_fp_kdef()` returns `{sid: (rank, bye_week)}` (board derives
`kdef_byes`); DEFs join via
`"first_name last_name"` (Sleeper `full_name=None`, player_id is the
team abbrev, e.g. `HOU`). `player_bye_week` is a string and a few
kickers omit it — reads None, never a phantom week. Sleeper carries
no K/DEF bye week, so FantasyPros is the only bye source for K/DEF.

## Bye, injury, and playoff tags (display only, never a veto)

`tb.bye_tag(bye, nfl_week, stack_count=0)`, wired through `_btag`:
past bye → nothing; current → `[bye N]` + `[ON BYE WN — scores zero
this week]`; future → `[bye N]`; `[BYE-STACK WN]` only on current/
future byes shared by 2+ roster mates. Unknown week → bare tag (never
hide an undatable bye); missing/garbage bye → nothing. `_btag` covers
roster lines (all six positions; K/DEF bye falls back to `kdef_byes`),
top-FA lines, both sides of swap rows. Suggested ADDs use
`on_bye_this_week_tag()`. BYE WEEK AUDIT: upcoming weeks only
(`(no upcoming byes)`), clusters of 3+ flagged. A bye-week ADD can
still be the right ROS claim — tag prices the week, never reselects.

`injury_tag()`/`_itag()` append `[!STATUS]` (Sleeper `injury_status`)
on roster, hole-creating, swap-row (both sides, after values),
starts/sits (`swap_delta(..., inj_of=...)`; no `inj_of` = bare names;
`swap_delta_2for1_partner` untagged, never printed), G1 radar (after
`(POS,TEAM)`, legend line), G8 clog + DROP CANDIDATES (`"inj"` field;
Out can show — names why he is cheap), and divergence lines (legend
line). Questionable is playable; worse is E5-discounted in deltas.

Playoff weeks on both boards are remaining-only
(`tb.remaining_playoff_weeks(nfl_week, pstart, last)`; wire last=17,
trade last=18): past playoff weeks never weight a claim or delta
(2026-12-28 — W15 priced Week 17 decisions). Legends print the
remaining span (e.g. `W17-18`), never a hardcoded W15-17.

Waiver P-tag: `ptag_of()` appends G5 `[P+ soft]`/`[P- brutal]` to
top-FA segments and skill suggested ADDs (K/DEF no-op); narrow band
>=1.05/<=0.95, wide >=1.10/<=0.90, extreme slates only; never moves
ranking; legend line says ADDs carry it.

## Waiver acquisition path: two locks

An unrostered player is a CLAIM, not a free agent, if EITHER lock
holds (`acquisition_path()` / `claim_eta()`):

1. Drop clock — dropped within `waiver_clear_days` (2, read live from
   league settings).
2. Game lock — his NFL team has kicked off and the next weekly Tue
   run has not happened (snapusa 00:05 PT, weekend warriors 00:02 PT,
   `WAIVER_RUN_MINUTE`), whatever the drop clock says.

`claim_eta()` renders the LATER clear. `fi.load_game_kickoffs()`:
{team: kickoff epoch ms} from cached `games.csv.gz` (`gameday` +
`gametime` as America/New_York; bye team has no row, never locked);
`tb.game_clear_ms()` = next Tue run after kickoff or None,
`tb.game_locked()` the boolean. Schedule unavailable → drop clock
alone, never a crash/faked schedule. Rosters API shows unrostered,
not waiver status — never call a locked player "free" from it.

Shared `_claimtag()`/`_path`/`_pathtag` (above G1 radar) render
`[CLAIM — <eta>; burns #N]` (semicolon: top-FA lines are comma-joined)
on suggested moves, top-FA, rising-role, and G1 WIRE lines (plus
`[CLAIM-PENDING]` if filed; HOLD/SHOP/TARGET rostered, untagged;
ADV-FF-18 helpers, hoisted with kickoff load + waiver slot above G1,
where `recent_drops` is already complete; `_u1(b, wire=True)`).
`[FA NOW ...]` renders on suggested/rising/WIRE lines; FA NOW is
untagged only on top-FA lines. Tag only. Trending-velocity stays untagged/
unfiltered: signal, not a recommendation.

Teamless players never surface: Sleeper keeps cut players
`active: true` with `team: null`, and a player with no NFL team cannot
score. The FA pool requires a truthy `team` (DEFs carry their abbrev,
unaffected) for top-FA lines, suggested ADDs, K/DEF replacement and
upgrade gates; `ir_stash_candidates()` applies the same guard.

## Waiver suggestion engine

`tb.pick_waiver_candidate(cands, claims, usage, key_of, nfl_week)`:
first FA in value order passing value > 0, not HURT
(Out/IR/Doubtful/Suspended), not snap-collapsed, not claim-pending,
with skip counts, else (None, counts). Blocked top FA falls through;
churn gate applies per candidate; HURT skips silent, cliff/claim
skips noted.

- Snap cliff: `fi.load_usage()` records `prev_snap` (mean share before
  last game), `snap_n`, `last_pts`, `last_touches`, `last_snap`.
  `fi.snap_cliff(u, nfl_week)` fires at last game <=5% snaps after
  >=20% prior average, >=3 snap games, within 2 weeks. QBs included,
  K/DEF none; never-roled/cameo never trips. Still on top-FA lines,
  never a suggested ADD. Exact-nkey lookup; team mismatch fails open.
- Rising-role wire: `tb.rising_role_wire(...)` — FA RB/WR/TE, last
  game within 2 weeks, >=8 touches AND >=8 PPR, ranked by last-game
  PPR, cap 3 (touches only; snap-only is blocking-TE noise; PPR floor
  excludes empty touches). Excludes rostered, claim-pending, top-4 FA
  at position, teamless, HURT. Missing `last_pts` = 0, fails gate.
  One line (touches, PPR, FC value, path tag); never a move/veto; no
  line if nflverse fails.
- Drop pool: cheapest droppable bench, protections shared by suggested
  moves, stash-hunt DROP, and G8 DROP CANDIDATES:
  - Protected holds + on-block offers (below).
  - This-week starters: `tb.this_week_lineup_ids(...)` replays
    slot-fill (base, then flex RB/WR/TE) over eligible players (not
    Out/IR/Doubtful/Suspended, not on bye; unknown bye and
    Questionable eligible). Bench fillers are protected;
    `clog_audit(..., this_week=...)` tags `[starts-this-week]`, count
    note under moves. Protect even if a same-position ADD would
    refill. Waiver drops only, trades untouched.
  - Divergence-adjusted: CALC HIGHER bench player (>=12 gate, calc
    direction, HURT veto, Questionable adjustable) priced for pool
    order/churn/edge at ECR-implied value (FC value at his ECR rank,
    nearest rank; `divergence_adjusted_value()`, never above raw,
    non-monotonic → None). Carried as `dval`; `val` stays raw;
    `[CALC HIGHER: ECR-implied N]` at both DROP sites. K/DEF/empty FP
    adjust to nothing. G8 untouched (contingent value) may differ.
  - Duplicate K/DEF below; `clog_audit()` args accept dicts or sets.

## K/DEF streaming

DEF streamer context (`fi.def_streamer_context()`, 2027-01-01, Dec 31
Rams/Jacksonville lesson): every DEF surface (roster, top-FA,
suggested ADD) carries `[STREAM W.. vs OPP: opp last-6g skill PPR/g
(#rank/32, low=soft), giveaways/g, sacks allowed/g; own last-6g
takeaways/g, sacks/g]`, from nflverse skill rows only — an offense's
giveaways/sacks suffered against a defense are that defense's
takeaways/sacks. Annotation only, never rank/gate input. Current-week
rows excluded (partial week), bye or missing schedule week = no tag,
LA/LAR both keyed, points-allowed not in the free feed, never claimed.

Current unit = keeper (`kdef_keeper()`: best FP ROS rank, None last,
then list order) — never roster order, since K/DEF have no FC value.
`duplicate_kdef_drops()` shares the helper. Upgrade, forced branches,
and pending-claim bye exemption all compare against the keeper.

- Upgrade only: top-12 ROS unit >=8 ranks better than keeper
  (`KDEF_STREAM_TOP=12`, `KDEF_RANK_GAP=8`). FP fetch fails →
  forced-replacement-only.
- Forced: keeper hurt, on bye this week (`[ON BYE W..]`), or no unit
  rostered. Pick = best healthy FA not on bye, any rank
  (`kdef_bye_replacement()`; empty slot: `kdef_empty_slot_pick()`).
  No upgrade fall-through; all FAs on bye → no swap, tag warns.
- Cover suppresses forced: `kdef_cover()` = first other unit that can
  start (not HURT/on bye; Questionable playable). With cover, no
  forced move and no upgrade fall-through — slot is not scoring zero.
- Empty slot: claim-pending top pick falls through to next FA (bye
  branch skips the position instead); pending FAs ahead count in the
  skip note. "ADD X / DROP Y — you have no K rostered (empty slot
  scores zero)"; DROP = cheapest droppable bench when FULL, none when
  a slot is open, explicit "a drop is required first" when FULL with
  none droppable. Forced moves (edge 0) sort ahead of churn so a zero
  slot stays in the printed top-5.
- Duplicate K/DEF droppable only when keeper healthy and not on bye
  (else it is cover), never a starter; feeds
  `waiver_drop_pool(..., extra=...)` and
  `clog_audit(..., droppable_unpriced=...)`. Lone K/DEF never a drop.

## Trade proposals

- Pool: `tb.swappable_pool(bypos, eff_slots, cutoff, lineup)` →
  [(player, thins, hole)]: surplus first (old `tradable()` order/
  flags), then projected starters, no duplicates. `thins` = zero
  startable depth left beyond slots; `hole` = fewer startables than
  slots, row tagged `[CREATES YOUR POS HOLE]` (tag only). Pass the
  DISCOUNTED lineup (ids/positions); entries are raw dicts, so values/
  fairness stay raw FC. K/DEF never enter; 1-for-1 only (2-for-1 is
  surplus by design); on-block filters both halves; partner hole flag
  discarded.
- Partner-fit mirror: row must gain the PARTNER lineup points —
  `swap_delta` role-reversed (1-for-1) or `swap_delta_2for1_partner`
  (partner sends elite, receives both). Injury-discounted, G5-weighted,
  vs partner's discounted lineup (once per partner). Require > 0,
  print `[their lineup +N]`; failures drop with a count note
  ("couldn't crack their projected starting lineup"). Partner
  bye-cluster veto NOT applied: 20% 3-starter penalty is inside their
  delta (per piece in 2-for-1), never a veto. Discounted/IR pieces
  count discounted for them too.
- Coverage (Drew Lock lesson): `fi.coverage_gaps(..., is_sf=True)`
  flags no QB beyond
  QB + SUPER_FLEX (scratch → flex player, a hit not a forced zero
  like TE), `[EXPOSED: <designation>]` if a QB starter is Questionable
  or worse; closing add tagged `[closes QB coverage gap]`
  (`closes_coverage_gap()`, same as TE). Skipped in <=6-team leagues.
  Mirror `creates_coverage_gap()` recomputes post-move (stash ADD
  add_pos None — IR adds no cover), tags new TE/QB gaps
  `[CREATES <POS> COVERAGE GAP]`; FLEX-POOL excluded; tag only.

## Registries (chat-driven, local-only, never pushed)

Pending claims/plans/offers/holds are markdown registries Sleeper
cannot see; only chat edits them, board never auto-clears.

- Protected holds (`protected_holds.md`): one row per hold,
  `player_id | name | pos | date | status | league | reason`; status
  `hold` is open, anything else resolved history.
  `tb.load_protected_holds(path, league=None)` mirrors
  `load_pending_claims` (per-league scoping; legacy rows with no league
  column apply everywhere; missing file → {}). Hold ids join the G8
  protected set and the clog audit's on-block set, so a held player is
  never a suggested/stash DROP or DROP CANDIDATE; his clog line carries
  `[hold]`. `=== PROTECTED HOLDS ===` prints each open hold's live
  status (HOLDING on his roster / GONE / now on another manager's —
  resolve the row). Holds gate waiver drops only, never trades.
  The wire board reads the same registry (2026-12-27; before that it
  never did and could name a held player the DROP): `wb.pick_drop`
  excludes held bench absolutely (no whole-bench fallback, unlike
  insurance cover), all-held bench renders "no droppable bench —
  empty or all held", DROP PROTECTION flags `[HOLD — protected
  since ..., not a drop]` and sorts held bench after droppable, and
  the wire board prints its own `=== PROTECTED HOLDS ===` live-status
  section.
- Pending offers: open 7+ days renders `STALE (open Nd — verify still
  open in-app; only chat resolves the row)` (`offer_is_stale()` /
  `offer_age_days()`, fail-open on unparsable/future dates). Display
  only pre-deadline — the ON-BLOCK and drop protection stay.

## Post-deadline board

Past deadline, no surface may print a deal Wesley cannot legally
make. Gated on `deadline_passed`; headers kept for the Tuesday parser:

- CANDIDATE SWAPS, 2-FOR-1, HOLE-CREATING OPTIONS: suppression note
  only.
- G1 TARGET lines: counted and suppressed ("N TARGET line(s)
  suppressed — trade deadline passed; rostered players can't be
  acquired"). SHOP relabels to REGRESSION RISK.
  `value_divergences(..., deadline_passed=)` relabels ECR HIGHER to
  plain "hold" and CALC HIGHER to "calc overvalues: drop-pool discount
  applies; no sell — deadline passed" (the drop-pool discount itself
  is unchanged). HOLD and WIRE lines are untouched — still actionable.
- Pending offers are moot: `tb.effective_onblock(onblock_raw,
  deadline_passed)` is empty past the deadline (roster tags, swap/hole
  filters, and waiver-drop protection all clear) and passes through
  untouched before it. PENDING OFFERS still lists raw rows with a
  `MOOT (trade deadline passed — no ON-BLOCK, no drop protection; only
  chat resolves the row)` suffix; STALE renders alongside.

## Wire-board beneficiary freshness

Sleeper Questionable is sticky on starters who played a full role.
In `bin/wire_board.py`, `beneficiary_detail()`
returns starter id/status/team and `beneficiary_freshness()` gates the
x1.25 beneficiary boost: Out/Doubtful/IR is a declared absence, always
fresh. Questionable is fresh only when the starter did not play a full
role in his team's latest
PLAYED week in the 3-week stats window (team-played derived from any
gp player that week, so a Monday-night team not yet kicked off reads
its prior week, never a phantom miss). Full role (2026-12-25,
`tb.stale_q_full_role()`, shared with the trade board's insurance /
contingent stale-Q gate) = >= 6 touches (QB-scaled to 12 attempts)
AND >= 40% snap share (`off_snp`/`tm_off_snp` — Sleeper weekly stats
carry both), or >= 65% snaps alone (WR/QB on the field all game on
few touches); missing snap data falls back to touches alone.
Q-but-missed, Q-but-exited-early, and Q-but-limited-return (Barkley
13 tch on 32% snaps W15 — the old touches-only gate read job-back
and Bigsby stayed unflagged) keep the boost. Stale flags lose the
x1.25 and the evaluating-heir multiplier and print
`[BENEFICIARY STALE: <starter> played W.. (N tch, NN% snaps) — no
boost]` (auditable; chat can override).

## Wire-board drop preference bound

`pick_drop()` in `bin/wire_board.py` prefers dropping the add's
position (roster shape) via `SAME_POS_DISCOUNT`. Since 2026-12-15
the discount is x2/3 — shape is worth at most a 1.5x volume premium.
The old x0.45 (2.2x premium) named Dak Prescott, bench only because
of his W14 bye lineup, as the DROP for a Mariota QB add over a far
cheaper cross-position drop (Harris), flagged DROP COSTS MORE but
still named. Past the bound the cross-position drop wins. The bound
also makes drop protection exact: rising x1.5 times shape x2/3 nets
x1.0, so a rising same-pos player drops only on raw volume, never
on shape alone.

## Wire-board insurance drop protection

`insurance_label()` in `bin/wire_board.py` (2026-12-16): a bench
player who is the fresh beneficiary (freshness gate above) of an
injured starter on Wesley's own roster, absorbed a real role in his
latest played week (`INSURANCE_MIN_LATEST` = 4 touches, QB-scaled),
and is not himself hurt, is insurance cover. `pick_drop()` excludes
him while any other bench player exists (mirror of trade_board G8
handcuff protection); as the whole bench he is still named, flagged
`[INSURANCE — cover for <starter>]`, and the DROP PROTECTION table
flags him `not a drop` and sorts him after droppable bench. Live
case: Pacheco (16 touches W14, trend flat off one played week) was
the named DROP for the #1 wire add Dec 15-16 while Gibbs was Out —
rising-volume protection cannot see a one-week contingency.
Extension (2027-01-02, Brooks/Jacobs): `cover_insurance()` labels
the first already-mine absorber in rule 12 audit order who is
add-eligible and clears the rule 13 heir floor (depth <=2 or >=20
snaps last played) for a Questionable/Doubtful roster player,
regardless of the stale-Q freshness gate or latest-week absorption;
main merges it onto unlabeled bench entries (insurance wins over a
contingent label). Live case: Brooks (depth 2, 19 snaps, 0 W16
touches behind a full-role Jacobs) was the named DROP on every
ranked line Jan 2 while rule 12 printed him as the cover already
mine for Monday's Jacobs contingency — Wesley had added him Jan 1
for exactly that. A stale tag can be a re-injury practice reports
know (Jacobs DNP Thu/Fri) and the stats feed does not; the audit
treats the contingency as live, so the drop pool must too. Deeper
same-team bodies and below-floor committee absorbers earn nothing.

## Wire-board contingent bench

`contingent_label()` in `bin/wire_board.py` (2026-12-23): the same
absorbed-heir shape (shared `_absorbed_heir_detail()` — fresh
beneficiary, latest played volume >= 4 touches QB-scaled, backup
not hurt) behind an injured starter on another roster. No slot of
Wesley's strands, so no exclusion: `_drop_score()` multiplies by
`CONTINGENT_MULT` x1.5, combined with the trend multiplier capped
at x1.5 (rising+contingent is one piece of evidence — the role
absorbed because the starter is out — never x2.25; falling+
contingent nets x1.05), and `fmt_contingent()` flags
`[CONTINGENT — heir to <starter>; bar raised, value tied to his
status]` on the ranked DROP, cover ADD/DROP, insurance ADD/DROP,
and DROP PROTECTION table. Live case: Dec 23 every snapusa ADD
named Tank Bigsby (2->5 tch, heir to Saquon Barkley [!Out], Thu
kickoff) as the DROP with only a rising flag; Dotson (London
[!Out]) and Ewers (Lawrence [!Out]) flagged the same run, Brian
Robinson Jr. correctly not (Bijan Questionable but played a full
role — stale tag, freshness gate).

## Trade-board insurance mirror + full clog ranking

`insurance_cover()` in `bin/trade_board.py` (2026-12-17) mirrors the
wire board's insurance rule onto the trade board's drop pool and G8
DROP CANDIDATES. Live case: Dec 17 snapusa board named Isiah Pacheco
the lone DROP CANDIDATE while Jahmyr Gibbs was [!Questionable] —
G6's handcuff map reads `depth_chart_order` (Sione Vaki depth 1,
Pacheco rank 3), ahead-out only fires on HURT starters, and the
last-game role shield needs >= 2 games in the nflverse usage row
(Pacheco's DET row has 1 game, 16 touches W14). Definition: bench
player, same NFL team + position as an injured (Questionable /
Doubtful / Out / IR) projected starter ahead of him by Sleeper
`search_rank` (never depth order), who absorbed the role in his
last game within 2 weeks (>= 4 carries+targets or >= 40% snaps —
the snap path covers QBs, whose usage touches exclude pass
attempts), and is not himself hurt. A Questionable starter who
played a full role (`stale_q_full_role()`: >= 6 touches AND
>= 40% snaps, or >= 65% snaps alone; 2026-12-25 Barkley lesson) in
the same-or-later week than the backup's absorbed game is a stale tag
(Singletary gate) — no insurance. Cold/hurt backup, other-team
starter, missing usage: no insurance, never invented. The set joins
the shared `_prot` drop-pool protection and the G8 blocked set;
clog lines tag `[insurance: cover for <starter> [!STATUS]]`. The
clog audit also prints the FULL bench ranking instead of the
cheapest 6 — Pacheco ranked 7th below val-0 lines, so the named
DROP CANDIDATE (and the protected-holds fixture target) had no clog
line at all.

## Trade-board contingent bench mirror

`contingent_bench()` in `bin/trade_board.py` (2026-12-24) mirrors
the wire board's contingent bench (above) onto the trade board:
same absorbed-heir definition as `insurance_cover()` (fresh injured
starter ahead by `search_rank` or `depth_chart_order` 1, absorbed
last game within 2 weeks >= 4 touches or >= 40% snaps, backup not
hurt, stale-Q gate identical), except the injured starter is on
another roster — Wesley's own starter's heir is insurance, never
contingent. Pricing: a priced heir stays droppable behind the wire
x1.5 raised bar (`CONTINGENT_MULT`, keep in sync) applied as a
`waiver_drop_pool(mult=...)` factor on the (divergence-adjusted)
drop value — pool order and churn gate both price it, `ecr_val`
keeps `div_adjust_tag` printing the pure ECR-implied number — and
as +0.5 in the G8 clog contingent value, where a contingent-only
boost does not remove him from DROP CANDIDATES (no slot strands).
An unpriced heir (FantasyCalc val <= 0) is excluded from the pool
like insurance: x1.5 x 0 prices nothing, unpriced is not droppable.
`contingent_tag()` flags `[CONTINGENT — heir to <starter>; bar
raised, value tied to his status]` on suggested moves, the
empty-slot K/DEF forced add, and the IR-stash move; clog lines tag
`[contingent: heir to ...]` and DROP CANDIDATES repeat the flag.
Live case: Dec 24 snapusa board named Tank Bigsby (FC 0) the bare
DROP for every suggested move, clog contingent 0.0 untagged, the
day after the wire board priced him. Same run after the fix:
Virgil (Michael Wilson [!IR]), Dotson (Drake London
[!Questionable]), Tremble (Darren Waller [!Questionable]), and WW
Emanuel Wilson (Jadarian Price [!IR]) flagged — but Bigsby himself
stayed unflagged: Barkley flipped Out -> Questionable and played
13 touches W15, so the touches-only stale-Q gate read job-back (his
32% snap share was invisible to it). Fixed 2026-12-25: full role is
touches AND snap share (`stale_q_full_role()`, above), so a limited
return keeps the heir flagged on both boards; practice DNPs remain
news-layer.

## Wire-board questionable-cover audit

`questionable_cover()` in `bin/wire_board.py` (2026-12-18, rule 12;
Dec 13 Johnston rule): for each Questionable/Doubtful player on
Wesley's roster (starter or bench, never IR), the top-3
same-team/same-position absorbers print under
`=== QUESTIONABLE COVER ===` with live status (mine / rostered
elsewhere / FA with the shared `_path_tag` acquisition tag), kickoff
deadline (`fmt_kickoff`, PT; missing schedule row prints unknown,
never invented), and the exact ADD/DROP if ruled out (drop from
`pick_drop`, rising/insurance flags carried; dropping the
questionable player himself is flagged, the Harris shape). When an
absorber is already mine the ADD/DROP is suppressed to a no-add line
with the FA name as fallback only — naming Saylors/DROP Tremble
while Pacheco covered Gibbs was the live trap on first run.
Absorbers rank by latest played snaps, then weighted volume, then
depth-chart order: Brooks (32 snaps) is Jacobs' RB2, Kaleb Johnson
(2 snaps) RB3, and volume alone reversed them (Dec 17). No
search_rank-ahead gate — Johnston was ahead of Harris, which is why
the rule 2 beneficiary boost never named him before jmmurillo
claimed him for 23.1. Hurt absorbers excluded; Questionable
absorbers kept and flagged (dinged cover). Listing is not
recommending (2026-12-19): `cover_add_eligible()` gates which
absorber may drive the ADD/DROP, the FA fallback, and the
cover-already-mine suppression — any weighted volume qualifies,
zero volume only for next man up (depth-chart order <= 2, QB2
shape). Live case: Brady Russell (SEA RB depth 4, 5 snaps, 0
touches last 3) was named ADD/DROP Okonkwo if Charbonnet (Sat
2pm kickoff) was ruled out, while Emanuel Wilson, the real heir,
was rostered elsewhere; he now prints `[no offensive role — not
an add]` and the line reads bench-cover only. A Q player who played a
full role in his team's latest played week carries
`[STALE TAG? ... played W.. — tag may be stale]` (rule 2 freshness
gate) — the contingency still prints, labeled.

## Wire-board injury tags

`injury_tag()` in `bin/wire_board.py` (2026-12-20) renders
` [!STATUS]` from an entry's Sleeper `injury_status` (healthy or
missing -> empty) and every wire-board surface that names a player
uses it: ranked candidate and its DROP, cover-audit absorbers, the
mine/fallback repeats, the cover ADD/DROP, and the DROP PROTECTION
table (K/DEF roster entries now carry the injury field too). Before
this, the drop surfaces printed bare names — Pacheco's ankle was
invisible in the table Dec 18, a hurt bench player named as DROP
read as healthy depth being cut, and an Out player's volume crater
read as a role loss. Mirror of the trade board's
[!STATUS]-on-every-line rule; tag only, never a veto or rank input.

## Wire-board insurance adds (healthy starters)

`healthy_insurance()` in `bin/wire_board.py` (2026-12-22, rule 13;
Wesley 2026-12-19: pitch insurance adds even for healthy starters,
flagged): rule 12 needs a Questionable tag, so a healthy starter's
free-agent handcuff was never pitched before the injury — after it,
the opponent claims him first. For each healthy QB/RB starter
(WR/TE absences redistribute targets, no single heir), when no
eligible same-team absorber is already mine and the clear next man
up is a free agent, `=== INSURANCE ADDS ===` pitches ADD heir /
DROP priced bench (`pick_drop`, rising/insurance flags carried),
flagged `[INSURANCE ADD] ... pays only if the starter sits` with
the shared acquisition tag and kickoff — never a rank input, never
reads as a volume add. Heir floor (`insurance_heir()`):
add-eligible (rule 12 floor) AND depth-chart order <= 2 or >= 20
snaps last played (depth order alone misranks Pacheco-shape heirs,
depth 3 with a real role). QB pitches fire only in Superflex
(`SUPER_FLEX` in league `roster_positions`): in 1-QB weekend
warriors Wesley streams QB and never rosters a backup (2026-10-02),
so the first live run's Case Keenum pitch there was a trap. A drop
whose weighted volume exceeds the heir's carries `[DROP COSTS MORE
VOLUME THAN HEIR GAINS — only if the bench spot is dead]` (same
live run priced dropping CeeDee Lamb for zero-volume heirs).
Absorber ranking is shared with rule 12 via `_absorbers()` so the
two audits never name different heirs. Live Dec 22: snapusa no
pitch (healthy QB heirs rostered/not clear, RB starters Q -> rule
12); WW three RB pitches (Brooks/Ty Johnson/Emmett Johnson), QB
pitch suppressed. Stale-Q extension (2026-12-30, queued Dec 22):
a Questionable starter who played a full role in his team's latest
played week (rule 2 freshness gate, `team_played` threaded through
like rule 12) pitches like a healthy starter, row flagged
`[!Questionable — STALE TAG? ...; pre-emptive pitch, file before
fresh news reprices the heir]` — rule 12's if-ruled-out add only
fires at inactives, after the heir is repriced or claimed (Dec 29
Winston named 8:21am PT, taken 8:48am). Fresh Q (missed/limited
last played, or no played week to verify) and Doubtful stay rule 12
only, so the same heir is never double-pitched.

## Wire-board late-window optionality

`late_window_label()` / `late_window_candidates()` in
`bin/wire_board.py` (2026-12-26, rule 14; Dec 24 TeSlaa lesson):
ranked lines carried no kickoff, so a Monday slot's optionality —
start/sit decision after the Sunday slate, cover for a
Questionable Monday starter — was invisible, and the candidate
himself (TeSlaa) sat outside the printed top 25 on pure volume
while Wesley rostered him for timing at ~41% win prob. A future
Sunday >=5pm PT or Monday kickoff (nflverse `load_game_kickoffs`,
LAR->LA mapped) labels the ranked line `[LATE WINDOW — kickoff
...; decision after the Sunday slate]`, and `=== LATE-WINDOW
OPTIONS ===` surfaces up to 5 such free agents beyond the printed
top N in existing score order with the same priced ADD/DROP
(shared `_candidate_line`/`_drop_txt`, never a second pricing
path). Annotation only, never a rank input (rule 9 shape): the
value flips with matchup posture, so chat prices it. Missing or
already-passed kickoff = no label and no section entry, never
invented.

## Wire-board lineup-real tag

`lineup_label()` / `optimal_lineup()` / `lineup_pool()` in
`bin/wire_board.py` (2026-12-29, rule 15; Dec 28 Lane-vs-QB
lesson): volume rank never said whether an add would start — the
Dec 28 snapusa top was committee volume bench-only behind
Gibbs/Jacobs/Javonte/Bigsby, while the Allar claim priced against
Restrepo, the marginal starter in SUPER_FLEX, not Dak. Each
ranked/late-window line re-solves Wesley's volume-optimal lineup
exact-DP over league `roster_positions` (FLEX/SUPER_FLEX
eligibility, last-3 weighted volume with QB x0.5, hurt/IR excluded
so a past-volume Out starter never sets the bar, Questionable
kept, candidate must beat the marginal starter — a tie is
bench-only) and tags `[LINEUP: starts over <name> (value) by
last-3 volume]`, `[LINEUP: bench-only by last-3 volume; bar is
<name> (value)]`, or fills-empty-slot. Raw volume both sides:
beneficiary/motivation boosts are rank inputs, not lineup
evidence. Annotation only, never a rank input — last-3 volume is
not a projection (Douglas lesson) and bench-only can still be
the right insurance/contingency/late-window claim. Missing
`roster_positions` = no label, never invented.

## Detail Files

- `references/api_notes_history.md` — dated live cases behind each
  rule above, calibration scans, superseded behavior, and the
  golden-suite pins for each change. Open with `muse.read` when
  changing engine behavior, debugging why a board line printed, or
  checking what a rule replaced.
