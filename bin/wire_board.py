#!/usr/bin/env python3
"""Waiver-wire ranking board (encoded 2026-12-13, Wesley's call).

Ranking rules, from the season's waiver lessons:
  1. Volume drives rank, not points (2026-11-30: "I like volume better").
     Score = recency-weighted targets+carries over the last 3 stat weeks
     (QB: pass attempts + rush attempts). Points print, never rank — a
     TD-spike week with 3 targets must not outrank a steady 8-target role
     (the Quentin Johnston profile: 5.1 PPR/g on 3.6 targets/g).
  2. Beneficiary flag: a same-team, same-position starter ahead of the
     candidate is Out/Doubtful/IR/Questionable in Sleeper injury_status
     (2026-12-13 Johnston lesson: Harris inactive freed his targets and
     jmmurillo got him because no contingency was named before inactives).
     Flagged candidates get a rank boost; the flag names the injured
     starter so the heir relationship is auditable, never assumed.
     Freshness gate (2026-12-14, Singletary lesson): a Questionable
     tag alone does not make a beneficiary — Sleeper leaves it on
     starters who played a full role last week (Skattebo 12 touches
     W14 while Singletary collapsed 10->4, yet Singletary ranked #3
     on the x1.25 boost; Jacobs 22 touches, Watson 11, same shape).
     The boost (and the evaluating-heir multiplier) applies only
     when the starter is Out/Doubtful/IR, or Questionable AND did
     not play a full role in his team's latest played week — full
     role is touches AND snap share (2026-12-25 Barkley lesson: 13
     touches on 32% snaps W15 is a limited return, not job-back;
     tb.stale_q_full_role, shared with the trade board). A Q starter
     who missed that week (Waller, Tremble's case), exited early, or
     returned limited keeps the boost. A stale
     flag prints [BENEFICIARY STALE: ... played W.. — no
     boost] so chat can override on fresh news; it never silently
     disappears.
  3. Playoff schedule: remaining W15-17 opponents from nflverse
     games.csv via fi.load_playoff_opponents (past playoff weeks
     dropped, tb.remaining_playoff_weeks — 2026-12-28), each graded
     by DvP (rule 10).
  4. Drop cost: Wesley's lowest-volume bench player at/near the position,
     with his last-3 lines (Peterson/Bane lesson: price the drop side).
     Same-position preference is bounded (x2/3 discount = at most a
     1.5x volume premium for roster shape, 2026-12-15 Dak-on-bye
     case): a same-pos bench player whose drop score dwarfs the best
     cross-position drop is never named just to preserve shape.
  5. Acquisition timing: [FA NOW] vs [CLAIM — clears ..., burns #N]
     reusing trade_board.acquisition_path/claim_eta (drop clock + game
     lock, ADV-FF-18/20) and reset_waiver_priority — the same tags the
     trade board's G1 WIRE lines carry, never a second implementation.
  6. Candidates build from the FULL Sleeper stats feed first, then filter
     to free agents (wire-scan skill): never-rostered players included;
     the wire is never declared dry from the league feed alone.
  7. NFL team motivation (2026-12-13, Wesley: "consider strength of
     next opponent they could be tanking" — NFL teams, not fantasy
     teams). Record-based proxy from scored games in nflverse
     games.csv, never an official elimination/clinch claim:
       evaluating (max possible wins <= 9): heir/beneficiary volume
         x1.10 (tanking teams feed the replacement — Bell's 8 targets
         after Douglas exited, on 1-11 Miami), non-heir x0.95
         (veteran benching / QB downgrade risk — Cooper in Philly).
       rest-risk (wins >= 11, locked-seed proxy): x0.92 — starters
         rest late, ceiling shrinks in the fantasy playoffs.
       contending: x1.00, full volume.
     The flag prints the record it came from so chat can verify; a
     stale games feed degrades to no flag, never an invented record.
  8. Drop protection (2026-12-14, Hutchinson/Hurst lesson): Xavier
     Hutchinson (targets 3->7->10, then 16.7 pts) and Ted Hurst III
     (6->3->9, then 25.5) were dropped while their volume was
     climbing — drop evaluation priced last score, not volume trend.
     A roster player whose last-3 volume is RISING (see volume_trend
     for the exact definition) carries a raised bar, not a closed
     door (Wesley 2026-12-14: "rising volume raises the bar, doesn't
     close the door" — softened from DO-NOT-DROP exclusion the same
     day): his drop score is multiplied by TREND_MULT['rising']
     (x1.5), so a comparable flat/falling player drops first, but a
     clearly better add (or a much weaker rising player) can still
     name him, flagged [RISING VOLUME — bar raised]. Drop candidates
     rank by trend + level, never by points.
     Insurance exception (2026-12-16, Pacheco/Gibbs lesson): a bench
     player who is the fresh beneficiary (rule 2 gate) of an injured
     starter ON WESLEY'S OWN roster, and who actually absorbed the
     role (latest played volume >= 4 touches, QB-scaled), is cover
     for a live contingency — dropping him strands the starter slot
     if the starter sits, and the opponent can claim the heir (the
     Dec 13 Johnston shape, self-inflicted). He leaves the drop pool
     entirely while any other bench player exists (mirror of
     trade_board's G8 handcuff protection); if he is the whole bench
     he is still named, flagged [INSURANCE]. Dec 15-16 live case:
     Pacheco (16 touches W14) was the named DROP for the #1 add
     while Gibbs was Out — trend read flat off one played week, so
     rule 8 never saw the contingency. A backup who did not absorb
     touches, a stale Questionable starter, or a hurt backup earns
     no insurance.
     Cover already mine (2027-01-02, Brooks/Jacobs lesson): the
     absorbed-heir test above needs a fresh tag and a latest-week
     role, so Chris Brooks — added Jan 1 as Monday insurance for
     Questionable Josh Jacobs (DNP Thu/Fri, news-layer) — earned
     no insurance label (Jacobs played a full W16 role, stale-Q
     gate; Brooks 0 touches that week) and every ranked line
     named Brooks the DROP, while the rule 12 audit below said
     "cover already mine (Chris Brooks) — no add needed". The
     two surfaces must agree: the clear next man up (rule 13
     heir floor) already on Wesley's bench for his own
     Questionable/Doubtful player is insurance, stale tag or
     not — the audit still prints that contingency as live, and
     dropping the cover before inactives strands the slot the
     same way. cover_insurance below; pick_drop exclusion is
     the existing insurance path.
     Contingent bench (2026-12-23, Bigsby lesson): the same heir
     shape behind an injured starter on ANOTHER roster is not
     insurance (no slot of Wesley's strands), but he is a live
     option — Dec 23 every snapusa ADD named Tank Bigsby (5 tch
     W15, heir to Saquon Barkley [!Out], Thu kickoff) as the DROP
     with only a rising-volume flag, pricing him as dead bench
     the morning his contingency could make him a playoff starter.
     A fresh beneficiary who absorbed the role (>= 4 touches,
     QB-scaled, not hurt) carries a raised drop bar instead of
     exclusion: drop score x CONTINGENT_MULT, combined with the
     trend multiplier capped at x1.5 (rising volume and the
     contingency are the same evidence — the role absorbed because
     the starter is out — so they never stack to x2.25), flagged
     [CONTINGENT — heir to ...] on every drop surface. Still
     droppable when clearly cheapest; the flag prices what
     dropping before the starter's status resolves destroys.
  9. Consensus sentiment (2026-12-14, Wesley's call): crowd waiver
     sentiment (r/fantasyfootball threads + consensus columns) prints
     WITH the rankings as a tiebreaker and disagreement flag, NEVER
     a rank input — consensus chases last week's points, the exact
     failure mode the volume rule avoids. Input is an optional JSON
     file mapping player name -> {mentions, sources, note}; each
     ranked line prints [consensus: N mentions] or
     [consensus: absent]. Engine top-5 absent from consensus, and
     consensus names missing from the engine top-10, both carry a
     DISAGREE flag. Ranking math is untouched; missing file = the
     board exactly as before.
 10. Defense-vs-position (DvP) matchup grade (2026-12-14, Wesley:
     "analyze who is getting the most fantasy points against a
     specific team — the same strategy for streaming"). Each
     candidate's remaining W15-17 opponents print with their DvP rank
     position (#1/32 = most PPR points allowed to the position =
     best matchup; Helm vs IND / Tremble vs CIN was the live
     question). Computed from Sleeper weekly pts_ppr mapped to the
     defense faced via the nflverse schedule, last 6 stat weeks,
     recency-weighted (0.5 oldest -> 1.0 newest), points allowed
     per game. Tiebreaker only: the first remaining week's rank
     scales score by
     dvp_multiplier, bounded +-5% (rank 1 x1.05, rank 32 x0.95) —
     volume trend stays primary and DvP alone never reorders
     across a >~10% volume gap. Missing schedule/stats degrade to
     no grade, x1.0, never an invented rank.
 11. Efficiency gap (2026-12-14, Wesley approved after the Sutton
     question): real volume with no production is information, not
     bad luck. Backtest (Weeks 2-11 rolling 3-week windows, >=15
     touches, WR/TE/RB): pts_ppr/touch <0.7 with stable snaps ->
     next-3wk 9.6 mean / 8.0 median ppg (n=77) vs normal 0.9-1.4
     -> 10.7/10.1 (n=184); high-efficiency spike >1.8 -> 10.8/10.1
     (spikes hold, no bonus). Sutton live: 0.49 pts/tch (14 tgt,
     6.9 pts, snaps 50/39/46). A candidate under 0.7 pts/touch on
     >=12 touches whose snaps are not rising carries a bounded
     discount (x0.92 floor, scaling with gap severity) and prints
     [EFFICIENCY GAP]; rising snaps exempt (Kaytron Allen 0.48 but
     snaps 14->32, role expanding — the inefficiency is a small
     role growing, not a featured role failing). QBs excluded
     (attempt efficiency is a different scale). Volume stays
     primary; no high-efficiency bonus.
 12. Questionable-cover audit (2026-12-18, Dec 13 Johnston rule):
     for every Questionable/Doubtful player on Wesley's roster
     (starter or bench cover), name the same-team/same-position
     absorbers BEFORE inactives, with live status (mine / FA with
     acquisition tag / rostered elsewhere), kickoff deadline, and
     the exact ADD/DROP if the top FA absorber is needed. The
     beneficiary boost (rule 2) only fires for heirs BEHIND an
     injured starter — Harris/Johnston was ahead in search_rank,
     so no surface named Johnston until jmmurillo had him (23.1).
     Absorbers rank by latest played snaps, then weighted volume
     (Dec 17 Jacobs lesson: Brooks 32 snaps is RB2, Kaleb Johnson
     2 snaps is RB3 — volume alone names the wrong heir), hurt
     absorbers excluded, a Q tag on a player who played a full
     role last week prints as possibly stale (rule 2 gate).
 13. Insurance adds for healthy starters (2026-12-19, Wesley's
     call: pitch them even for healthy starters, flagged): rule 12
     only fires on Questionable/Doubtful, so a healthy QB/RB
     starter's free-agent handcuff was never pitched before the
     injury — and after it, the opponent claims him first (Dec 13
     shape). For each healthy QB/RB starter (WR/TE targets
     redistribute, no single heir), if no eligible same-team
     absorber is already mine and the clear next man up (depth
     <=2, or >=20 snaps last played — depth order alone misranks
     Pacheco-shape heirs) is a free agent, pitch ADD heir / DROP
     priced bench, flagged [INSURANCE ADD] so it never reads as a
     volume add: it pays only if the starter sits. Stale-Q starters
     count as healthy here (2026-12-30, queued Dec 22): a
     Questionable tag on a starter who played a full role in his
     team's latest played week (rule 2 freshness gate) is not a
     live contingency — rule 12's if-ruled-out line waits for
     inactives, by which time fresh news has repriced the heir or
     an opponent has claimed him (Dec 29 Winston shape: named
     8:21am, taken 8:48am). The pitch prints flagged stale-tag,
     pre-emptive: file before the news, or consciously wait. A
     fresh Q (missed/limited last played) stays rule 12 only —
     its heir is already pitched as the if-ruled-out add, and a
     second pitch would double-name the same move.
 14. Late-window optionality (2026-12-26, Dec 24 TeSlaa lesson):
     Wesley picked Isaac TeSlaa over a higher-volume Sunday option
     for Monday-night optionality — cover for a Questionable
     Monday starter and a start/sit decision after the Sunday
     slate, at ~41% win prob — while the board ranked pure volume,
     printed no kickoff on ranked lines, and TeSlaa sat outside
     the printed top 25, so the timing value was invisible. Ranked
     lines now carry [LATE WINDOW — kickoff Sun/Mon ...] when the
     kickoff is Sunday >=5pm PT or Monday, and a LATE-WINDOW
     OPTIONS section surfaces the best such free agents beyond
     the printed top N (score order, ADD/DROP priced). Annotation
     only, never a rank input (rule 9 shape): the value is
     posture-dependent — underdog variance, late-inactive cover,
     or nothing when the matchup is decided — so chat prices it.
     Missing/past kickoff = no label, never invented.
 15. Lineup-real tag (2026-12-29, Dec 28 Lane-vs-QB lesson): volume
     rank alone does not say whether an add would ever start — the
     Dec 28 board's top names were committee volume bench-only
     behind Gibbs/Jacobs/Javonte/Bigsby, while the claim that
     mattered (Allar) priced against the marginal starter displaced
     (Restrepo in SUPER_FLEX), not the slot incumbent. Each ranked
     line re-solves Wesley's volume-optimal lineup (league
     roster_positions, last-3 weighted volume, QB scaled, hurt/IR
     excluded) with the candidate added and tags [LINEUP: starts
     over <marginal starter>] or [LINEUP: bench-only; bar is
     <name>]. Annotation only, never a rank input: last-3 volume
     is not a projection (Douglas lesson), and bench-only can
     still be the right claim for insurance/contingency/late
     window — the tag prices the start, chat prices the rest.

Usage:
  wire_board.py [--league <id>] [--me <user_id>] [--top N]
                [--consensus <path>]
Defaults: snapusa 1320161122837368832 / Wesley 1264143735290081280;
consensus defaults to the goal workspace hidden_files/consensus.json
when present.
"""
import argparse, csv, gzip, json, os, sys, time, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fantasy_insights as fi
import trade_board as tb

