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
  3. Playoff schedule: W15-17 opponents from nflverse games.csv via
     fi.load_playoff_opponents — opponent names only, no invented
     matchup grades (G5 owns SOS weighting on the trade board).
  4. Drop cost: Wesley's lowest-volume bench player at/near the position,
     with his last-3 lines (Peterson/Bane lesson: price the drop side).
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

Usage:
  wire_board.py [--league <id>] [--me <user_id>] [--top N]
Defaults: snapusa 1320161122837368832 / Wesley 1264143735290081280.
"""
import argparse, csv, gzip, json, os, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fantasy_insights as fi
import trade_board as tb

SLEEPER = "https://api.sleeper.app/v1"
POSITIONS = ("QB", "RB", "WR", "TE")
HURT = tb.HURT  # Out/IR/Doubtful/Suspended: never suggest adding
BENEFICIARY_STATUSES = ("Out", "Doubtful", "IR", "Questionable")
VOLUME_WEIGHTS = (0.5, 0.75, 1.0)  # oldest -> newest of last 3 weeks
BENEFICIARY_BOOST = 1.25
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


def beneficiary_of(pid, players):
    """Name of an injured same-team/same-position starter ahead of pid,
    or None. "Ahead" = better (lower) Sleeper search_rank, or
    depth_chart_order 1 when present. Sleeper injury_status can be
    stale; the flag names the starter so chat verifies before acting."""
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
            best = (rank, o)
    if best is None:
        return None
    o = best[1]
    return f"{o.get('full_name')} [!{o.get('injury_status')}]"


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


def rank_candidates(candidates):
    """candidates: dicts with weighted_volume + beneficiary (name/None).
    Score = weighted volume, xBENEFICIARY_BOOST when flagged, x the
    NFL-motivation multiplier when present. Points never enter the
    score. Returns sorted desc with 'score' attached."""
    for c in candidates:
        c["score"] = (c["weighted_volume"]
                      * POS_SCALE.get(c.get("pos"), 1.0)
                      * (BENEFICIARY_BOOST if c.get("beneficiary")
                         else 1.0)
                      * c.get("motivation_mult", 1.0))
    return sorted(candidates, key=lambda c: -c["score"])


def pick_drop(bench, pos):
    """Lowest weighted-volume bench player at pos, else overall lowest.
    bench: dicts with pos + weighted_volume. None when bench empty."""
    if not bench:
        return None
    same = [b for b in bench if b["pos"] == pos]
    pool = same or bench
    return min(pool, key=lambda b: b["weighted_volume"])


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
        candidates.append({
            "pid": pid, "name": p.get("full_name") or pid, "pos": pos,
            "team": p.get("team"), "lines": lines,
            "weighted_volume": wv,
            "beneficiary": beneficiary_of(pid, players),
            "injury": p.get("injury_status") or "",
        })
    # NFL motivation needs the games feed; load it before ranking.
    # Degrade to no flag on any failure — never an invented record.
    team_records = {}
    try:
        games = fi.nflverse_paths(keys=["games"])["games"]
        team_records = load_team_records(games)
    except Exception:
        games = None
    for c in candidates:
        record = team_records.get(
            NFLVERSE_TEAM.get(c["team"], c["team"]))
        flag, mult = motivation_of(record, c["beneficiary"])
        c["motivation"] = flag
        c["motivation_mult"] = mult
        c["team_record"] = record
    ranked = rank_candidates(candidates)

    # Drop pool: my bench (not starters, not reserve/IR occupants).
    bench = []
    if mine:
        starters = set(str(p) for p in (mine.get("starters") or []))
        reserve = set(str(p) for p in (mine.get("reserve") or []))
        for pid in (mine.get("players") or []):
            pid = str(pid)
            if pid in starters or pid in reserve:
                continue
            p = players.get(pid) or {}
            if p.get("position") not in POSITIONS:
                continue
            lines = build_lines(pid, weekly_stats, p["position"])
            bench.append({
                "pid": pid, "name": p.get("full_name") or pid,
                "pos": p["position"], "team": p.get("team"),
                "lines": lines,
                "weighted_volume": weighted_volume(
                    [vol for _, _, vol in lines]),
            })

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
    kickoffs, playoff_opps = {}, {}
    try:
        if games is None:
            games = fi.nflverse_paths(keys=["games"])["games"]
        kickoffs = fi.load_game_kickoffs(games, week=nfl_week)
        playoff_opps, _missing = fi.load_playoff_opponents(
            games, [15, 16, 17])
    except Exception:
        pass  # degrade: drop-clock only, no invented schedule
    settings = league.get("settings") or {}
    clear_days = settings.get("waiver_clear_days", 2)
    run_minute = tb.WAIVER_RUN_MINUTE.get(str(a.league), 5)
    weekly_lbl = tb.clear_label(league)
    priority = tb.reset_waiver_priority(rosters, a.me)
    now_ms = int(time.time() * 1000)

    print(f"=== WIRE BOARD — {league.get('name')} (NFL Week {nfl_week}) ===")
    print("Ranked by recency-weighted volume (targets+carries, QB "
          "pass+rush att), beneficiary x1.25, NFL-motivation proxy "
          "(evaluating heir x1.10 / non-heir x0.95, rest-risk x0.92). "
          "Points shown, never rank.")
    print(f"Full-feed check: {len(feed_ids)} players in W{weeks[0]}-"
          f"W{weeks[-1]} stats feed, {len(ranked)} free agents with "
          f"volume. Waiver priority (reset order): #{priority}.")
    for i, c in enumerate(ranked[:a.top], 1):
        path = tb.acquisition_path(
            c["pid"], recent_drops, clear_days, now_ms,
            game_kickoffs=kickoffs,
            team=NFLVERSE_TEAM.get(c["team"], c["team"]),
            run_minute=run_minute)
        if path == "fa":
            tag = "[FA NOW — instant add, no priority cost]"
        else:
            eta = tb.claim_eta(
                c["pid"], recent_drops, clear_days, weekly_lbl, now_ms,
                game_kickoffs=kickoffs,
                team=NFLVERSE_TEAM.get(c["team"], c["team"]),
                run_minute=run_minute)
            tag = f"[CLAIM — {eta}; burns #{priority}]"
        bene = (f" [BENEFICIARY: {c['beneficiary']} out]"
                if c["beneficiary"] else "")
        motiv = ""
        if c.get("motivation") and c["motivation"] != "contending":
            w, l, t = c["team_record"]
            motiv = (f" [NFL {c['team']} {w}-{l}"
                     + (f"-{t}" if t else "")
                     + f" {c['motivation']} x{c['motivation_mult']:.2f}]")
        inj = f" [!{c['injury']}]" if c["injury"] else ""
        opps = playoff_opps.get(
            NFLVERSE_TEAM.get(c["team"], c["team"])) or []
        sched = (" W15-17: " + ", ".join(
            f"W{wk} {opp or 'BYE'}" for wk, opp in sorted(opps))
            if opps else "")
        drop = pick_drop(bench, c["pos"])
        if drop:
            # Dak-on-bye case: lowest-volume bench QB was still worth
            # more volume than the add. Name it, flag it, never hide it.
            costly = (" [DROP COSTS MORE VOLUME THAN ADD GAINS]"
                      if drop["weighted_volume"]
                      * POS_SCALE.get(drop["pos"], 1.0) > c["score"]
                      else "")
            drop_txt = (f" DROP {drop['name']} "
                        f"({drop['pos']},{drop['team']}) "
                        f"[{fmt_lines(drop['lines'])}]{costly}")
        else:
            drop_txt = " DROP (bench empty)"
        print(f"{i:2}. {c['name']} ({c['pos']},{c['team']}){inj} "
              f"score {c['score']:.1f} (wvol {c['weighted_volume']:.1f}) "
              f"[{fmt_lines(c['lines'])}]{bene}{motiv} {tag}{sched} "
              f"|{drop_txt}")


if __name__ == "__main__":
    main()
