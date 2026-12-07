# Wesley's own pending trade offers (open-offer registry)

Read by `bin/trade_board.py` at startup and by the Tuesday/Wednesday trade
jobs at step 1. A player with `status=pending` is ON-BLOCK: the engine will
not propose any trade involving him, and trade jobs must not either.
ON-BLOCK is per-league (gh #26): an open snapusa offer blocks the player
only on the snapusa board — never on the weekend-warriors board.

Format (pipe-delimited, one offer per line; lines starting with `#` ignored):
  player_id | player name | partner (display name) | date sent | status | league | notes

`league` is `snapusa` or `ww`. Rows with no league column (legacy) block in
both leagues — safe default, never silent.

Status values: pending | accepted | rejected | expired | withdrawn
Rule: Wesley updates this file when an offer's status changes (chat -> edit).
The pending offer's own players are still HIS until it resolves — monitors
(rosters, news, inactives) treat them as rostered; only trade PROPOSALS
are blocked.

6819 | Michael Pittman | ydai | 2026-09-20 | rejected | rejected 2026-09-22; offered Michael Pittman for Mark Andrews
8134 | Khalil Shakir | ydai | 2026-09-22 | rejected | rejected 2026-09-22; offered Khalil Shakir for Mark Andrews (counter after Pittman offer rejected same day)
7569 | Nico Collins | DrKeanWaiLee | 2026-09-23 | rejected | rejected 2026-09-24; WW 2-for-1: Collins + Chase Brown for Jahmyr Gibbs
9224 | Chase Brown | DrKeanWaiLee | 2026-09-23 | rejected | rejected 2026-09-24; WW 2-for-1: Brown + Nico Collins for Jahmyr Gibbs
9221 | Jahmyr Gibbs | DrKeanWaiLee | 2026-09-23 | rejected | rejected 2026-09-24; WW 2-for-1 target: Wesley receives Gibbs for Collins + Brown
7611 | Rhamondre Stevenson | eeeeeeeee | 2026-09-24 | rejected | rejected 2026-09-24 22:56 PT (screenshot); snapusa 1-for-1: Stevenson for Jalen Coker (straight up)
11646 | Jalen Coker | eeeeeeeee | 2026-09-24 | rejected | rejected 2026-09-24 22:56 PT (screenshot); target: Wesley receives Coker for Stevenson
7611 | Rhamondre Stevenson | alai3 | 2026-09-29 | rejected | rejected 2026-09-29; snapusa 1-for-1: Stevenson for Kirk Cousins (trade-board lead 9/29)
1166 | Kirk Cousins | alai3 | 2026-09-29 | rejected | rejected 2026-09-29; target: Wesley receives Cousins for Stevenson
2133 | Davante Adams | airconaaron | 2026-09-29 | expired | expired 2026-10-04 (Wesley confirmation); snapusa 1-for-1: Adams for Jalen Hurts (straight up, sent after MNF soft spot)
6904 | Jalen Hurts | airconaaron | 2026-09-29 | expired | expired 2026-10-04 (Wesley confirmation); target: Wesley receives Hurts for Adams
3198 | Derrick Henry | Nun4noschmuckk | 2026-10-02 | expired | expired 2026-10-04 (Wesley confirmation); snapusa counter sent Oct 2 eve: Wesley sends Henry + Adams + Concepcion, receives Jonathan Taylor + Ashton Jeanty + T.J. Hockenson
2133 | Davante Adams | Nun4noschmuckk | 2026-10-02 | expired | same deal — expired 2026-10-04
13298 | KC Concepcion | Nun4noschmuckk | 2026-10-02 | expired | same deal — expired 2026-10-04
6813 | Jonathan Taylor | Nun4noschmuckk | 2026-10-02 | expired | target: Wesley receives — expired 2026-10-04
12527 | Ashton Jeanty | Nun4noschmuckk | 2026-10-02 | expired | target: Wesley receives — expired 2026-10-04
5844 | T.J. Hockenson | Nun4noschmuckk | 2026-10-02 | expired | target: Wesley receives — expired 2026-10-04
11628 | Marvin Harrison Jr. | Nun4noschmuckk | 2026-10-28 | over | snapusa | COUNTER to Nun4 Dell offer: Wesley sends Harrison, receives Concepcion — OVER Nov 4, 2026 (Wesley confirmation, not accepted; Harrison freed)
13298 | KC Concepcion | Nun4noschmuckk | 2026-10-28 | over | snapusa | target: Wesley receives Concepcion in Harrison counter — OVER Nov 4, 2026
11834 | Devaughn Vele | Nun4noschmuckk | 2026-11-05 | over | snapusa | COUNTER #2 to Nun4 (sent 16:38 PT): Wesley sends Vele + Jeanty, receives Trevor Lawrence — 369+2818=3187 vs 6077, 47.6% in Nun4's favor; verdict was decline (buy-high/sell-low + RB hole) but Wesley sent it anyway — OVER 2026-11-11 (Wesley confirmation: no active offers; did not land Nov 5)
13286 | Jadarian Price | Nun4noschmuckk | 2026-11-05 | over | snapusa | target: Wesley receives Price in Vele counter — 369 vs 741; Nun4 countered with Jeanty ask — OVER Nov 5
12527 | Ashton Jeanty | Nun4noschmuckk | 2026-11-05 | over | snapusa | COUNTER #2 to Nun4 (sent 16:38 PT): Wesley sends Jeanty + Vele, receives Trevor Lawrence — 3187 vs 6077, 47.6% Nun4's favor; Lawrence locks 5:15pm PT Nov 5 (JAX @ BAL tonight) — OVER 2026-11-11 (Wesley confirmation: no active offers; Jeanty freed)
7523 | Trevor Lawrence | Nun4noschmuckk | 2026-11-05 | over | snapusa | target: Wesley receives Lawrence in Jeanty+Vele counter — 6077, QB4, trend +1419; locks 5:15pm PT Nov 5 — OVER 2026-11-11 (Wesley confirmation: no active offers; did not land Nov 5)
4983 | DJ Moore | alanbread | 2026-12-06 | pending | snapusa | snapusa 2-for-2: Wesley sends Moore + Adams, receives Josh Jacobs + Zach Charbonnet (~3.2% EXCELLENT, Dec 6)
2133 | Davante Adams | alanbread | 2026-12-06 | pending | snapusa | same deal — Wesley sends Adams + Moore, receives Jacobs + Charbonnet
5850 | Josh Jacobs | alanbread | 2026-12-06 | pending | snapusa | target: Wesley receives Jacobs in Moore+Adams deal
9753 | Zach Charbonnet | alanbread | 2026-12-06 | pending | snapusa | target: Wesley receives Charbonnet in Moore+Adams deal
12517 | Colston Loveland | alanbread | 2026-12-06 | pending | snapusa | snapusa 3-for-1 consolidation: Wesley sends Loveland + Shipley + Fehoko, receives Rome Odunze (14.6% FAIR, Dec 6)
11577 | Will Shipley | alanbread | 2026-12-06 | pending | snapusa | same deal — Wesley sends Shipley + Loveland + Fehoko, receives Odunze
7812 | Simi Fehoko | alanbread | 2026-12-06 | pending | snapusa | same deal — Wesley sends Fehoko + Loveland + Shipley, receives Odunze
11620 | Rome Odunze | alanbread | 2026-12-06 | pending | snapusa | target: Wesley receives Odunze in Loveland+Shipley+Fehoko consolidation