SLEEPER = "https://api.sleeper.app/v1"
POSITIONS = ("QB", "RB", "WR", "TE")
HURT = tb.HURT  # Out/IR/Doubtful/Suspended: never suggest adding
BENEFICIARY_STATUSES = ("Out", "Doubtful", "IR", "Questionable")
VOLUME_WEIGHTS = (0.5, 0.75, 1.0)  # oldest -> newest of last 3 weeks
BENEFICIARY_BOOST = 1.25
# Freshness gate (rule 2): a Questionable starter who played a full
# role in his team's latest played week has his role back — the tag
# is stale and his backup gets no beneficiary boost. Full role =
# this many touches AND >=40% snaps (or >=65% snaps alone), via
# tb.stale_q_full_role (2026-12-25 Barkley 13 tch/32% lesson). QB
# attempt volume scales by POS_SCALE (threshold 12 attempts).
BENEFICIARY_STALE_TOUCHES = 6
# NFL motivation proxy (rule 7): thresholds on the record through the
# last scored game in the feed. 17-game season; max wins = W + games
# left. <=9 max wins cannot reach the usual 10-win playoff cutoff.
EVALUATING_MAX_WINS = 9
REST_RISK_WINS = 11
MOTIVATION_MULT = {"evaluating-heir": 1.10, "evaluating": 0.95,
                   "rest-risk": 0.92, "contending": 1.0}
# Cross-position scale: a QB's 30 pass attempts are not 30 RB touches.
# Without this, stale backup QBs (Mariota/Mac Jones, zero W14 volume)
# outranked every RB/WR on the first live run (2026-12-13).
POS_SCALE = {"QB": 0.5, "RB": 1.0, "WR": 1.0, "TE": 1.0}
# Sleeper vs nflverse team abbrevs (LAR printed phantom W15-17 BYEs).
NFLVERSE_TEAM = {"LAR": "LA"}
# Consensus sentiment (rule 9): annotation only, never rank input.
DEFAULT_CONSENSUS = os.path.expanduser(
    "~/workspace/goals/fantasy-football-2026-season-monitoring/"
    "hidden_files/consensus.json")
CONSENSUS_ENGINE_TOP = 5   # engine top-N absent from crowd = DISAGREE
CONSENSUS_CROWD_TOP = 10   # crowd name outside engine top-N = DISAGREE
# Defense-vs-position (rule 10): last 6 stat weeks, recency-weighted
# oldest -> newest; first remaining playoff week's rank adjusts
# score by at most +-5% (past weeks dropped, 2026-12-28).
DVP_WEEKS = 6
DVP_WEIGHTS = (0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
DVP_MAX_ADJ = 0.05
# Efficiency gap (rule 11): pts_ppr/touch over the last-3 window.
# Below EFF_GAP_THRESHOLD on >= EFF_MIN_TOUCHES with snaps not
# rising -> discount scaling with severity, floored at
# 1-EFF_MAX_DISCOUNT (Sutton 0.49 -> x0.958, Shipley 0.43 ->
# x0.946, Kaleb Johnson 0.36 -> x0.932). Snap rise of
# EFF_SNAP_RISE+ (latest played vs first played) exempts:
# Allen 14->32 is a role expanding into its volume.
EFF_GAP_THRESHOLD = 0.7
EFF_MIN_TOUCHES = 12
EFF_MAX_DISCOUNT = 0.08
EFF_DISCOUNT_SLOPE = 0.2
EFF_SNAP_RISE = 10


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "muse-agent"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def week_volume(stat, pos):
    """Touches that predict next week's role: targets+carries (QB:
    pass attempts + rush attempts). Missing fields read 0."""
    stat = stat or {}
    if pos == "QB":
        return (stat.get("pass_att") or 0) + (stat.get("rush_att") or 0)
    return (stat.get("rec_tgt") or 0) + (stat.get("rush_att") or 0)


def weighted_volume(volumes):
    """Recency-weighted volume over up to 3 weeks, oldest first.
    Shorter histories align to the newest weights."""
    vols = list(volumes)[-3:]
    weights = VOLUME_WEIGHTS[-len(vols):] if vols else ()
    return sum(v * w for v, w in zip(vols, weights))


def beneficiary_detail(pid, players):
    """{'label', 'starter_id', 'status', 'team'} for an injured
    same-team/same-position starter ahead of pid, or None. "Ahead" =
    better (lower) Sleeper search_rank, or depth_chart_order 1 when
    present. Sleeper injury_status can be stale; the flag names the
    starter so chat verifies before acting, and beneficiary_freshness
    gates the boost on whether he actually missed time."""
    me = players.get(str(pid)) or {}
    team, pos = me.get("team"), me.get("position")
    if not team or pos not in POSITIONS:
        return None
    my_rank = me.get("search_rank") or 9999
    best = None
    for oid, o in players.items():
        if str(oid) == str(pid):
            continue
        if o.get("team") != team or o.get("position") != pos:
            continue
        if (o.get("injury_status") or "") not in BENEFICIARY_STATUSES:
            continue
        ahead = (o.get("depth_chart_order") == 1
                 or (o.get("search_rank") or 9999) < my_rank)
        if not ahead:
            continue
        rank = o.get("search_rank") or 9999
        if best is None or rank < best[0]:
            best = (rank, o, oid)
    if best is None:
        return None
    o = best[1]
    return {"label": f"{o.get('full_name')} [!{o.get('injury_status')}]",
            "starter_id": str(best[2]),
            "status": o.get("injury_status") or "",
            "team": o.get("team")}


def beneficiary_of(pid, players):
    """Label of the injured starter ahead of pid, or None (compat
    wrapper over beneficiary_detail)."""
    detail = beneficiary_detail(pid, players)
    return detail["label"] if detail else None


def beneficiary_freshness(detail, weekly_stats, pos, team_played=None):
    """(fresh, stale_note) for a beneficiary_detail (rule 2 gate).

    Out/Doubtful/IR is a declared absence: always fresh. Questionable
    is fresh only if the starter did NOT play a full role in his
    team's latest played week in the window: missed it entirely
    (Waller/Tremble), exited early, or returned limited (Barkley
    13 tch on 32% snaps W15) keeps the boost; a full role
    (tb.stale_q_full_role: >= BENEFICIARY_STALE_TOUCHES QB-scaled
    AND >=40% snaps, or >=65% snaps alone; Skattebo 12 touches W14)
    means the tag is stale — no boost, and stale_note names the
    evidence so chat can override on fresh news. team_played: set of
    weeks the starter's team actually played (a Monday-night team
    whose latest week hasn't kicked off must not read as "starter
    missed it" off the prior week either — the latest PLAYED week
    decides). None = every week in weekly_stats counts as played.
    No played week in window -> unverified, fresh (never invented)."""
    if not detail:
        return False, None
    if detail.get("status") != "Questionable":
        return True, None
    weeks = sorted(weekly_stats or {})
    if team_played is not None:
        weeks = [w for w in weeks if w in team_played]
    if not weeks:
        return True, None
    wk = weeks[-1]
    stat = (weekly_stats.get(wk) or {}).get(detail["starter_id"]) or {}
    if not stat.get("gp"):
        return True, None
    touches = week_volume(stat, pos)
    threshold = BENEFICIARY_STALE_TOUCHES / POS_SCALE.get(pos, 1.0)
    # Full role = touches AND snap share (2026-12-25 Barkley lesson:
    # 13 tch on 32% snaps is a limited return, not job-back; shared
    # tb.stale_q_full_role so wire/trade surfaces never disagree).
    # Sleeper carries tm_off_snp; missing snap data -> touches alone.
    off_snp, tm_snp = stat.get("off_snp"), stat.get("tm_off_snp")
    share = (off_snp / tm_snp) if off_snp and tm_snp else None
    if not tb.stale_q_full_role(touches, share, threshold):
        return True, None
    snap_note = f", {share:.0%} snaps" if share else ""
    note = (f"{detail['label']} played W{wk} "
            f"({touches:g} tch{snap_note}) — no boost")
    return False, note


def motivation_of(record, beneficiary):
    """(flag, multiplier) from a (W, L, T) record + heir status.
    Record proxy only — never an official elimination/clinch claim.
    None record (feed missing/stale) -> no flag, x1.0."""
    if not record:
        return None, 1.0
    wins, losses, ties = record
    max_wins = wins + (17 - wins - losses - ties)
    if wins >= REST_RISK_WINS:
        flag = "rest-risk"
    elif max_wins <= EVALUATING_MAX_WINS:
        flag = "evaluating-heir" if beneficiary else "evaluating"
    else:
        flag = "contending"
    return flag, MOTIVATION_MULT[flag]


def load_team_records(games_gz, season="2026"):
    """{team: (W, L, T)} from scored regular-season rows in nflverse
    games.csv. Unscored (future) rows are skipped, so the record runs
    through the last scored game in the feed — which can lag the
    current week. Raises on an unreadable file; caller degrades."""
    records = {}
    opener = gzip.open if str(games_gz).endswith(".gz") else open
    with opener(games_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            if (r.get("game_type") or r.get("season_type")) != "REG":
                continue
            if str(r.get("season") or "") != str(season):
                continue
            try:
                away_score = int(r["away_score"])
                home_score = int(r["home_score"])
            except (KeyError, TypeError, ValueError):
                continue  # unscored/future game
            for team, own, opp in ((r.get("away_team"), away_score,
                                    home_score),
                                   (r.get("home_team"), home_score,
                                    away_score)):
                if not team:
                    continue
                w, l, t = records.get(team, (0, 0, 0))
                if own > opp:
                    w += 1
                elif own < opp:
                    l += 1
                else:
                    t += 1
                records[team] = (w, l, t)
    return records


def compute_dvp(weekly_stats, players, opp_map):
    """Defense-vs-position points allowed per game, rule 10.

    weekly_stats: {week: {pid: Sleeper stat dict}}; players: Sleeper
    players DB; opp_map: {(team, week): opponent} in nflverse abbrevs
    (player teams mapped via NFLVERSE_TEAM). For each of the last
    DVP_WEEKS weeks present, every gp player's pts_ppr is credited to
    the defense his team faced that week; the total is recency-
    weighted (DVP_WEIGHTS oldest -> newest) over weighted games.
    A defense-week counts as a game only when the opponent team has
    a gp player in that week's feed — a Monday-night defense whose
    game hasn't kicked off, or a bye, never dilutes the average with
    a phantom zero. Player team/position come from the current
    players DB (a mid-window trade credits his old points to his new
    team's schedule — acceptable noise at tiebreaker weight).
    Returns {(defense, pos): allowed_per_game}; empty inputs -> {}.
    """
    weeks = sorted(weekly_stats or {})[-DVP_WEEKS:]
    weights = DVP_WEIGHTS[-len(weeks):] if weeks else ()
    allowed, games = {}, {}
    for wk, weight in zip(weeks, weights):
        stats = weekly_stats.get(wk) or {}
        # Teams that actually played (have a gp player) this week.
        played = set()
        for pid, s in stats.items():
            if not (s or {}).get("gp"):
                continue
            team = (players.get(str(pid)) or {}).get("team")
            if team:
                played.add(NFLVERSE_TEAM.get(team, team))
        for (team, w), opp in (opp_map or {}).items():
            if w != wk or team not in played:
                continue
            for pos in POSITIONS:
                games[(opp, pos)] = games.get((opp, pos), 0.0) + weight
        for pid, s in stats.items():
            s = s or {}
            if not s.get("gp"):
                continue
            p = players.get(str(pid)) or {}
            pos, team = p.get("position"), p.get("team")
            if pos not in POSITIONS or not team:
                continue
            defense = (opp_map or {}).get(
                (NFLVERSE_TEAM.get(team, team), wk))
            if not defense:
                continue
            key = (defense, pos)
            allowed[key] = (allowed.get(key, 0.0)
                            + weight * (s.get("pts_ppr") or 0))
    return {k: allowed.get(k, 0.0) / g
            for k, g in games.items() if g > 0}


def dvp_ranks(allowed):
    """{(defense, pos): (rank, n)} from compute_dvp output. Rank 1 =
    most points allowed to the position = best matchup (streaming
    convention). Ties break by defense abbrev for determinism."""
    by_pos = {}
    for (defense, pos), v in (allowed or {}).items():
        by_pos.setdefault(pos, []).append((v, defense))
    out = {}
    for pos, lst in by_pos.items():
        ordered = sorted(lst, key=lambda x: (-x[0], x[1]))
        for i, (_, defense) in enumerate(ordered, 1):
            out[(defense, pos)] = (i, len(ordered))
    return out


def dvp_multiplier(rank, n):
    """Tiebreaker adjustment from a DvP rank: linear in rank,
    bounded +-DVP_MAX_ADJ (rank 1 of 32 -> x1.05, rank 32 -> x0.95,
    middle -> ~x1.0). Missing/degenerate rank -> x1.0. Two
    candidates can swap on DvP alone only inside a ~10% score gap,
    so volume trend stays primary (rule 10)."""
    if not rank or not n or n < 2:
        return 1.0
    frac = (n + 1 - 2 * rank) / (n - 1)  # +1 best, -1 worst
    return 1.0 + DVP_MAX_ADJ * max(-1.0, min(1.0, frac))


def annotate_dvp(candidates, playoff_opps, ranks):
    """Attach dvp_mult + dvp_grades to candidates in place.
    playoff_opps: {team: [(week, opp_or_None)]} (nflverse abbrevs);
    ranks: dvp_ranks output. dvp_grades = [(week, opp, rank, n)]
    with rank/n None when ungraded (bye or missing data). The
    multiplier keys off the FIRST listed week (the first remaining
    playoff week — callers pass remaining weeks only, so a played
    W15 never prices a Week 17 claim); no grade -> x1.0."""
    for c in candidates:
        team = NFLVERSE_TEAM.get(c.get("team"), c.get("team"))
        grades = []
        for wk, opp in sorted((playoff_opps or {}).get(team) or []):
            rank, n = (ranks or {}).get((opp, c.get("pos")),
                                        (None, None)) if opp \
                else (None, None)
            grades.append((wk, opp, rank, n))
        c["dvp_grades"] = grades
        c["dvp_mult"] = (dvp_multiplier(grades[0][2], grades[0][3])
                         if grades else 1.0)
    return candidates


def fmt_dvp_sched(c):
    """' W16-17: W16 vs IND (TE DvP #28/32), ...' from dvp_grades —
    label spans the graded (remaining) weeks only. Bye prints BYE;
    ungraded opponent prints bare; no grades -> ''."""
    grades = c.get("dvp_grades") or []
    if not grades:
        return ""
    parts = []
    for wk, opp, rank, n in grades:
        if not opp:
            parts.append(f"W{wk} BYE")
        elif rank:
            parts.append(f"W{wk} vs {opp} ({c.get('pos')} DvP "
                         f"#{rank}/{n})")
        else:
            parts.append(f"W{wk} vs {opp}")
    lbl = (f"W{grades[0][0]}-{grades[-1][0]}" if len(grades) > 1
           else f"W{grades[0][0]}")
    return f" {lbl}: " + ", ".join(parts)


def efficiency_detail(pos, lines, snaps):
    """Rule 11: {'pts_per_touch', 'touches', 'mult', 'state'} over
    the last-3 window. lines = build_lines output [(wk, pts, vol)];
    snaps = off_snp per PLAYED week, oldest first (missing/None
    entries dropped). States: 'gap' (discounted), 'exempt' (low
    efficiency but snaps rising — role expanding, Allen case),
    'ok', 'small' (< EFF_MIN_TOUCHES, no verdict), 'qb' (excluded,
    different scale). No bonus above the threshold: the backtest
    says efficiency spikes hold at normal, not above it."""
    touches = sum(vol for _, _, vol in lines or [])
    pts = sum(p for _, p, _ in lines or [])
    ppt = pts / touches if touches else None
    if pos == "QB":
        return {"pts_per_touch": None, "touches": touches,
                "mult": 1.0, "state": "qb"}
    if ppt is None or touches < EFF_MIN_TOUCHES:
        return {"pts_per_touch": ppt, "touches": touches,
                "mult": 1.0, "state": "small"}
    if ppt >= EFF_GAP_THRESHOLD:
        return {"pts_per_touch": ppt, "touches": touches,
                "mult": 1.0, "state": "ok"}
    played_snaps = [s for s in (snaps or []) if s is not None]
    if (len(played_snaps) >= 2
            and played_snaps[-1] - played_snaps[0] >= EFF_SNAP_RISE):
        return {"pts_per_touch": ppt, "touches": touches,
                "mult": 1.0, "state": "exempt"}
    discount = min(EFF_MAX_DISCOUNT,
                   EFF_DISCOUNT_SLOPE * (EFF_GAP_THRESHOLD - ppt))
    return {"pts_per_touch": ppt, "touches": touches,
            "mult": 1.0 - discount, "state": "gap"}


def annotate_efficiency(candidates):
    """Attach eff_mult + eff_detail to candidates in place from
    their 'lines' + 'snaps' + 'pos' (rule 11). Missing lines/snaps
    degrade to no discount, never an invented verdict."""
    for c in candidates:
        detail = efficiency_detail(c.get("pos"), c.get("lines"),
                                   c.get("snaps"))
        c["eff_detail"] = detail
        c["eff_mult"] = detail["mult"]
    return candidates


def fmt_efficiency(c):
    """[EFFICIENCY GAP: 0.49 pts/tch x0.96] on discounted lines,
    [low eff 0.48 pts/tch, snaps rising — no discount] on exempt
    ones, plain [1.13 pts/tch] annotation otherwise (non-QB with
    touches). Unannotated candidate -> empty string."""
    detail = c.get("eff_detail")
    if not detail or detail["pts_per_touch"] is None:
        return ""
    ppt = detail["pts_per_touch"]
    if detail["state"] == "gap":
        return (f" [EFFICIENCY GAP: {ppt:.2f} pts/tch "
                f"x{detail['mult']:.2f}]")
    if detail["state"] == "exempt":
        return (f" [low eff {ppt:.2f} pts/tch, snaps rising "
                f"— no discount]")
    return f" [{ppt:.2f} pts/tch]"


def rank_candidates(candidates):
    """candidates: dicts with weighted_volume + beneficiary (name/None).
    Score = weighted volume, xBENEFICIARY_BOOST when flagged, x the
    NFL-motivation multiplier when present, x the DvP tiebreaker
    multiplier (rule 10, +-5%) when present, x the efficiency-gap
    discount (rule 11, x0.92..1.0) when present. Points enter only
    through that bounded discount, never as rank. Returns sorted
    desc with 'score' attached."""
    for c in candidates:
        c["score"] = (c["weighted_volume"]
                      * POS_SCALE.get(c.get("pos"), 1.0)
                      * (BENEFICIARY_BOOST if c.get("beneficiary")
                         else 1.0)
                      * c.get("motivation_mult", 1.0)
                      * c.get("dvp_mult", 1.0)
                      * c.get("eff_mult", 1.0))
    return sorted(candidates, key=lambda c: -c["score"])


def _consensus_key(name):
    return " ".join(str(name or "").strip().lower().split())


def load_consensus(path):
    """Consensus-sentiment map {player name: {mentions, sources,
    note}} from JSON, keyed by normalized name. Missing/unreadable/
    malformed file -> None (board renders exactly as before rule 9).
    Entries with mentions <= 0 are kept: an explicit zero is the
    crowd-absent record (Bell/Savion/Abdullah, 2026-12-13), and it
    must read absent, not unknown."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path) as fh:
            raw = json.load(fh)
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    out = {}
    for name, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        try:
            mentions = int(entry.get("mentions") or 0)
        except (TypeError, ValueError):
            mentions = 0
        out[_consensus_key(name)] = {
            "name": name, "mentions": mentions,
            "sources": entry.get("sources") or [],
            "note": entry.get("note") or "",
        }
    return out


def annotate_consensus(ranked, consensus):
    """Attach consensus annotation to ranked candidates IN PLACE,
    order and scores untouched (rule 9: sentiment is a tiebreaker /
    disagreement flag, never a rank input). Each candidate gains
    'consensus' (entry dict or None) and 'consensus_disagree'
    (engine top-5 the crowd hasn't priced). Returns the crowd-only
    disagreement list: consensus names with mentions > 0 missing
    from the engine top-10, most-mentioned first — the crowd
    chasing a spike the volume board doesn't see, or a role change
    the stats feed hasn't caught. consensus None -> no annotation,
    empty list (pre-rule-9 behavior)."""
    if consensus is None:
        return []
    for i, c in enumerate(ranked, 1):
        entry = consensus.get(_consensus_key(c.get("name")))
        present = bool(entry and entry["mentions"] > 0)
        c["consensus"] = entry if present else None
        c["consensus_disagree"] = i <= CONSENSUS_ENGINE_TOP and not present
    engine_top = {_consensus_key(c.get("name"))
                  for c in ranked[:CONSENSUS_CROWD_TOP]}
    crowd_only = [e for key, e in consensus.items()
                  if e["mentions"] > 0 and key not in engine_top]
    return sorted(crowd_only, key=lambda e: -e["mentions"])


def fmt_consensus(c):
    """[consensus: N mentions] / [consensus: absent], plus the
    DISAGREE flag on an engine top-5 name the crowd hasn't priced.
    Unannotated candidate (no consensus file) -> empty string."""
    if "consensus" not in c:
        return ""
    entry = c.get("consensus")
    if entry:
        txt = f" [consensus: {entry['mentions']} mentions]"
    else:
        txt = " [consensus: absent]"
    if c.get("consensus_disagree"):
        txt += " [DISAGREE: engine top-5, crowd absent]"
    return txt


# Drop protection (rule 8): rising-volume thresholds. Latest week must
# be a real role (>=4 touches) and the jump a real jump (>=2), so
# 0->0->1 noise never protects anyone. QB attempt volume scales by
# POS_SCALE, so thresholds divide by the scale (QB: >=8 att, jump >=4).
RISING_MIN_LATEST = 4
RISING_MIN_JUMP = 2
# Drop ranking: trend-adjusted volume, lowest drops first. A falling
# role is worth less than its weighted volume says; a rising one more.
# The rising x1.5 IS the raised bar (2026-12-14 softening): penalty,
# not exclusion — a rising player whose penalized score is still the
# bench's lowest remains the suggested drop.
TREND_MULT = {"falling": 0.7, "flat": 1.0, "rising": 1.5}
# Same-position preference in pick_drop: dropping the add's position
# keeps roster shape, so same-pos scores discount x2/3 — roster shape
# is worth at most a 1.5x volume premium, never more (2026-12-15,
# Dak-on-bye case: the old x0.45 discount, a 2.2x premium, named Dak
# Prescott — bench only because of his W14 bye lineup — as the DROP
# for a Mariota QB add over a far cheaper cross-position drop; shape
# must yield when the same-pos drop score dwarfs the cross-pos one).
# The bound also makes the rising-volume bar exact: a rising same-pos
# player nets x1.5 * x2/3 = x1.0, so shape preference never cancels
# drop protection — he drops only on raw volume.
SAME_POS_DISCOUNT = 2 / 3
# Insurance (rule 8 exception): the backup must have actually taken
# the role in his latest played week — same real-role floor as the
# rising bar, QB attempt volume scaled by POS_SCALE.
INSURANCE_MIN_LATEST = 4
# Contingent bench (rule 8, 2026-12-23): heir to an injured starter
# on another roster — raised bar, not exclusion (no slot of
# Wesley's strands). Same x1.5 as rising, and the two combine
# capped at x1.5 in _drop_score: the rising volume IS the absorbed
# contingency, one piece of evidence, never x2.25. The cap also
# keeps the same-position bound exact (x1.5 * x2/3 = x1.0).
CONTINGENT_MULT = 1.5


def volume_trend(volumes, pos=None):
    """'rising' / 'falling' / 'flat' over the last up-to-3 weekly
    volumes, oldest first. Rising (bar raised) is defined exactly:
    latest > prior week AND latest > first week of the window (the
    3-week trend is positive, not just a one-week blip back to par)
    AND latest >= RISING_MIN_LATEST touches AND latest-prior >=
    RISING_MIN_JUMP. Hutchinson 3->7->10 and Hurst 6->3->9 both
    qualify; 0->0->1 and 8->3->8 do not. Falling mirrors the
    direction tests plus the jump threshold (30->28 QB attempts is
    noise, not a shrinking role). Fewer than 2 weeks: flat."""
    vols = [v or 0 for v in list(volumes)[-3:]]
    if len(vols) < 2:
        return "flat"
    scale = POS_SCALE.get(pos, 1.0)
    latest, prior, first = vols[-1], vols[-2], vols[0]
    if (latest > prior and latest > first
            and latest >= RISING_MIN_LATEST / scale
            and latest - prior >= RISING_MIN_JUMP / scale):
        return "rising"
    if (latest < prior and latest < first
            and prior - latest >= RISING_MIN_JUMP / scale):
        return "falling"
    return "flat"


def annotate_drop_protection(entry):
    """Attach volumes/trend/protected to a roster entry dict with
    'lines' (build_lines output) + 'pos'. Protected = rising volume
    (bar raised via TREND_MULT, not excluded from drops).
    Trend reads PLAYED weeks only when 'played_volumes' is present:
    a bye/inactive week is absent from the stats feed, and a bye zero
    is not falling volume (Javonte/Dak W14 bye read 32->17->0 /
    30->28->0 before this). Returns the entry."""
    volumes = entry.get("played_volumes")
    if volumes is None:
        volumes = [vol for _, _, vol in entry.get("lines") or []]
    entry["volumes"] = volumes
    entry["trend"] = volume_trend(volumes, entry.get("pos"))
    entry["protected"] = entry["trend"] == "rising"
    return entry


def _absorbed_heir_detail(entry, players, weekly_stats,
                          team_played=None):
    """beneficiary_detail for a bench entry who actually absorbed
    the injured starter's role, or None: fresh beneficiary (rule 2
    freshness gate — a stale Questionable starter earns nothing),
    latest played volume >= INSURANCE_MIN_LATEST touches
    (QB-scaled), and the backup himself not hurt (a hurt cover
    covers nothing). Shared by insurance_label (starter mine:
    exclusion) and contingent_label (starter elsewhere: raised
    bar) so the two can never disagree on who an heir is. Entry
    needs pid/pos/volumes (annotate_drop_protection output)."""
    if (entry.get("injury") or "") in HURT:
        return None
    detail = beneficiary_detail(entry.get("pid"), players)
    if not detail:
        return None
    fresh, _note = beneficiary_freshness(
        detail, weekly_stats, entry.get("pos"),
        team_played=team_played)
    if not fresh:
        return None
    volumes = entry.get("volumes") or []
    latest = volumes[-1] if volumes else 0
    threshold = (INSURANCE_MIN_LATEST
                 / POS_SCALE.get(entry.get("pos"), 1.0))
    if latest < threshold:
        return None
    return detail


def insurance_label(entry, players, my_ids, weekly_stats,
                    team_played=None):
    """Label of Wesley's own injured starter this bench entry covers,
    or None (rule 8 insurance exception): an absorbed heir (see
    _absorbed_heir_detail) whose injured starter is on Wesley's
    roster (my_ids). Dropping him strands that starter slot."""
    detail = _absorbed_heir_detail(entry, players, weekly_stats,
                                   team_played=team_played)
    if not detail or detail["starter_id"] not in my_ids:
        return None
    return detail["label"]


def contingent_label(entry, players, my_ids, weekly_stats,
                     team_played=None):
    """Label of the injured starter on ANOTHER roster this bench
    entry is heir to, or None (rule 8 contingent bench,
    2026-12-23 Bigsby lesson): an absorbed heir whose starter is
    not Wesley's. No slot strands if he is dropped, so he stays
    droppable — but his bench value is an option on that starter's
    status, which last-3 volume alone prices as dead weight
    (Bigsby 2->5 was the named DROP for every Dec 23 snapusa ADD
    the morning Barkley [!Out] could make him a Thu starter).
    _drop_score raises his bar xCONTINGENT_MULT (capped with the
    trend multiplier) and every drop surface flags him."""
    detail = _absorbed_heir_detail(entry, players, weekly_stats,
                                   team_played=team_played)
    if not detail or detail["starter_id"] in my_ids:
        return None
    return detail["label"]


def fmt_contingent(entry):
    """' [CONTINGENT — heir to <starter>; bar raised, value tied
    to his status]' for a contingent bench entry, else ''. Every
    surface that names a DROP carries it (ranked lines, cover
    ADD/DROP, insurance ADD/DROP, DROP PROTECTION table), mirror
    of the rising-volume flag."""
    label = (entry or {}).get("contingent")
    if not label:
        return ""
    return (f" [CONTINGENT — heir to {label}; bar raised, "
            f"value tied to his status]")


# Questionable-cover audit (rule 12): Wesley's own Q/Doubtful
# players, starter or bench — a bench-cover inactive kills the
# auto-sub slot the same way a starter inactive kills the lineup.
COVER_STATUSES = ("Questionable", "Doubtful")
COVER_TOP = 3  # absorbers named per questionable player


def cover_add_eligible(absorber):
    """True when an absorber has a real offensive role worth an
    ADD (or worth counting as cover already mine). Any weighted
    volume qualifies; zero volume qualifies only for the next man
    up (depth-chart order <= 2 — a QB2/RB2 with no snaps yet still
    inherits the job). A zero-volume depth-3+ body is special
    teams / blocking only: 2026-12-19 the audit named Brady
    Russell (SEA RB depth 4, 5 snaps, 0 touches last 3) as the
    ADD/DROP if Charbonnet was ruled out, while the real heir
    (Emanuel Wilson) was rostered elsewhere — bench cover was
    the honest answer, not a zero-touch fullback."""
    if (absorber.get("weighted_volume") or 0) > 0:
        return True
    depth = absorber.get("depth")
    return depth is not None and depth <= 2


def _absorbers(entry, players, weekly_stats, rostered, my_ids):
    """Same-team/same-position absorbers for a roster entry, ranked
    latest played snaps, then weighted volume, then depth order
    (rule 12 ranking; shared by the rule 13 insurance pitch so the
    two audits can never name different heirs). Hurt absorbers
    excluded; Questionable kept, flagged by injury field. Signal
    floor: snaps, volume, or a depth-chart slot."""
    pos, team = entry.get("pos"), entry.get("team")
    absorbers = []
    for pid, p in (players or {}).items():
        pid = str(pid)
        if pid == str(entry.get("pid")):
            continue
        if p.get("team") != team or p.get("position") != pos:
            continue
        if (p.get("injury_status") or "") in HURT:
            continue
        lines = build_lines(pid, weekly_stats, pos)
        wv = weighted_volume([vol for _, _, vol in lines])
        snaps = None
        for wk in sorted(weekly_stats or {}, reverse=True):
            st = (weekly_stats[wk] or {}).get(pid) or {}
            if st.get("gp"):
                snaps = st.get("off_snp") or 0
                break
        depth = p.get("depth_chart_order")
        if not snaps and wv <= 0 and not depth:
            continue  # no role signal at all
        absorber = {
            "pid": pid, "name": p.get("full_name") or pid,
            "pos": pos, "team": team,
            "injury": p.get("injury_status") or "",
            "status": ("mine" if pid in my_ids else
                       "rostered" if pid in rostered else "fa"),
            "snaps": snaps, "weighted_volume": wv,
            "lines": lines, "depth": depth,
        }
        absorber["add_eligible"] = cover_add_eligible(absorber)
        absorbers.append(absorber)
    absorbers.sort(key=lambda a: (-(a["snaps"] or 0),
                                  -a["weighted_volume"],
                                  a["depth"] or 99, a["name"]))
    return absorbers


# Insurance adds (rule 13): healthy QB/RB starters only — a WR/TE
# absence redistributes targets, it does not crown one heir.
INSURANCE_ADD_POSITIONS = ("QB", "RB")
INSURANCE_HEIR_SNAPS = 20


def insurance_heir(absorber):
    """True when an absorber is the clear next man up worth an
    insurance pitch: add-eligible (rule 12 floor) AND depth-chart
    order <=2 or a real snap role last played (>=20 snaps — depth
    order alone misranks Pacheco-shape heirs, depth 3 behind a
    depth-1 name with no role). A depth-3+ committee body with
    neither is not insurance, he is a roster clog."""
    if not absorber.get("add_eligible"):
        return False
    depth = absorber.get("depth")
    return ((depth is not None and depth <= 2)
            or (absorber.get("snaps") or 0) >= INSURANCE_HEIR_SNAPS)


def healthy_insurance(roster_table, players, weekly_stats, rostered,
                      my_ids, qb=True, team_played=None):
    """Rule 13 pitch rows: healthy QB/RB starters whose clear heir
    is a free agent and no eligible absorber is already mine
    (already insured = no pitch; fresh Q/Doubtful starters belong
    to rule 12, Out/IR to the beneficiary boost). A stale-Q
    starter (Questionable tag, full role in his team's latest
    played week — rule 2 freshness gate, 2026-12-30) pitches
    like a healthy one, row carrying stale_note: rule 12's
    if-ruled-out add waits for inactives, after fresh news has
    repriced or claimed the heir, so the insurance decision is
    pre-emptive file-now vs consciously wait. Fresh Q (missed or
    limited last played, or no played week to verify) never
    pitches here — rule 12 already names that heir. One row per
    starter, heir deduped. Pitch only — the caller prices the
    drop and flags it [INSURANCE ADD]; ranking is untouched.
    qb=False suppresses QB pitches: in a 1-QB league Wesley
    streams QB and never rosters a backup (2026-10-02 standing
    call), so a QB2 handcuff pitch there is a trap; Superflex
    QB insurance is the live case. team_played mirrors
    questionable_cover (latest PLAYED week decides staleness)."""
    rostered = {str(p) for p in (rostered or ())}
    my_ids = {str(p) for p in (my_ids or ())}
    rows, pitched = [], set()
    for e in roster_table or []:
        if e.get("role") != "starter":
            continue
        pos, team = e.get("pos"), e.get("team")
        stale_note = None
        injury = e.get("injury") or ""
        if injury == "Questionable":
            detail = {"label": f"{e.get('name')} [!Questionable]",
                      "starter_id": str(e.get("pid")),
                      "status": "Questionable", "team": team}
            fresh, note = beneficiary_freshness(
                detail, weekly_stats, pos,
                team_played=(team_played or {}).get(team, set())
                if team_played is not None else None)
            if fresh or not note:
                continue  # fresh Q -> rule 12 owns the heir
            stale_note = note.replace("— no boost",
                                      "— tag may be stale")
        elif injury:
            continue  # Doubtful -> rule 12; Out/IR -> beneficiary
        if pos not in INSURANCE_ADD_POSITIONS or not team:
            continue
        if pos == "QB" and not qb:
            continue
        absorbers = _absorbers(e, players, weekly_stats,
                               rostered, my_ids)
        if any(a["status"] == "mine" and a.get("add_eligible")
               for a in absorbers):
            continue  # cover already rostered
        heir = next((a for a in absorbers
                     if a["status"] == "fa"
                     and insurance_heir(a)), None)
        if heir is None or heir["pid"] in pitched:
            continue
        pitched.add(heir["pid"])
        rows.append({"pid": str(e.get("pid")), "name": e.get("name"),
                     "pos": pos, "team": team, "heir": heir,
                     "stale_note": stale_note})
    return rows


def questionable_cover(roster_table, players, weekly_stats, rostered,
                       my_ids, team_played=None):
    """Rule 12 audit rows for Wesley's Questionable/Doubtful roster
    players (starter/bench, never IR — an IR occupant's absence is
    already priced). Each row: the player, a stale-tag note when he
    played a full role in his team's latest played week (rule 2
    freshness gate; the contingency still prints, labeled), and
    the top COVER_TOP same-team/same-position absorbers. Absorbers
    are NOT gated on being behind him in search_rank — Johnston was
    ahead of Harris, which is exactly why rule 2 never named him.
    Ranking is latest played snaps first, weighted volume second
    (Brooks 32 snaps/RB2 over Kaleb Johnson 2 snaps/RB3, Dec 17),
    depth-chart order breaking ties (a QB2 with no snaps yet).
    Hurt absorbers (HURT) are excluded — they absorb nothing;
    Questionable absorbers stay, flagged by their injury field (a
    dinged cover is the Pacheco-ankle case, Dec 17). Signal floor:
    snaps, volume, or a depth-chart slot — a teamless/depthless
    namesake never prints. Listing is not recommending: each
    absorber carries add_eligible (cover_add_eligible), and only
    an eligible absorber may drive the ADD/DROP or the
    cover-already-mine suppression. Status: 'mine' / 'rostered'
    / 'fa'."""
    rostered = {str(p) for p in (rostered or ())}
    my_ids = {str(p) for p in (my_ids or ())}
    rows = []
    for e in roster_table or []:
        if e.get("role") not in ("starter", "bench"):
            continue
        if (e.get("injury") or "") not in COVER_STATUSES:
            continue
        pos, team = e.get("pos"), e.get("team")
        if pos not in POSITIONS or not team:
            continue
        stale_note = None
        if e["injury"] == "Questionable":
            detail = {"label": f"{e.get('name')} [!Questionable]",
                      "starter_id": str(e.get("pid")),
                      "status": "Questionable", "team": team}
            fresh, note = beneficiary_freshness(
                detail, weekly_stats, pos,
                team_played=(team_played or {}).get(team, set())
                if team_played is not None else None)
            if not fresh and note:
                stale_note = note.replace("— no boost",
                                          "— tag may be stale")
        absorbers = _absorbers(e, players, weekly_stats,
                               rostered, my_ids)
        rows.append({"pid": str(e.get("pid")), "name": e.get("name"),
                     "pos": pos, "team": team, "role": e.get("role"),
                     "injury": e["injury"], "stale_note": stale_note,
                     "absorbers": absorbers[:COVER_TOP]})
    return rows


def cover_insurance(roster_table, players, weekly_stats, rostered,
                    my_ids):
    """{pid: label} for bench cover already mine (2027-01-02
    Brooks/Jacobs lesson): for each Questionable/Doubtful player
    on Wesley's roster (the rule 12 audit set), the first
    already-mine absorber in audit order who is add-eligible and
    the clear next man up (insurance_heir floor: depth <=2 or
    >=20 snaps last played) is insurance for that player —
    regardless of the stale-Q freshness gate or whether he
    absorbed touches in the latest played week. insurance_label
    (rule 8) requires both, so Brooks (depth 2, 19 snaps, added
    Jan 1 as Monday cover for Jacobs) was the named DROP on
    every ranked line while rule 12 printed him as the cover
    already mine; a Q tag the freshness gate calls stale can be
    a re-injury the practice reports know and the stats feed
    does not (Jacobs DNP Thu/Fri), and the audit treats the
    contingency as live either way. Only the first such absorber
    per Q/Doubtful player is labeled — deeper same-team bodies
    stay droppable — and a committee body below the heir floor
    earns nothing. The caller merges labels onto bench entries
    without an insurance label already; pick_drop's existing
    insurance exclusion does the rest."""
    rostered = {str(p) for p in (rostered or ())}
    my_ids = {str(p) for p in (my_ids or ())}
    labels = {}
    for e in roster_table or []:
        if e.get("role") not in ("starter", "bench"):
            continue
        if (e.get("injury") or "") not in COVER_STATUSES:
            continue
        pos, team = e.get("pos"), e.get("team")
        if pos not in POSITIONS or not team:
            continue
        for a in _absorbers(e, players, weekly_stats,
                            rostered, my_ids):
            if (a["status"] == "mine" and a.get("add_eligible")
                    and insurance_heir(a)):
                labels.setdefault(
                    a["pid"],
                    f"{e.get('name')} [!{e['injury']}]")
                break
    return labels


def injury_tag(entry):
    """' [!STATUS]' from an entry dict's injury field (or a raw
    status string); healthy/missing -> ''. Every wire-board surface
    that names a player carries it (2026-12-20): the ranked DROP,
    the cover-audit ADD/DROP, and the DROP PROTECTION table printed
    bare names, so a hurt bench player read as healthy depth being
    cut (Pacheco's ankle invisible Dec 18) and an Out player's
    volume crater read as a role loss. Mirror of the trade board's
    [!STATUS]-on-every-line rule."""
    status = (entry.get("injury") or "") if isinstance(entry, dict) \
        else (entry or "")
    return f" [!{status}]" if status else ""


def fmt_kickoff(kickoff_ms, now_ms):
    """'kickoff Sun 10:00am PT' / 'kicked off Sun 10:00am PT — add
    window closed' from epoch ms; None/unparseable -> '' (never an
    invented deadline)."""
    if not kickoff_ms:
        return ""
    try:
        dt = datetime.fromtimestamp(
            int(kickoff_ms) / 1000,
            tz=ZoneInfo("America/Los_Angeles"))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    when = (f"{dt.strftime('%a')} "
            f"{dt.strftime('%I:%M%p').lower().lstrip('0')} PT")
    if now_ms and int(kickoff_ms) <= int(now_ms):
        return f"kicked off {when} — add window closed"
    return f"kickoff {when}"


# Rule 14: a Sunday-night/Monday kickoff is a different asset from
# the same volume Sunday 10am — the start/sit call can wait for the
# Sunday slate and it covers a late-window inactive. 5pm PT Sunday
# is after the afternoon slate kicks; Monday any time qualifies.
LATE_WINDOW_SUNDAY_HOUR_PT = 17
LATE_WINDOW_LIMIT = 5


def late_window_label(kickoff_ms, now_ms):
    """'[LATE WINDOW — kickoff Mon 5:15pm PT; decision after the
    Sunday slate]' for a future Sun >=5pm PT / Monday kickoff;
    '' otherwise (early kickoff, already kicked off, missing or
    unparseable — never an invented deadline). Annotation only,
    never a rank input: optionality value is posture-dependent."""
    if not kickoff_ms:
        return ""
    try:
        kickoff_ms = int(kickoff_ms)
        dt = datetime.fromtimestamp(
            kickoff_ms / 1000,
            tz=ZoneInfo("America/Los_Angeles"))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    if now_ms and kickoff_ms <= int(now_ms):
        return ""  # option already expired
    if not (dt.weekday() == 0
            or (dt.weekday() == 6
                and dt.hour >= LATE_WINDOW_SUNDAY_HOUR_PT)):
        return ""
    when = (f"{dt.strftime('%a')} "
            f"{dt.strftime('%I:%M%p').lower().lstrip('0')} PT")
    return (f"[LATE WINDOW — kickoff {when}; decision after "
            f"the Sunday slate]")


def late_window_candidates(ranked, kickoffs, printed, now_ms,
                           limit=LATE_WINDOW_LIMIT):
    """Best late-window free agents BEYOND the printed top N, in
    existing score order (rule 14 — TeSlaa sat outside the top 25
    while his Monday slot was the reason to roster him). Ranked
    order is untouched; this only surfaces what timing makes
    relevant. Missing kickoff row = excluded, never invented."""
    out = []
    for c in ranked[max(0, printed):]:
        ko = kickoffs.get(NFLVERSE_TEAM.get(c.get("team"),
                                            c.get("team")))
        if late_window_label(ko, now_ms):
            out.append(c)
            if len(out) >= limit:
                break
    return out


# Rule 15: lineup-real tag. Slot eligibility for the positions the
# wire board carries (K/DEF never candidates, slots ignored).
SLOT_ELIGIBLE = {
    "QB": ("QB",), "RB": ("RB",), "WR": ("WR",), "TE": ("TE",),
    "FLEX": ("RB", "WR", "TE"),
    "WRRB_FLEX": ("RB", "WR"), "REC_FLEX": ("WR", "TE"),
    "SUPER_FLEX": ("QB", "RB", "WR", "TE"),
}


def _lineup_value(entry):
    return (entry.get("weighted_volume") or 0) * POS_SCALE.get(
        entry.get("pos"), 1.0)


def lineup_pool(roster_table):
    """My players who could actually start: active roster (not IR),
    wire positions, not Out/IR/Doubtful/Suspended (a hurt starter's
    past volume must not set the bar an add has to beat — he scores
    zero while out). Questionable stays: he may play."""
    return [e for e in roster_table
            if e.get("role") != "IR" and e.get("pos") in POSITIONS
            and (e.get("injury") or "") not in HURT]


def optimal_lineup(pool, slots):
    """Volume-optimal assignment {slot_index: entry} — exact DP over
    filled-slot masks (<= ~9 slots, ~25 players, trivial). Slots may
    stay empty. Strict > on improvement, pool order preserved, so a
    candidate appended last never displaces a starter on a tie: he
    must beat the marginal starter, not match him."""
    slots = [s for s in slots if s in SLOT_ELIGIBLE]
    dp = {0: (0.0, {})}
    for entry in pool:
        val = _lineup_value(entry)
        if val <= 0:
            continue
        for mask, (total, assign) in list(dp.items()):
            for i, slot in enumerate(slots):
                if mask & (1 << i) or entry.get("pos") not in \
                        SLOT_ELIGIBLE[slot]:
                    continue
                nmask = mask | (1 << i)
                if nmask not in dp or total + val > dp[nmask][0]:
                    dp[nmask] = (total + val,
                                 {**assign, i: entry})
    return max(dp.values(), key=lambda t: t[0])[1]


def lineup_label(candidate, pool, slots):
    """'[LINEUP: starts over X (6.8) by last-3 volume]' /
    '[LINEUP: bench-only by last-3 volume; bar is X (6.8)]' /
    fills-empty-slot variant; '' when no slot model (missing
    roster_positions or candidate eligible nowhere) — never
    invented. Raw weighted volume both sides (beneficiary/motivation
    boosts are rank inputs, not lineup evidence)."""
    slots = [s for s in (slots or []) if s in SLOT_ELIGIBLE]
    if not slots or not any(candidate.get("pos") in SLOT_ELIGIBLE[s]
                            for s in slots):
        return ""
    base = optimal_lineup(pool, slots)
    with_c = optimal_lineup(list(pool) + [candidate], slots)
    if any(e is candidate for e in with_c.values()):
        displaced = [e for e in base.values()
                     if not any(e is x for x in with_c.values())]
        if displaced:
            # The marginal starter: cheapest man the re-solve drops.
            m = min(displaced, key=_lineup_value)
            return (f"[LINEUP: starts over {m['name']} "
                    f"({_lineup_value(m):.1f}) by last-3 volume]")
        slot = slots[next(i for i, e in with_c.items()
                          if e is candidate)]
        return (f"[LINEUP: starts — fills empty {slot} slot "
                f"by last-3 volume]")
    bars = [e for i, e in base.items()
            if candidate.get("pos") in SLOT_ELIGIBLE[slots[i]]]
    if not bars:
        return "[LINEUP: bench-only by last-3 volume]"
    m = min(bars, key=_lineup_value)
    return (f"[LINEUP: bench-only by last-3 volume; "
            f"bar is {m['name']} ({_lineup_value(m):.1f})]")


def _drop_score(b):
    """Trend+level drop ranking, lowest drops first. Entries without
    trend annotation (legacy/test dicts) read flat/unprotected.
    A contingent heir (b['contingent'], rule 8) carries
    xCONTINGENT_MULT, combined with the trend multiplier capped at
    x1.5: rising+contingent is one piece of evidence (the role
    absorbed because the starter is out), never x2.25; falling+
    contingent nets x1.05 (volume shrinking despite the absence is
    still a role being lost, the option only partly offsets it)."""
    mult = TREND_MULT.get(b.get("trend"), 1.0)
    if b.get("contingent"):
        mult = min(mult * CONTINGENT_MULT, CONTINGENT_MULT)
    return (b["weighted_volume"] * POS_SCALE.get(b.get("pos"), 1.0)
            * mult)


def pick_drop(bench, pos):
    """Suggested drop: lowest trend+level drop score across the whole
    bench (never points), same position mildly preferred via
    SAME_POS_DISCOUNT. Rising-volume players are NOT excluded
    (2026-12-14 softening): their x1.5 TREND_MULT raises the bar, so
    a comparable flat/falling player drops first, but a rising player
    with a clearly weaker role is still named — the caller flags him
    [RISING VOLUME — bar raised] off b['protected'].
    bench: dicts with pos + weighted_volume (+ trend/protected when
    annotated). Insurance cover for Wesley's own injured starter
    (b['insurance'], rule 8 exception) leaves the pool while any
    other bench player exists; as the whole bench he is still named
    and the caller flags him. A protected hold (b['hold'],
    protected_holds.md — Wesley's explicit "don't drop") is stronger:
    never named, no whole-bench fallback (2026-12-27 mirror of the
    trade board; the wire board never read the registry, so a held
    player could be named the DROP on every ranked line). None when
    bench empty or every bench player is held."""
    pool = [b for b in bench if not b.get("hold")]
    if not pool:
        return None
    pool = [b for b in pool if not b.get("insurance")] or pool
    return min(pool, key=lambda b: _drop_score(b)
               * (SAME_POS_DISCOUNT if b["pos"] == pos else 1.0))


def fmt_volumes(volumes):
    return "->".join(f"{v:g}" for v in volumes) or "no data"


def build_lines(pid, weekly_stats, pos):
    """Last-3 (week, pts_ppr, volume) lines, oldest first."""
    lines = []
    for wk in sorted(weekly_stats):
        s = weekly_stats[wk].get(str(pid)) or {}
        lines.append((wk, round(s.get("pts_ppr") or 0, 1),
                      week_volume(s, pos)))
    return lines


def fmt_lines(lines):
    return " / ".join(f"W{wk} {pts}pts {vol:g}tch" for wk, pts, vol in lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--league", default="1320161122837368832")
    ap.add_argument("--me", default="1264143735290081280")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--consensus", default=DEFAULT_CONSENSUS,
                    help="consensus-sentiment JSON (rule 9); "
                         "missing file = no annotation")
    ap.add_argument("--players-cache",
                    default=os.path.expanduser(
                        "~/workspace/sleeper/players.json"))
    a = ap.parse_args()

    league = get(f"{SLEEPER}/league/{a.league}")
    rosters = get(f"{SLEEPER}/rosters".replace(
        "/rosters", f"/league/{a.league}/rosters"))
    state = get(f"{SLEEPER}/state/nfl") or {}
    nfl_week = int(state.get("week") or 1)
    with open(a.players_cache) as fh:
        players = json.load(fh)

    rostered = set()
    for r in rosters:
        rostered.update(str(p) for p in (r.get("players") or []))
    mine = next((r for r in rosters if r.get("owner_id") == a.me), None)

    # Full-feed candidate build: last 3 stat weeks, every player in the
    # feed first, free-agent filter second (never-rostered included).
    weeks = [w for w in range(max(1, nfl_week - 2), nfl_week + 1)]
    weekly_stats = {}
    for wk in weeks:
        try:
            weekly_stats[wk] = get(
                f"{SLEEPER}/stats/nfl/regular/2026/{wk}") or {}
        except Exception:
            weekly_stats[wk] = {}
    feed_ids = set()
    for wk in weeks:
        feed_ids.update(str(p) for p in weekly_stats[wk])
    # Weeks each team actually played in the window (any gp player):
    # the beneficiary freshness gate reads the starter's latest
    # PLAYED week, so a Monday-night team not yet kicked off never
    # reads as its starter having missed the current week.
    team_played = {}
    for wk in weeks:
        for pid, s in weekly_stats[wk].items():
            if (s or {}).get("gp"):
                team = (players.get(str(pid)) or {}).get("team")
                if team:
                    team_played.setdefault(team, set()).add(wk)

    candidates = []
    for pid in feed_ids:
        if pid in rostered:
            continue
        p = players.get(pid) or {}
        pos = p.get("position")
        if pos not in POSITIONS or not p.get("team"):
            continue  # teamless players score zero (Koo lesson)
        if (p.get("injury_status") or "") in HURT:
            continue
        lines = build_lines(pid, weekly_stats, pos)
        wv = weighted_volume([vol for _, _, vol in lines])
        if wv <= 0:
            continue
        # Freshness gate (rule 2): a stale Questionable flag earns
        # no boost and no evaluating-heir multiplier; the note
        # prints instead so the demotion is auditable.
        detail = beneficiary_detail(pid, players)
        fresh, stale_note = beneficiary_freshness(
            detail, weekly_stats, pos,
            team_played=team_played.get(p.get("team"), set()))
        # Played-week snaps for the efficiency-gap exemption
        # (rule 11): rising snaps = role expanding, no discount.
        snaps = [weekly_stats[wk][pid].get("off_snp")
                 for wk in sorted(weekly_stats)
                 if (weekly_stats[wk].get(pid) or {}).get("gp")]
        candidates.append({
            "pid": pid, "name": p.get("full_name") or pid, "pos": pos,
            "team": p.get("team"), "lines": lines, "snaps": snaps,
            "weighted_volume": wv,
            "beneficiary": detail["label"] if fresh else None,
            "beneficiary_stale": stale_note,
            "injury": p.get("injury_status") or "",
        })
    # NFL motivation + DvP need the games feed; load it before
    # ranking. Degrade to no flag/grade on any failure — never an
    # invented record or rank.
    team_records, playoff_opps, dvp = {}, {}, {}
    try:
        games = fi.nflverse_paths(keys=["games"])["games"]
        team_records = load_team_records(games)
    except Exception:
        games = None
    if games is not None:
        try:
            playoff_opps, _missing = fi.load_playoff_opponents(
                games, tb.remaining_playoff_weeks(nfl_week, 15, last=17))
        except Exception:
            playoff_opps = {}
        # DvP (rule 10): last 6 stat weeks; reuse the 3 already
        # fetched, pull the 3 before them.
        dvp_weeks = [w for w in range(max(1, nfl_week - DVP_WEEKS + 1),
                                      nfl_week + 1)]
        dvp_stats = {}
        for wk in dvp_weeks:
            if wk in weekly_stats:
                dvp_stats[wk] = weekly_stats[wk]
                continue
            try:
                dvp_stats[wk] = get(
                    f"{SLEEPER}/stats/nfl/regular/2026/{wk}") or {}
            except Exception:
                dvp_stats[wk] = {}
        try:
            sched, _m = fi.load_playoff_opponents(games, dvp_weeks)
            opp_map = {(team, wk): opp
                       for team, lst in sched.items()
                       for wk, opp in lst if opp}
            dvp = dvp_ranks(compute_dvp(dvp_stats, players, opp_map))
        except Exception:
            dvp = {}
    for c in candidates:
        record = team_records.get(
            NFLVERSE_TEAM.get(c["team"], c["team"]))
        flag, mult = motivation_of(record, c["beneficiary"])
        c["motivation"] = flag
        c["motivation_mult"] = mult
        c["team_record"] = record
    annotate_dvp(candidates, playoff_opps, dvp)
    annotate_efficiency(candidates)
    ranked = rank_candidates(candidates)
    # Rule 9: annotate AFTER ranking — sentiment never reorders.
    consensus = load_consensus(a.consensus)
    crowd_only = annotate_consensus(ranked, consensus)

    # Drop pool: my bench (not starters, not reserve/IR occupants).
    # Roster table: every rostered player with last-3 volume + trend
    # flag (rule 8) — starters/IR shown for context, bench is the pool.
    bench, roster_table = [], []
    my_ids = ({str(x) for x in (mine.get("players") or [])}
              if mine else set())
    # Protected holds (protected_holds.md, chat-driven): Wesley's
    # explicit "don't drop" — pick_drop never names a held player.
    # Same loader + per-league scoping as the trade board.
    holds = tb.load_protected_holds(
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "..", "protected_holds.md"),
        tb.league_tag(a.league))
    if mine:
        starters = set(str(p) for p in (mine.get("starters") or []))
        reserve = set(str(p) for p in (mine.get("reserve") or []))
        for pid in (mine.get("players") or []):
            pid = str(pid)
            p = players.get(pid) or {}
            pos = p.get("position")
            role = ("IR" if pid in reserve else
                    "starter" if pid in starters else "bench")
            if pos not in POSITIONS:
                roster_table.append({
                    "pid": pid, "role": role, "pos": pos or "?",
                    "team": p.get("team"),
                    "name": p.get("full_name")
                    or f"{p.get('team')} {pos}",
                    "injury": p.get("injury_status") or "",
                    "volumes": [], "trend": "n/a", "protected": False,
                    "hold": holds.get(pid),
                    "lines": [], "weighted_volume": 0})
                continue
            lines = build_lines(pid, weekly_stats, pos)
            played = [week_volume(weekly_stats[wk][pid], pos)
                      for wk in sorted(weekly_stats)
                      if (weekly_stats[wk].get(pid) or {}).get("gp")]
            entry = annotate_drop_protection({
                "pid": pid, "name": p.get("full_name") or pid,
                "pos": pos, "team": p.get("team"), "role": role,
                "injury": p.get("injury_status") or "",
                "lines": lines, "played_volumes": played,
                "weighted_volume": weighted_volume(
                    [vol for _, _, vol in lines]),
            })
            # Insurance cover (rule 8 exception): bench only — a
            # starter/IR occupant is never in the drop pool anyway.
            entry["insurance"] = (
                insurance_label(
                    entry, players, my_ids, weekly_stats,
                    team_played=team_played.get(p.get("team"),
                                                set()))
                if role == "bench" else None)
            # Contingent bench (rule 8): heir to another roster's
            # injured starter — raised drop bar + flag, bench only
            # (a starter's contingency is not a drop question).
            entry["contingent"] = (
                contingent_label(
                    entry, players, my_ids, weekly_stats,
                    team_played=team_played.get(p.get("team"),
                                                set()))
                if role == "bench" else None)
            entry["hold"] = holds.get(pid)
            roster_table.append(entry)
            if role == "bench":
                bench.append(entry)

    # Cover already mine (2027-01-02 Brooks/Jacobs): merge the
    # rule 12 cover labels onto bench entries the absorbed-heir
    # test left unlabeled, so the drop pool never names the
    # cover the audit below calls already mine. Insurance wins
    # over a contingent label — one flag, the live slot first.
    _cover_ins = cover_insurance(roster_table, players,
                                 weekly_stats, rostered, my_ids)
    for _e in roster_table:
        if (_e.get("role") == "bench"
                and not _e.get("insurance")
                and _e.get("pid") in _cover_ins):
            _e["insurance"] = _cover_ins[_e["pid"]]
            _e["contingent"] = None

    # Acquisition timing: recent drops + game kickoffs, trade-board model.
    recent_drops = {}
    for rnd in range(1, 19):
        try:
            txns = get(f"{SLEEPER}/league/{a.league}/transactions/{rnd}")
        except Exception:
            continue
        for t in txns or []:
            if t.get("status") == "complete" and t.get("type") in (
                    "free_agent", "waiver"):
                c = t.get("created") or 0
                for pid in (t.get("drops") or {}):
                    if c > recent_drops.get(str(pid), 0):
                        recent_drops[str(pid)] = c
    kickoffs = {}
    try:
        if games is None:
            games = fi.nflverse_paths(keys=["games"])["games"]
        kickoffs = fi.load_game_kickoffs(games, week=nfl_week)
    except Exception:
        pass  # degrade: drop-clock only, no invented schedule
    settings = league.get("settings") or {}
    clear_days = settings.get("waiver_clear_days", 2)
    run_minute = tb.WAIVER_RUN_MINUTE.get(str(a.league), 5)
    weekly_lbl = tb.clear_label(league)
    priority = tb.reset_waiver_priority(rosters, a.me)
    now_ms = int(time.time() * 1000)

    _dvp_weeks = tb.remaining_playoff_weeks(nfl_week, 15, last=17)
    _dvp_lbl = f"W{_dvp_weeks[0]}" if _dvp_weeks else "no remaining"
    print(f"=== WIRE BOARD — {league.get('name')} (NFL Week {nfl_week}) ===")
    print("Ranked by recency-weighted volume (targets+carries, QB "
          "pass+rush att), beneficiary x1.25 (freshness-gated: a "
          "Questionable starter who played a full role last week "
          "earns his backup no boost), NFL-motivation proxy "
          "(evaluating heir x1.10 / non-heir x0.95, rest-risk x0.92), "
          f"DvP matchup tiebreaker ({_dvp_lbl} opponent points allowed to "
          "position, last 6 weeks recency-weighted; #1/32 = most "
          "allowed = best matchup, x1.05..x0.95), efficiency-gap "
          "discount (rule 11: <0.7 pts/touch on >=12 touches with "
          "snaps not rising, x0.92..1.0; rising snaps exempt). "
          "Points shown, never rank beyond that bounded discount.")
    print(f"Full-feed check: {len(feed_ids)} players in W{weeks[0]}-"
          f"W{weeks[-1]} stats feed, {len(ranked)} free agents with "
          f"volume. Waiver priority (reset order): #{priority}.")
    # IR-lock mirror (2026-12-31): an IR-ineligible reserve occupant
    # (Questionable never qualifies; Out/Doubtful only where the league's
    # reserve_allow_* is on) locks the roster — every ADD below is moot
    # until he is activated or dropped (2026-12-30 Charbonnet case).
    _lock = tb.ir_lock_occupants(
        [str(x) for x in ((mine or {}).get("reserve") or [])],
        players, settings)
    if _lock:
        _who = ", ".join(
            f"{(players.get(pid) or {}).get('full_name') or pid} [!{st}]"
            for pid, st in _lock)
        print(f"ROSTER LOCKED: {_who} in the IR slot "
              f"{'is' if len(_lock) == 1 else 'are'} not IR-eligible in "
              f"this league — no add/claim processes until activated to "
              f"the bench (drop someone if full — never a pending-claim "
              f"drop leg) or dropped. Unlock first, then file.")
    if consensus is not None:
        print("Consensus sentiment annotated (tiebreaker/disagreement "
              "flag only, never rank input).")
    def _path_tag(pid, team):
        """[FA NOW]/[CLAIM — ...] acquisition tag (rule 5 model),
        shared by ranked lines and the rule 12 cover audit."""
        nfl_team = NFLVERSE_TEAM.get(team, team)
        path = tb.acquisition_path(
            pid, recent_drops, clear_days, now_ms,
            game_kickoffs=kickoffs, team=nfl_team,
            run_minute=run_minute)
        if path == "fa":
            return "[FA NOW — instant add, no priority cost]"
        eta = tb.claim_eta(
            pid, recent_drops, clear_days, weekly_lbl, now_ms,
            game_kickoffs=kickoffs, team=nfl_team,
            run_minute=run_minute)
        return f"[CLAIM — {eta}; burns #{priority}]"

    def _drop_txt(c):
        """Priced DROP for an ADD of candidate c (rule 4/8
        flags carried), shared by ranked and late-window
        lines so the two surfaces never price differently."""
        drop = pick_drop(bench, c["pos"])
        if drop:
            # Dak-on-bye case: lowest-volume bench QB was still worth
            # more volume than the add. Name it, flag it, never hide it.
            costly = (" [DROP COSTS MORE VOLUME THAN ADD GAINS]"
                      if drop["weighted_volume"]
                      * POS_SCALE.get(drop["pos"], 1.0) > c["score"]
                      else "")
            # Rule 8 (softened): a rising-volume drop cleared the
            # raised bar — flag it so chat prices the trend.
            protect = (f" [RISING VOLUME — bar raised: "
                       f"{fmt_volumes(drop.get('volumes') or [])}]"
                       if drop.get("protected") else
                       f" [trend {drop.get('trend', 'flat')} "
                       f"{fmt_volumes(drop.get('volumes') or [])}]")
            # Insurance named only as the whole bench (pick_drop
            # excludes him otherwise) — say what dropping him strands.
            insur = (f" [INSURANCE — cover for {drop['insurance']}; "
                     f"named only because the bench has no other "
                     f"drop]" if drop.get("insurance") else "")
            drop_txt = (f" DROP {drop['name']} "
                        f"({drop['pos']},{drop['team']})"
                        f"{injury_tag(drop)} "
                        f"[{fmt_lines(drop['lines'])}]{protect}"
                        f"{insur}{fmt_contingent(drop)}{costly}")
        else:
            drop_txt = " DROP (no droppable bench — empty or all held)"
        return drop_txt

    _lineup_pool = lineup_pool(roster_table)
    _lineup_slots = league.get("roster_positions") or []

    def _candidate_line(c, prefix):
        tag = _path_tag(c["pid"], c["team"])
        bene = (f" [BENEFICIARY: {c['beneficiary']} out]"
                if c["beneficiary"] else
                f" [BENEFICIARY STALE: {c['beneficiary_stale']}]"
                if c.get("beneficiary_stale") else "")
        motiv = ""
        if c.get("motivation") and c["motivation"] != "contending":
            w, l, t = c["team_record"]
            motiv = (f" [NFL {c['team']} {w}-{l}"
                     + (f"-{t}" if t else "")
                     + f" {c['motivation']} x{c['motivation_mult']:.2f}]")
        late = late_window_label(
            kickoffs.get(NFLVERSE_TEAM.get(c["team"], c["team"])),
            now_ms)
        lineup = lineup_label(c, _lineup_pool, _lineup_slots)
        return (f"{prefix}{c['name']} ({c['pos']},{c['team']})"
                f"{injury_tag(c)} "
                f"score {c['score']:.1f} "
                f"(wvol {c['weighted_volume']:.1f}) "
                f"[{fmt_lines(c['lines'])}]{fmt_efficiency(c)}"
                f"{bene}{motiv} {tag}{fmt_dvp_sched(c)}"
                + (f" {late}" if late else "")
                + (f" {lineup}" if lineup else "")
                + f"{fmt_consensus(c)} |{_drop_txt(c)}")

    for i, c in enumerate(ranked[:a.top], 1):
        print(_candidate_line(c, f"{i:2}. "))

    # Rule 14: late-window options beyond the printed top N — a
    # Monday/Sunday-night slot can be worth rostering below the
    # volume cut (TeSlaa, Dec 24); surface, never re-rank.
    late_opts = late_window_candidates(ranked, kickoffs, a.top,
                                       now_ms)
    if late_opts:
        print()
        print("=== LATE-WINDOW OPTIONS — Sun night/Mon kickoff "
              "beyond the printed top "
              f"{a.top} (optionality, not volume rank; price "
              "against matchup posture) ===")
        for c in late_opts:
            print(_candidate_line(c, "  "))

    # Rule 12: questionable-cover audit — absorbers for Wesley's
    # Q/Doubtful players named before inactives, with the exact
    # add/drop and kickoff deadline (Dec 13 Johnston rule).
    cover = questionable_cover(roster_table, players, weekly_stats,
                               rostered, my_ids,
                               team_played=team_played)
    print()
    print("=== QUESTIONABLE COVER — my Q/Doubtful players, "
          "absorbers named before inactives ===")
    if not cover:
        print("(no Questionable/Doubtful players on my roster)")
    for row in cover:
        stale = (f" [STALE TAG? {row['stale_note']}]"
                 if row["stale_note"] else "")
        kick = fmt_kickoff(
            kickoffs.get(NFLVERSE_TEAM.get(row["team"],
                                           row["team"])), now_ms)
        print(f"{row['name']} ({row['pos']},{row['team']}) "
              f"[{row['role']}] [!{row['injury']}]{stale}"
              + (f" — {kick}" if kick else
                 " — kickoff unknown (no schedule row)"))
        for ab in row["absorbers"]:
            inj = injury_tag(ab)
            snaps = (f"{ab['snaps']} snaps last played"
                     if ab["snaps"] is not None else "no played week")
            if ab["status"] == "mine":
                status = "[already mine — no add needed]"
            elif ab["status"] == "rostered":
                status = "[rostered elsewhere — no add available]"
            else:
                status = _path_tag(ab["pid"], ab["team"])
            norole = ("" if ab.get("add_eligible") else
                      " [no offensive role — not an add]")
            print(f"  absorber: {ab['name']} ({ab['pos']},"
                  f"{ab['team']}){inj} {snaps}, "
                  f"wvol {ab['weighted_volume']:.1f} "
                  f"[{fmt_lines(ab['lines'])}] {status}{norole}")
        # Only an absorber with a real role may drive the move:
        # a zero-volume depth-3+ FA is not an ADD (Brady Russell
        # for Charbonnet, Dec 19), and a zero-volume body already
        # mine is not cover that suppresses one.
        fa_abs = [a for a in row["absorbers"]
                  if a["status"] == "fa" and a.get("add_eligible")]
        mine_absorbers = [a for a in row["absorbers"]
                          if a["status"] == "mine"
                          and a.get("add_eligible")]
        if mine_absorbers:
            # Cover already rostered: naming an ADD/DROP anyway
            # (Saylors for Gibbs while Pacheco is mine) is a trap
            # move. FA name prints as fallback only, no drop priced.
            fallback = (f"; FA fallback {fa_abs[0]['name']}"
                        f"{injury_tag(fa_abs[0])} "
                        f"{_path_tag(fa_abs[0]['pid'], fa_abs[0]['team'])}"
                        if fa_abs else "")
            print(f"  if ruled out: cover already mine "
                  f"({mine_absorbers[0]['name']}"
                  f"{injury_tag(mine_absorbers[0])}) — no add "
                  f"needed{fallback}")
        elif fa_abs:
            top_fa = fa_abs[0]
            # Never drop my own absorber to add the FA one.
            mine_abs = {a["pid"] for a in row["absorbers"]
                        if a["status"] == "mine"}
            pool = [b for b in bench
                    if str(b.get("pid")) not in mine_abs] or bench
            drop = pick_drop(pool, row["pos"])
            if drop:
                flags = ""
                if drop.get("protected"):
                    flags += (f" [RISING VOLUME — bar raised: "
                              f"{fmt_volumes(drop.get('volumes') or [])}]")
                if drop.get("insurance"):
                    flags += (f" [INSURANCE — cover for "
                              f"{drop['insurance']}]")
                flags += fmt_contingent(drop)
                if str(drop.get("pid")) == row["pid"]:
                    flags += (" [drop is the questionable player "
                              "himself]")
                print(f"  if ruled out and bench does not cover: "
                      f"ADD {top_fa['name']}{injury_tag(top_fa)}"
                      f" / DROP "
                      f"{drop['name']} ({drop['pos']},"
                      f"{drop['team']}){injury_tag(drop)}{flags} "
                      f"{_path_tag(top_fa['pid'], top_fa['team'])}"
                      + (f" — before {kick}" if kick
                         and "kicked off" not in kick else ""))
            else:
                print(f"  if ruled out and bench does not cover: "
                      f"ADD {top_fa['name']}{injury_tag(top_fa)} "
                      f"(no droppable bench — empty or all held) "
                      f"{_path_tag(top_fa['pid'], top_fa['team'])}")
        elif row["absorbers"]:
            print("  if ruled out: no FA absorber with a real "
                  "role — bench cover only (absorbers above are "
                  "rostered elsewhere or zero-volume)")
        else:
            print("  if ruled out: no same-team/position absorber "
                  "with a role signal — bench cover only")

    # Rule 13: insurance adds for healthy QB/RB starters — the
    # handcuff pitch rule 12 cannot make (it needs a Q tag), priced
    # and flagged so it never reads as a volume add.
    insurance = healthy_insurance(
        roster_table, players, weekly_stats, rostered, my_ids,
        qb="SUPER_FLEX" in (league.get("roster_positions") or []),
        team_played=team_played)
    print()
    print("=== INSURANCE ADDS — healthy/stale-Q QB/RB starters, FA "
          "handcuff pitch (pays only if the starter sits) ===")
    if not insurance:
        print("(no healthy/stale-Q QB/RB starter with an "
              "unrostered clear heir — already insured or heir "
              "rostered elsewhere)")
    for row in insurance:
        heir = row["heir"]
        kick = fmt_kickoff(
            kickoffs.get(NFLVERSE_TEAM.get(row["team"],
                                           row["team"])), now_ms)
        snaps = (f"{heir['snaps']} snaps last played"
                 if heir["snaps"] is not None else "no played week")
        drop = pick_drop(bench, row["pos"])
        if drop:
            flags = ""
            if drop.get("protected"):
                flags += (f" [RISING VOLUME — bar raised: "
                          f"{fmt_volumes(drop.get('volumes') or [])}]")
            if drop.get("insurance"):
                flags += (f" [INSURANCE — cover for "
                          f"{drop['insurance']}]")
            flags += fmt_contingent(drop)
            # WW live case Dec 22: every pitch priced dropping
            # CeeDee Lamb (bench, vol cratered) for a zero-volume
            # heir — name that cost, never pitch it clean.
            if (drop["weighted_volume"]
                    * POS_SCALE.get(drop["pos"], 1.0)
                    > heir["weighted_volume"]
                    * POS_SCALE.get(heir["pos"], 1.0)):
                flags += (" [DROP COSTS MORE VOLUME THAN HEIR "
                          "GAINS — only if the bench spot is dead]")
            drop_txt = (f" / DROP {drop['name']} "
                        f"({drop['pos']},{drop['team']})"
                        f"{injury_tag(drop)}{flags}")
        else:
            drop_txt = " (no droppable bench — empty or all held)"
        starter_tag = (f"[!Questionable — STALE TAG? "
                       f"{row['stale_note']}; pre-emptive pitch, "
                       f"file before fresh news reprices the heir]"
                       if row.get("stale_note") else "healthy")
        print(f"[INSURANCE ADD] {row['name']} ({row['pos']},"
              f"{row['team']}) {starter_tag} — ADD {heir['name']} "
              f"({heir['pos']},{heir['team']}){injury_tag(heir)} "
              f"{snaps}, wvol {heir['weighted_volume']:.1f} "
              f"[{fmt_lines(heir['lines'])}]{drop_txt} "
              f"{_path_tag(heir['pid'], heir['team'])}"
              + (f" — {kick}" if kick else ""))

    # Rule 9, other direction: crowd names the engine top-10 doesn't
    # carry. Printed, never ranked in — chat prices whether it's a
    # spike chase or a role change the feed hasn't caught.
    if crowd_only:
        print()
        print("=== CONSENSUS DISAGREEMENTS — crowd names outside "
              "engine top-10 [DISAGREE] ===")
        for e in crowd_only:
            src = (f" ({', '.join(e['sources'])})"
                   if e["sources"] else "")
            note = f" — {e['note']}" if e["note"] else ""
            print(f"{e['name']} [consensus: {e['mentions']} mentions]"
                  f"{src}{note} [DISAGREE: crowd present, "
                  f"engine outside top-10]")

    # Protected holds: live status so a stale row is visible on the
    # Monday board too, not only the trade board (board never edits
    # the registry; chat resolves the row).
    if holds:
        print()
        print("=== PROTECTED HOLDS (your stated holds — never "
              "named as a waiver DROP) ===")
        for hid, h in holds.items():
            if str(hid) in my_ids:
                hst = "HOLDING — on your roster"
            elif str(hid) in rostered:
                hst = ("GONE — now on another manager's roster "
                       "(resolve the registry row)")
            else:
                hst = ("GONE — no longer on any roster "
                       "(resolve the registry row)")
            print(f"  {h['name']} ({h['pos']}): held since "
                  f"{h['date']} — {hst}"
                  + (f" ({h['reason']})" if h["reason"] else ""))

    # Drop-protection table (rule 8): bench first in drop order
    # (most droppable first), then starters, then IR. Rising volume
    # = bar raised (x1.5 drop score), still droppable.
    if roster_table:
        print()
        print("=== DROP PROTECTION — my roster (last-3 volume trend; "
              "rising/contingent heir = bar raised x1.5, still "
              "droppable; insurance cover for my injured starter "
              "and protected holds are not drops) ===")
        role_order = {"bench": 0, "starter": 1, "IR": 2}
        for e in sorted(roster_table,
                        key=lambda e: (role_order.get(e["role"], 3),
                                       bool(e.get("insurance")
                                            or e.get("hold")),
                                       _drop_score(e))):
            flag = (" [RISING VOLUME — bar raised]" if e["protected"] else "")
            if e.get("hold"):
                flag += (f" [HOLD — protected since "
                         f"{e['hold']['date']}, not a drop]")
            if e.get("insurance"):
                flag += (f" [INSURANCE — cover for "
                         f"{e['insurance']}, not a drop]")
            flag += fmt_contingent(e)
            print(f"{e['name']} ({e['pos']},{e['team']})"
                  f"{injury_tag(e)} [{e['role']}] "
                  f"vol {fmt_volumes(e['volumes'])} "
                  f"trend {e['trend']}{flag}")


if __name__ == "__main__":
    main()
