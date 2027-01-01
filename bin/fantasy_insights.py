#!/usr/bin/env python3
"""fantasy_insights.py — G1-G10 advanced analytics for Wesley's trade desk.

Companion to bin/trade_board.py. All analytics are PURE functions (no
network at import time) so the golden tests can pin them with fixtures.
Network lives in fetch_* helpers; nflverse bulk files are cached under
~/workspace/goals/fantasy-football-2026-season-monitoring/hidden_files/nflverse/
with a 24h TTL.

Feature map:
  G1 usage-gap radar        usage_gaps()        <- nflverse stats+snap counts
  G2 manager trade profiles trade_profiles()    <- Sleeper transactions
  G3 trending velocity      trending_velocity() <- ONE Sleeper trending/add
       call per scan; velocity derived from timestamped snapshot history
  G4 playoff-odds Monte Carlo simulate_playoffs() <- records + schedules
  G5 playoff-week weighting playoff_multipliers() <- nflverse games.csv + defense
  G6 handcuff leverage map  handcuff_map()      <- nflverse depth charts
  G7 schedule-luck audit    schedule_luck()     <- Sleeper matchups
  G8 roster-clog audit      clog_audit()        <- bench + G1/G6 context
  G9 bye-crater forecast    bye_craters()       <- FantasyPros byes
  G10 betting cross-check   fetch_week_odds() + start_sit_signals()
                            <- ESPN core API (DraftKings, game-level only)
  E15 IR stash hunt         ir_stash_candidates() + ir_stash_mode()
                            <- wire scan for IR/Out free agents worth
                               stashing in an open IR slot

Rules: read-only everything; never fake data — every fetch helper raises
on failure and every caller prints a clearly-marked degraded line.
Route participation is NOT available in any free source (checked nflverse,
ftn_charting, PFR — paywalled at PFF); target_share + air_yards_share +
offense_pct are used as the route proxies and routes are labeled
unavailable, never synthesized.
"""
import argparse
import csv
import gzip
import json
import math
import os
import random
import re
import sys
import time
import urllib.request
import urllib.error
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

SLEEPER = "https://api.sleeper.app/v1"
ESPN_CORE = "https://sports.core.api.espn.com/v2/sports/football/leagues/nfl"
NFLVERSE = {
    "stats": ("https://github.com/nflverse/nflverse-data/releases/download/"
              "stats_player/stats_player_week_2026.csv.gz"),
    "snaps": ("https://github.com/nflverse/nflverse-data/releases/download/"
              "snap_counts/snap_counts_2026.csv"),
    "depth": ("https://github.com/nflverse/nflverse-data/releases/download/"
              "depth_charts/depth_charts_2026.csv"),
    "games": ("https://github.com/nflverse/nflverse-data/releases/download/"
              "schedules/games.csv.gz"),
}
GOAL_DIR = os.path.expanduser(
    "~/workspace/goals/fantasy-football-2026-season-monitoring")
CACHE_DIR = os.path.join(GOAL_DIR, "hidden_files", "nflverse")
UA = {"User-Agent": "fantasy-insights/1.0"}

# ---------------------------------------------------------------- shared

def def_display_name(pid, players):
    """#29: readout name for team defenses.

    Sleeper stores DEFs with full_name=None and the team abbrev as the
    player_id, so bare `full_name or pid` renders "SF" — a roster readout
    built on that surfaced as "DEF: empty — you have no defense rostered"
    in chat (2026-10-06, Wesley caught it). A DEF now renders as
    "San Francisco 49ers DEF", never as a bare abbrev or missing.
    """
    p = (players or {}).get(str(pid))
    if not isinstance(p, dict):
        return str(pid)
    if p.get("position") == "DEF" and not p.get("full_name"):
        nm = (f"{p.get('first_name') or ''} "
              f"{p.get('last_name') or ''}").strip()
        return f"{nm} DEF" if nm else str(pid)
    return p.get("full_name") or str(pid)


def norm_name(n):
    n = (n or "").lower().replace(".", "").replace("'", "").replace("-", " ")
    n = re.sub(r"\s+(jr|sr|ii|iii|iv|v)$", "", n)
    return re.sub(r"\s+", " ", n).strip()


def fetch_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def download(url, dest, timeout=120):
    """Download a URL to dest. Raises on failure (caller degrades)."""
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r, \
            open(dest, "wb") as fh:
        fh.write(r.read())


def nflverse_paths(cache_dir=CACHE_DIR, ttl_hours=24, keys=None):
    """Ensure nflverse bulk files are cached; download when stale/missing.

    Returns {key: path}. Raises RuntimeError listing what failed — the
    caller must degrade, never fake.
    """
    os.makedirs(cache_dir, exist_ok=True)
    names = {"stats": "stats_player_week_2026.csv.gz",
             "snaps": "snap_counts_2026.csv",
             "depth": "depth_charts_2026.csv",
             "games": "games.csv.gz"}
    out, failed = {}, []
    for key in (keys or names):
        dest = os.path.join(cache_dir, names[key])
        stale = (not os.path.exists(dest) or
                 time.time() - os.path.getmtime(dest) > ttl_hours * 3600)
        if stale:
            try:
                download(NFLVERSE[key], dest)
            except Exception as e:  # noqa: BLE001 - reported, not hidden
                failed.append(f"{key}: {e}")
                if os.path.exists(dest):
                    out[key] = dest  # fall back to the stale copy
                continue
        out[key] = dest
    if failed and len(out) < len(keys or names):
        raise RuntimeError("nflverse fetch failed: " + "; ".join(failed))
    return out


# ---------------------------------------------------------------- G1 usage-gap radar

def ppr_points(row):
    """Half/full-PPR-ish fantasy points from nflverse component columns.

    Formula (documented, fixed): passing yds/25 + 4*passTD - 2*INT;
    rushing yds/10 + 6*rushTD - 2*fumblesLost; receiving rec + yds/10 +
    6*recTD - 2*fumblesLost; +2 per 2pt conversion. Return-game and kicking
    points excluded (skill-position radar only).
    """
    def f(k):
        try:
            return float(row.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0
    pts = (f("passing_yards") / 25 + 4 * f("passing_tds")
           - 2 * f("passing_interceptions"))
    pts += (f("rushing_yards") / 10 + 6 * f("rushing_tds")
            - 2 * f("rushing_fumbles_lost"))
    pts += (f("receptions") + f("receiving_yards") / 10
            + 6 * f("receiving_tds") - 2 * f("receiving_fumbles_lost"))
    pts += 2 * (f("passing_2pt_conversions") + f("rushing_2pt_conversions")
                + f("receiving_2pt_conversions"))
    return pts


def load_usage(stats_gz, snaps_csv):
    """Aggregate nflverse weekly stats + snap counts per player.

    Returns {nkey: dict} with nkey=(norm_name, team, pos); team = most
    recent week seen. Fields: games, targets, target_share, air_yards_share,
    wopr, carries, tds, pts (PPR), offense_pct (avg), team, last_week,
    last_touches, last_snap, last_pts, prev_snap (avg snap share over the
    games before the most recent one — the snap-cliff baseline), snap_n
    (games of snap history).
    """
    agg = {}

    def key_of(name, team, pos):
        return (norm_name(name), team, pos)

    def get(k):
        return agg.setdefault(k, {
            "games": 0, "targets": 0.0, "ts": 0.0, "ays": 0.0, "wopr": 0.0,
            "carries": 0.0, "tds": 0.0, "pts": 0.0, "rec_yards": 0.0,
            "air_yards": 0.0, "snap_sum": 0.0, "snap_n": 0, "week": 0,
            "team": "", "name": "", "pos": "", "last_week": 0,
            "last_touches": 0.0, "last_snap": 0.0, "last_pts": 0.0})

    def num(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    opener = gzip.open if str(stats_gz).endswith(".gz") else open
    with opener(stats_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            if not _reg_game_row(r):
                continue
            pos = r.get("position")
            if pos not in ("QB", "RB", "WR", "TE"):
                continue
            k = key_of(r.get("player_display_name"), r.get("team"), pos)
            a = get(k)
            a["games"] += 1
            a["targets"] += num(r.get("targets"))
            a["ts"] += num(r.get("target_share"))
            a["ays"] += num(r.get("air_yards_share"))
            a["wopr"] += num(r.get("wopr"))
            a["carries"] += num(r.get("carries"))
            a["tds"] += (num(r.get("passing_tds")) + num(r.get("rushing_tds"))
                         + num(r.get("receiving_tds")))
            a["pts"] += ppr_points(r)
            a["rec_yards"] += num(r.get("receiving_yards"))
            a["air_yards"] += num(r.get("receiving_air_yards"))
            try:
                wk = int(r.get("week") or 0)
            except (TypeError, ValueError):
                wk = 0
            if wk >= a["week"]:
                a["week"] = wk
                a["team"] = r.get("team") or a["team"]
            if wk >= a["last_week"]:
                a["last_week"] = wk
                a["last_touches"] = num(r.get("carries")) + num(r.get("targets"))
                a["last_pts"] = ppr_points(r)
            a["name"] = r.get("player_display_name") or a["name"]
            a["pos"] = pos
    with open(snaps_csv) as fh:
        for r in csv.DictReader(fh):
            if not _reg_game_row(r):
                continue
            pos = r.get("position")
            if pos not in ("QB", "RB", "WR", "TE"):
                continue
            k = key_of(r.get("player"), r.get("team"), pos)
            a = agg.get(k)
            if a is None:
                continue
            a["snap_sum"] += num(r.get("offense_pct"))
            a["snap_n"] += 1
            try:
                _wk = int(r.get("week") or 0)
            except (TypeError, ValueError):
                _wk = 0
            if _wk >= a["last_week"]:
                a["last_week"] = _wk
                a["last_snap"] = num(r.get("offense_pct"))
    out = {}
    for k, a in agg.items():
        g = max(a["games"], 1)
        # Prior-game snap average: the snap-cliff baseline. snap_sum
        # includes the most recent game's row, so subtract last_snap and
        # divide by the remaining rows; <2 snap games means no baseline.
        _prev = ((a["snap_sum"] - a["last_snap"]) / (a["snap_n"] - 1)
                 if a["snap_n"] >= 2 else 0.0)
        out[k] = {
            "name": a["name"], "pos": a["pos"], "team": a["team"],
            "games": a["games"],
            "targets_pg": a["targets"] / g,
            "target_share": a["ts"] / g,
            "air_yards_share": a["ays"] / g,
            "wopr": a["wopr"] / g,
            "carries_pg": a["carries"] / g,
            "tds_pg": a["tds"] / g,
            "ppg": a["pts"] / g,
            "offense_pct": (a["snap_sum"] / a["snap_n"]) if a["snap_n"] else 0.0,
            "racr": (a["rec_yards"] / a["air_yards"]) if a["air_yards"] else 0.0,
            "last_week": a["last_week"],
            "last_touches": a["last_touches"],
            "last_snap": round(a["last_snap"], 2),
            "last_pts": round(a["last_pts"], 1),
            "prev_snap": round(_prev, 2),
            "snap_n": a["snap_n"],
        }
    return out


def expected_ppg(u):
    """Usage-implied PPR points/game (transparent linear proxies).

    WR/TE: routes aren't available free anywhere (verified), so wopr
    (1.5*target_share + 0.7*air_yards_share) is the route proxy.
    RB: carries + targets proxy the role. Calibrated so a mid WR2 (~13%
    target share) implies ~10 ppg and a bellcow RB (~18 carries + 3.5
    targets) implies ~18 ppg.
    """
    if u["pos"] in ("WR", "TE"):
        return 2.5 + 22.0 * u["wopr"]
    if u["pos"] == "RB":
        return 0.5 + 0.7 * u["carries_pg"] + 1.4 * u["targets_pg"]
    return u["ppg"]  # QBs not modeled


# G1 thresholds (tuned so only real divergences flag, not noise)
G1_MIN_GAMES = 2
G1_BUYLOW_GAP = 3.5    # usage implies >=3.5 ppg more than actual
G1_SELLHIGH_GAP = 4.0  # actual >=4.0 ppg above usage-implied
G1_BUYLOW_TARGETS = 5.0   # targets/game floor (role is real)
G1_BUYLOW_CARRIES = 10.0  # carries/game floor for RBs
G1_TD_DEPENDENT = 0.6     # tds/game marking a TD-dependent profile


def usage_gaps(usage, min_games=G1_MIN_GAMES):
    """Split usage-tracked players into buy-low / sell-high lists.

    buy-low: elite usage (targets/carries + air yards) with poor output —
    positive TD/yardage regression candidate. sell-high: TD-inflated
    output on thin usage — negative regression candidate. Returns
    (buy_lows, sell_highs), each a list of dicts sorted by gap desc.
    """
    buys, sells = [], []
    for nkey, u in usage.items():
        if u["games"] < min_games or u["pos"] not in ("RB", "WR", "TE"):
            continue
        exp = expected_ppg(u)
        gap = exp - u["ppg"]  # positive = underperforming usage
        base = {"nkey": nkey, "name": u["name"], "pos": u["pos"],
                "team": u["team"], "games": u["games"],
                "ppg": round(u["ppg"], 1), "exp": round(exp, 1),
                "gap": round(gap, 1),
                "ts": round(u["target_share"], 3),
                "ays": round(u["air_yards_share"], 3),
                "snap": round(u["offense_pct"], 2)}
        if u["pos"] in ("WR", "TE"):
            role_ok = u["targets_pg"] >= G1_BUYLOW_TARGETS
        else:
            role_ok = u["carries_pg"] >= G1_BUYLOW_CARRIES
        if gap >= G1_BUYLOW_GAP and role_ok:
            note = (f"yards lag air yards (racr {u['racr']:.2f})"
                    if u["pos"] in ("WR", "TE") and u["racr"] < 0.75
                    else "usage without production")
            buys.append(dict(base, note=note))
        elif gap <= -G1_SELLHIGH_GAP and u["tds_pg"] >= G1_TD_DEPENDENT:
            thin = (u["target_share"] < 0.20 if u["pos"] in ("WR", "TE")
                    else u["targets_pg"] + u["carries_pg"] < 14)
            if thin or u["tds_pg"] >= 1.0:
                sells.append(dict(base, note="TD-inflated on thin usage"))
    buys.sort(key=lambda d: -d["gap"])
    sells.sort(key=lambda d: d["gap"])
    return buys, sells

# Last-game role shield (2026-10-19 Perine post-mortem): a bench player with
# ~zero FantasyCalc value but a live role in his most recent game must not be
# named as a waiver DROP. The G1 buy-low role floor is a season average
# (10 carries/game for RBs), so a Week-5 timeshare breakout (Perine: 14
# carries/68 yds + TD, 52% snaps) fell through every protection and the
# board recommended dropping him twice — Wesley corrected it in chat.
RECENT_ROLE_TOUCHES = 8    # last-game carries+targets implying a live role
RECENT_ROLE_SNAP = 0.40    # last-game offensive snap share implying a live role
RECENT_ROLE_WEEKS_AGO = 2  # shield expires after this many weeks without a game


def recent_role_shield(usage, nfl_week, max_weeks_ago=RECENT_ROLE_WEEKS_AGO):
    """{nkey} whose most recent nflverse week shows a live role (G1 add-on).

    Live role = last-game touches >= RECENT_ROLE_TOUCHES or snap share >=
    RECENT_ROLE_SNAP, pos in (RB, WR, TE), games >= G1_MIN_GAMES, and the
    game was within max_weeks_ago of nfl_week (the 2-week window covers one
    bye week). Injury status is NOT checked here — the call site applies
    the same injured-player veto as G1 (an Out/IR player whose last game
    was big is a stale signal, not a live role).
    """
    out = set()
    for nkey, u in (usage or {}).items():
        if u.get("pos") not in ("RB", "WR", "TE"):
            continue
        if (u.get("games") or 0) < G1_MIN_GAMES:
            continue
        lw = u.get("last_week") or 0
        if lw < nfl_week - max_weeks_ago:
            continue
        if (u.get("last_touches") or 0) >= RECENT_ROLE_TOUCHES or \
           (u.get("last_snap") or 0) >= RECENT_ROLE_SNAP:
            out.add(nkey)
    return out

# Snap-cliff avoid (2026-11-24 Dobbins lesson, second half): a free agent
# whose last-game snap share collapsed while his earlier role was real is
# a stale-value trap, not a find — Dobbins sat at FC 168 with snaps
# 36% -> 1% after Coleman took the Denver job, and the board suggested
# ADD Dobbins. A cliff is last-game snaps <= 5% after a >= 20% prior-game
# average, with >= 3 games of snap history (last + 2 prior) and the game
# within 2 weeks (one bye). A bench player who never had a role (low
# prior average) or a one-game cameo (no history) never trips it. A
# mid-game injury exit can trip it too, but the HURT veto already excludes
# those players from suggestions, so the cliff only bites healthy
# role-losers. QBs included: a benched starter reads the same way
# (Winston/Mariota/Shedeur all trip it on the W13 scan).
SNAP_CLIFF_LAST = 0.05    # last-game offensive snap share at/below this
SNAP_CLIFF_PRIOR = 0.20   # prior-game average snap share at/above this
SNAP_CLIFF_MIN_SNAPS = 3  # games of snap history (last + 2 prior)


def snap_cliff(u, nfl_week, max_weeks_ago=RECENT_ROLE_WEEKS_AGO):
    """True when a usage row shows a collapsed last-game role (G1 add-on).

    Mirror of recent_role_shield's window and games floor, inverted: the
    role was real (prior-game snap average >= SNAP_CLIFF_PRIOR over
    >= SNAP_CLIFF_MIN_SNAPS games) and the most recent game lost it
    (last_snap <= SNAP_CLIFF_LAST). Missing prev_snap/snap_n (rows built
    before the fields existed) read as 0 and fail the gate — never a
    crash, never a guess. K/DEF have no usage rows, so they never trip.
    """
    if not u:
        return False
    if u.get("pos") not in ("QB", "RB", "WR", "TE"):
        return False
    if (u.get("snap_n") or 0) < SNAP_CLIFF_MIN_SNAPS:
        return False
    if (u.get("last_week") or 0) < nfl_week - max_weeks_ago:
        return False
    return ((u.get("last_snap") or 0) <= SNAP_CLIFF_LAST
            and (u.get("prev_snap") or 0) >= SNAP_CLIFF_PRIOR)

# ---------------------------------------------------------------- G2 manager trade profiles

def trade_profiles(trades, ppos_of, pval_of, rid2name):
    """Model each manager's trade behavior from completed trades.

    trades: [{round, adds: {pid: receiving_rid}, drops: {pid: sending_rid}}]
    Returns {rid: {name, n_trades, rounds, acquired_pos, sent_pos,
    net_value, partners, first_round, last_round}}. net_value = value
    acquired - value sent (positive = wins the value ledger).
    """
    prof = {}
    for t in trades:
        adds, drops = t.get("adds") or {}, t.get("drops") or {}
        # value each side received
        recv_val = {}
        for pid, rid in adds.items():
            rid = str(rid)
            recv_val[rid] = recv_val.get(rid, 0) + (pval_of(str(pid)) or 0)
        for rid in recv_val:
            p = prof.setdefault(str(rid), {
                "name": rid2name.get(str(rid), str(rid)), "n_trades": 0,
                "rounds": [], "acquired_pos": {}, "sent_pos": {},
                "net_value": 0, "partners": set()})
            p["n_trades"] += 1
            p["rounds"].append(t.get("round"))
        for pid, rid in adds.items():
            rid = str(rid)
            pos = ppos_of(str(pid)) or "?"
            d = prof[rid]["acquired_pos"]
            d[pos] = d.get(pos, 0) + 1
        for pid, rid in drops.items():
            rid = str(rid)
            if rid not in prof:
                continue  # drops-only side of a multi-team deal edge
            pos = ppos_of(str(pid)) or "?"
            d = prof[rid]["sent_pos"]
            d[pos] = d.get(pos, 0) + 1
        # partners: everyone else in this deal
        rids = {str(r) for r in list(adds.values()) + list(drops.values())}
        for rid in rids:
            if rid in prof:
                prof[rid]["partners"] |= (rids - {rid})
        # net value: acquired minus sent per roster
        sent_val = {}
        for pid, rid in drops.items():
            rid = str(rid)
            sent_val[rid] = sent_val.get(rid, 0) + (pval_of(str(pid)) or 0)
        for rid in rids:
            if rid in prof:
                prof[rid]["net_value"] += (recv_val.get(rid, 0)
                                           - sent_val.get(rid, 0))
    for p in prof.values():
        p["partners"] = sorted(p["partners"])
        p["first_round"] = min(p["rounds"]) if p["rounds"] else None
        p["last_round"] = max(p["rounds"]) if p["rounds"] else None
    return prof


def profile_line(p):
    """One-line human summary of a manager profile."""
    def top(d):
        return max(d, key=d.get) if d else "-"
    timing = ""
    if p["first_round"] is not None:
        timing = (f", first r{p['first_round']}, last r{p['last_round']}")
    return (f"{p['name']}: {p['n_trades']} trade(s){timing}; "
            f"buys {top(p['acquired_pos'])}, sells {top(p['sent_pos'])}; "
            f"net value {p['net_value']:+.0f}")


# ---------------------------------------------------------------- G3 trending velocity

# Wesley's rule: exactly ONE Sleeper call per scan. Velocity is derived
# from our own timestamped snapshot history, not from extra lookback
# windows — the previous three-window design made 3 calls per scan.
G3_HEATING = 2.0   # trailing-24h adds >= 2x the previous scan's 24h
G3_COOLING = 0.5   # trailing-24h adds <= half the previous scan's 24h
G3_SNAP_PATH = os.path.join(GOAL_DIR, "hidden_files",
                            "trending_snapshots.json")
G3_MAX_SNAPS = 40


def fetch_trending():
    """The single allowed trending call per scan: 24h add counts.

    Returns the raw Sleeper list [{player_id, count}]. Raises on failure —
    the caller prints a marked degraded line, never fakes velocity.
    """
    return fetch_json(
        f"{SLEEPER}/players/nfl/trending/add?lookback_hours=24&limit=25")


def load_trend_snapshots(path=G3_SNAP_PATH):
    """[ {ts, counts} ] oldest-first; [] when none exist (never crashes)."""
    try:
        with open(path) as fh:
            snaps = json.load(fh)
    except (OSError, ValueError):
        return []
    return [s for s in snaps
            if isinstance(s, dict) and "ts" in s and "counts" in s]


def save_trend_snapshot(counts, ts=None, path=G3_SNAP_PATH):
    """Append {ts, counts} to the snapshot history (atomic, capped).

    Returns the full history list. Call AFTER a successful scan so the
    next scan has a baseline to measure velocity against.
    """
    snaps = load_trend_snapshots(path)
    snaps.append({"ts": ts if ts is not None else time.time(),
                  "counts": counts})
    snaps = snaps[-G3_MAX_SNAPS:]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(snaps, fh)
    os.replace(tmp, path)
    return snaps


def trending_velocity(current, prev, players, rostered):
    """Classify free-agent add velocity from snapshot history.

    current: {pid: adds over the last 24h} — this scan's single call.
    prev: the most recent prior snapshot {ts, counts} or None.
    accel = (adds over the trailing 24h now) / (adds over the trailing
    24h ending at the previous scan) — both windows are trailing-24h, so
    the ratio is a clean velocity read with no window-size math. A prior
    snapshot less than an hour old overlaps too much to be a baseline;
    no prior snapshot, or the player absent from it (or at zero there),
    -> NEW. No honest acceleration exists there and one is never faked.
    Returns [{sid, name, pos, c24, accel, base, tag}], tag in {NEW,
    HEATING, COOLING, STEADY}, new/heating first.
    """
    gap_h = None
    if prev:
        try:
            gap_h = (time.time() - float(prev["ts"])) / 3600.0
        except (TypeError, ValueError):
            gap_h = None
    prev_counts = (prev or {}).get("counts") or {}
    baseline_ok = gap_h is not None and gap_h >= 1.0
    out = []
    for pid, c24 in (current or {}).items():
        if pid in rostered:
            continue
        p = players.get(pid, {}) if isinstance(players, dict) else {}
        pos = (p.get("position") or "?") if isinstance(p, dict) else "?"
        prev_c = prev_counts.get(pid)
        if (baseline_ok and prev_c is not None
                and float(prev_c) > 0 and (c24 or 0) > 0):
            accel = round(float(c24) / float(prev_c), 2)
            base = f"prev {gap_h:.0f}h"
            if accel >= G3_HEATING:
                tag = "HEATING"
            elif accel <= G3_COOLING:
                tag = "COOLING"
            else:
                tag = "STEADY"
        elif (baseline_ok and prev_c is not None and float(prev_c) > 0
                and not (c24 or 0)):
            accel, base, tag = 0.0, f"prev {gap_h:.0f}h", "COOLING"
        else:
            accel, base, tag = None, "—", "NEW"
        out.append({"sid": pid,
                    "name": def_display_name(pid, players),
                    "pos": pos, "c24": c24 or 0,
                    "accel": accel, "base": base, "tag": tag})
    _rank = {"NEW": 0, "HEATING": 1, "STEADY": 2, "COOLING": 3}
    out.sort(key=lambda d: (_rank[d["tag"]], -(d["accel"] or 0), -d["c24"]))
    return out


def _reg_game_row(r):
    """True for regular-season rows in both nflverse layouts.

    games.csv (schedules) uses `game_type`; player_stats uses
    `season_type`. Checking both is what makes the playoff-schedule
    and ESPN-game readers see the schedule at all.
    """
    return (r.get("season_type") or r.get("game_type")) == "REG"


# Fixed 2026 NFL team universe. load_playoff_opponents must NOT derive the
# universe from the data: a playoff week missing from the file would turn
# into 32 phantom byes. Weeks with no schedule rows are unsupported.
NFL_TEAMS = frozenset(
    "ARI ATL BAL BUF CAR CHI CIN CLE DAL DEN DET GB HOU IND JAX KC LV LAC "
    "LAR MIA MIN NE NO NYG NYJ PHI PIT SF SEA TB TEN WAS".split())


# ---------------------------------------------------------------- FC value-delta snapshots
# (2026-10-10: the Oct 9 Deebo lesson). FantasyCalc reprices redraft values
# intraday on news — Kamara's value cratered between the 8:19am board and
# the afternoon reprice, flipping a swap row's fairness read from EXCELLENT
# (~1% light) to FAIR (~11% light). The 30-day trend (E7) can't see
# same-day moves, so the board keeps its own per-settings value snapshot
# and flags any chip in a swap row whose value moved materially since the
# previous board run. Timestamped, fail-silent, local-only.
FC_VALUE_SNAP_PATH = os.path.join(GOAL_DIR, "hidden_files",
                                  "fc_value_snapshots.json")
FC_VALUE_MIN_ENTRIES = 100   # save guard: refuse a degenerate FC pull.
# (Live FC redraft pulls run ~197 entries for 2QB/14-team/1.0 PPR, so
# this sits well below a healthy pull and far above a failed one.)
FC_DELTA_FRAC = 0.10         # |relative move| >= 10% gets a PRICE tag
FC_SNAP_MAX_AGE = 7 * 86400  # older baselines are stale; tag nothing


def load_fc_value_snapshot(path=FC_VALUE_SNAP_PATH):
    """{settings_key: {"ts": float, "values": {sid: value}}}; {} when the
    file is missing or corrupt (never crashes — a missing baseline just
    means no PRICE tags this run)."""
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for key, snap in data.items():
        if (isinstance(snap, dict) and isinstance(snap.get("values"), dict)
                and isinstance(snap.get("ts"), (int, float))):
            out[key] = snap
    return out


def save_fc_value_snapshot(settings_key, fval, ts=None, path=FC_VALUE_SNAP_PATH):
    """Record this run's {sid: value} as the baseline for the next run's
    delta flags. Refuses to save a degenerate pull (fewer than
    FC_VALUE_MIN_ENTRIES entries) so a failed FC fetch can never clobber
    the baseline with garbage. Returns True when saved."""
    values = {str(sid): v for sid, v in (fval or {}).items()
              if v and float(v) > 0}
    if len(values) < FC_VALUE_MIN_ENTRIES:
        return False
    snaps = load_fc_value_snapshot(path)
    snaps[settings_key] = {"ts": ts if ts is not None else time.time(),
                           "values": values}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(snaps, fh)
    os.replace(tmp, path)
    return True


def fc_value_deltas(settings_key, fval, path=FC_VALUE_SNAP_PATH, now=None):
    """{sid: relative delta} for players whose FantasyCalc value moved by
    >= FC_DELTA_FRAC since the previous board run's snapshot.

    The baseline must exist, be for this settings key, and be no older
    than FC_SNAP_MAX_AGE — otherwise {} (no honest baseline, no flags).
    fval is {sid: value}; sids absent from either side are skipped.
    delta = (new - old) / old, signed.
    """
    snaps = load_fc_value_snapshot(path)
    snap = snaps.get(settings_key)
    if not snap:
        return {}
    now = time.time() if now is None else now
    if now - float(snap["ts"]) > FC_SNAP_MAX_AGE:
        return {}
    old = snap["values"]
    out = {}
    for sid, new_v in (fval or {}).items():
        sid = str(sid)
        old_v = old.get(sid)
        if not old_v or not new_v:
            continue
        try:
            d = (float(new_v) - float(old_v)) / float(old_v)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if abs(d) >= FC_DELTA_FRAC:
            out[sid] = round(d, 3)
    return out


# ---------------------------------------------------------------- G4 playoff-odds Monte Carlo

def simulate_playoffs(records, schedule, playoff_teams, sims=2000, seed=7,
                      pfpg=None):
    """Monte Carlo rest-of-season -> playoff probability per roster.

    records: {rid: (w, l, t)} current. schedule: {rid: [opp_rid, ...]}
    remaining games (each game listed once per team; deduped internally).
    pfpg: {rid: points-for/game} optional — win prob via logistic on the
    scoring gap; without it, regressed win% is the strength proxy.
    Returns {rid: (play_prob, exp_wins)}. Seeded -> deterministic.
    """
    rng = random.Random(seed)
    rids = [str(r) for r in records]
    # dedupe games: schedule lists each game twice (once per team)
    games = set()
    for rid, opps in schedule.items():
        for o in opps:
            a, b = str(rid), str(o)
            if a != b:
                games.add(tuple(sorted((a, b))))
    games = sorted(games)

    def strength(rid):
        w, l, t = records.get(rid, (0, 0, 0))
        g = w + l + t
        if pfpg and pfpg.get(rid):
            return ("pts", pfpg[rid])
        return ("pct", (w + 1.5) / (g + 3) if g else 0.5)

    def win_prob(a, b):
        ka, sa = strength(a)
        kb, sb = strength(b)
        if ka == "pts":
            return 1.0 / (1.0 + math.exp(-(sa - sb) / 20.0))
        return sa / (sa + sb) if (sa + sb) else 0.5

    made = {r: 0 for r in rids}
    tot_w = {r: 0.0 for r in rids}
    for _ in range(sims):
        wins = {r: float(records.get(r, (0, 0, 0))[0]) for r in rids}
        for a, b in games:
            if rng.random() < win_prob(a, b):
                wins[a] += 1
            else:
                wins[b] += 1
        # rank: wins desc, then pfpg desc, then random (stable via rng)
        order = sorted(rids, key=lambda r: (
            -wins[r], -(pfpg.get(r, 0) if pfpg else 0), rng.random()))
        for r in order[:max(playoff_teams, 0)]:
            made[r] += 1
        for r in rids:
            tot_w[r] += wins[r]
    return {r: (made[r] / sims, tot_w[r] / sims) for r in rids}


def fetch_remaining_schedule(league_id, nfl_week, last_week=18):
    """{rid: [opp_rid,...]} for weeks nfl_week..last_week + {rid: pfpg}.

    Sleeper publishes future matchups with matchup_id set, so the
    remaining schedule is known. Past weeks' points come from the
    matchups endpoints (completed weeks only).

    last_week MUST be the last regular-season week (playoff_week_start
    - 1): Sleeper publishes matchups for playoff weeks too, and any
    playoff week ingested here is simulated as a regular-season game
    by callers (#23). Callers: always pass last_week=pstart - 1.
    """
    sched, pf, played = {}, {}, {}
    for wk in range(nfl_week, last_week + 1):
        try:
            ms = fetch_json(f"{SLEEPER}/league/{league_id}/matchups/{wk}")
        except Exception:  # noqa: BLE001 - a missing future week is normal
            continue
        by_mid = {}
        for m in ms:
            by_mid.setdefault(m.get("matchup_id"), []).append(m)
        for mid, pair in by_mid.items():
            if len(pair) != 2:
                continue
            a, b = str(pair[0]["roster_id"]), str(pair[1]["roster_id"])
            sched.setdefault(a, []).append(b)
            sched.setdefault(b, []).append(a)
    for wk in range(1, nfl_week):
        try:
            ms = fetch_json(f"{SLEEPER}/league/{league_id}/matchups/{wk}")
        except Exception:  # noqa: BLE001 - skip weeks that fail
            continue
        for m in ms:
            rid = str(m.get("roster_id"))
            pts = m.get("points") or 0
            pf[rid] = pf.get(rid, 0) + pts
            played[rid] = played.get(rid, 0) + 1
    pfpg = {r: pf[r] / played[r] for r in pf if played.get(r)}
    return sched, pfpg


def posture_for(prob):
    """Contender/pretender posture from playoff probability."""
    if prob >= 0.60:
        return "CONTENDER — win-now: pay up for certainty"
    if prob >= 0.30:
        return "BUBBLE — balanced: fill lineup needs, keep flexibility"
    return "LONGSHOT — stop buying: develop youth, sell vets for keepers"

# ---------------------------------------------------------------- G5 playoff-week schedule weighting

def load_game_kickoffs(games_gz, season="2026", week=None):
    """{team: kickoff epoch ms} for one regular-season week.

    nflverse games.csv `gameday` + `gametime` are Eastern time; parsed as
    America/New_York so DST is handled, never a fixed offset (the 09:30
    London game and the 20:15 night games all land on their true instant).
    A team with no row that week (bye) is absent — absent means "no game",
    never a phantom kickoff. Raises on an unreadable file; the caller
    degrades (drop-clock-only waiver path), never fakes a schedule.
    """
    out = {}
    opener = gzip.open if str(games_gz).endswith(".gz") else open
    with opener(games_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            if not _reg_game_row(r) or str(r.get("season") or "") != str(season):
                continue
            try:
                wk = int(r.get("week") or 0)
            except (TypeError, ValueError):
                continue
            if week is not None and wk != int(week):
                continue
            day = (r.get("gameday") or "").strip()
            tm = (r.get("gametime") or "").strip()
            if not day or not tm:
                continue
            try:
                hh, mm = (int(x) for x in tm.split(":")[:2])
                dt = datetime.strptime(day, "%Y-%m-%d").replace(
                    hour=hh, minute=mm,
                    tzinfo=ZoneInfo("America/New_York"))
            except (ValueError, TypeError):
                continue
            ms = int(dt.timestamp() * 1000)
            for t in (r.get("away_team"), r.get("home_team")):
                if t:
                    out[t] = ms
    return out


def load_playoff_opponents(games_gz, playoff_weeks, season="2026"):
    """{(team): [(week, opp_or_None)]} + [playoff weeks with no schedule rows].

    opp None = bye that week (devastating in a playoff week). Rows are
    filtered to `season` — the cached games.csv spans 1999-2026 and mixing
    seasons blends 28 years of slates into one. The team universe is the
    fixed 32-team NFL set, never the teams seen in the file — deriving it
    from data turns a missing week into 32 phantom byes. A playoff week
    with no schedule rows is returned as unsupported; the caller must
    degrade for it, never claim byes.
    """
    opps, played = {}, {}
    opener = gzip.open if str(games_gz).endswith(".gz") else open
    with opener(games_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            if not _reg_game_row(r) or str(r.get("season") or "") != season:
                continue
            try:
                wk = int(r.get("week") or 0)
            except (TypeError, ValueError):
                continue
            if wk not in playoff_weeks:
                continue
            a, h = r.get("away_team"), r.get("home_team")
            if not a or not h:
                continue
            opps.setdefault(a, []).append((wk, h))
            opps.setdefault(h, []).append((wk, a))
            played.setdefault(wk, set()).update((a, h))
    missing = [wk for wk in playoff_weeks if not played.get(wk)]
    for wk in playoff_weeks:
        if wk in missing:
            continue  # unsupported week: no bye claims, period
        idle = NFL_TEAMS - played[wk]
        for t in idle:
            opps.setdefault(t, []).append((wk, None))
    return opps, missing


def defensive_strength(stats_gz):
    """Fantasy points allowed per game by (defense team, position).

    Built from 2026 nflverse player-week rows: a defense's number is the
    PPR points its opponents' players at that position scored, per game.
    Returns {(defteam, pos): allowed_pg}.
    """
    allowed, games = {}, {}
    opener = gzip.open if str(stats_gz).endswith(".gz") else open
    with opener(stats_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            if not _reg_game_row(r):
                continue
            pos = r.get("position")
            if pos not in ("QB", "RB", "WR", "TE"):
                continue
            d = r.get("opponent_team")
            if not d:
                continue
            key = (d, pos)
            allowed[key] = allowed.get(key, 0.0) + ppr_points(r)
            games[d] = games.get(d, set())
            games[d].add(r.get("game_id"))
    return {k: v / max(len(games[k[0]]), 1) for k, v in allowed.items()}


def def_streamer_context(stats_gz, games_gz, nfl_week, season="2026",
                         last_n=6):
    """{DEF team: [STREAM ...]} matchup/form tag for defense streaming.

    2026-12-31 lesson: a streamer pick named off availability + ROS
    rank alone (Rams first, then Jacksonville after Wesley forced the
    analysis) is projection-following, not analysis. The board now
    prints the inputs that analysis needs on every DEF surface: this
    week's opponent, that offense's last-`last_n`-games skill PPR/g
    (ranked, low = soft), giveaways/g and sacks allowed/g, plus the
    defense's own last-`last_n`-games takeaways/g and sacks/g — both
    read off the same skill-position rows (an offense's giveaways and
    sacks suffered against a defense ARE that defense's takeaways and
    sacks, special-teams plays aside). Annotation only: never a rank
    or gate input, chat prices it. Current-week rows are excluded (a
    partial week would distort the form line), a bye or a missing
    schedule week yields no tag, and points-allowed is not in the
    free feed so it is never claimed. Keys carry both LA and LAR
    (nflverse vs Sleeper spelling).
    """
    opps, missing = load_playoff_opponents(games_gz, (nfl_week,),
                                           season=season)
    if missing:
        return {}

    def _num(r, k):
        try:
            return float(r.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0

    off, deff = {}, {}  # team -> {week: [ppr, giveaways, sacks]}
    opener = gzip.open if str(stats_gz).endswith(".gz") else open
    with opener(stats_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            if not _reg_game_row(r):
                continue
            if r.get("position") not in ("QB", "RB", "WR", "TE"):
                continue
            try:
                wk = int(r.get("week") or 0)
            except (TypeError, ValueError):
                continue
            if wk >= nfl_week or not r.get("team") \
                    or not r.get("opponent_team"):
                continue
            give = (_num(r, "passing_interceptions")
                    + _num(r, "fumbles_lost_total"))
            sacks = _num(r, "sacks_suffered")
            o = off.setdefault(r["team"], {}).setdefault(
                wk, [0.0, 0.0, 0.0])
            o[0] += ppr_points(r)
            o[1] += give
            o[2] += sacks
            d = deff.setdefault(r["opponent_team"], {}).setdefault(
                wk, [0.0, 0.0, 0.0])
            d[1] += give
            d[2] += sacks

    def _recent(by_week):
        weeks = sorted(by_week)[-last_n:]
        if not weeks:
            return None
        return (len(weeks),
                [sum(by_week[w][i] for w in weeks) / len(weeks)
                 for i in range(3)])

    off_form = {t: _recent(w) for t, w in off.items()}
    off_form = {t: v for t, v in off_form.items() if v}
    ranked = sorted(off_form, key=lambda t: -off_form[t][1][0])
    rank_of = {t: i + 1 for i, t in enumerate(ranked)}
    out = {}
    for team, weeks in opps.items():
        opp = next((o for w, o in weeks if w == nfl_week), None)
        if not opp or opp not in off_form:
            continue
        own = _recent(deff.get(team) or {})
        if not own:
            continue
        on, (oppr, ogive, osack) = off_form[opp]
        dn, (_, dtake, dsack) = own
        tag = (f"[STREAM W{nfl_week} vs "
               f"{'LAR' if opp == 'LA' else opp}: "
               f"opp last-{on}g {oppr:.1f} skill PPR/g "
               f"(#{rank_of[opp]}/{len(ranked)}, low=soft), "
               f"{ogive:.1f} giveaways/g, {osack:.1f} sacks allowed/g; "
               f"own last-{dn}g {dtake:.1f} takeaways/g, "
               f"{dsack:.1f} sacks/g]")
        out[team] = tag
        if team == "LA":
            out["LAR"] = tag
    return out


# G5: playoff-schedule value multiplier, clamped so schedule never
# dominates talent (a soft playoff slate is a nudge, not a verdict).
G5_MIN_MULT, G5_MAX_MULT = 0.90, 1.10
G5_BYE_MULT = 0.85  # a bye during YOUR playoff weeks: scores a zero
G5_WIDE_MIN_MULT, G5_WIDE_MAX_MULT = 0.70, 1.30  # E12 endgame ceiling mode


def playoff_multipliers(games_gz, stats_gz, player_teams, playoff_weeks,
                        wide=False):
    """{nkey -> (mult, tag)} weighting trade values by Weeks 15-17 slate.

    player_teams: {nkey: (team, pos)}. mult in [0.9, 1.1]: 1.1 = softest
    playoff schedule at the position, 0.9 = toughest. A bye in a playoff
    week forces 0.85 and a [PLAYOFF BYE] tag. When a playoff week has no
    schedule rows the SOS is unsupported — every player gets a marked
    neutral (never a phantom bye, never a silent 1.0).

    wide=True (E12 endgame: small leagues where everyone makes playoffs,
    from Week 8): widen the band to [0.7, 1.3] and triple the softness
    coefficient so the playoff slate dominates the value read — a
    playoff-week ceiling ranking instead of a balanced one. Tag
    thresholds widen with the band ([P+ soft] at >=1.10, [P- brutal] at
    <=0.90); the 0.85 playoff-bye override is unchanged.
    """
    opps, missing = load_playoff_opponents(games_gz, playoff_weeks)
    out = {}
    if missing:
        tag = ("[G5 SOS unavailable: W{} schedule missing]"
               .format("+W".join(str(w) for w in missing)))
        for nkey in player_teams:
            out[nkey] = (1.0, tag)
        return out
    allowed = defensive_strength(stats_gz)
    # percentile rank of each defense per position (0 = toughest)
    by_pos = {}
    for (d, pos), v in allowed.items():
        by_pos.setdefault(pos, []).append((v, d))
    pct = {}
    for pos, lst in by_pos.items():
        srt = sorted(lst)
        n = max(len(srt) - 1, 1)
        for i, (_, d) in enumerate(srt):
            pct[(d, pos)] = i / n
    for nkey, (team, pos) in player_teams.items():
        if pos not in ("QB", "RB", "WR", "TE") or not team:
            out[nkey] = (1.0, "")
            continue
        weeks = opps.get(team, [])
        if not weeks:
            out[nkey] = (1.0, "")
            continue
        bye_wk = next((w for w, o in weeks if o is None), None)
        if bye_wk is not None:
            out[nkey] = (G5_BYE_MULT, f"[PLAYOFF BYE W{bye_wk}]")
            continue
        # average defensive softness: pct (0 = toughest, 1 = softest)
        soft = sum(pct.get((o, pos), 0.5) for _, o in weeks)
        soft /= max(len(weeks), 1)
        if wide:
            _lo, _hi, _coef = G5_WIDE_MIN_MULT, G5_WIDE_MAX_MULT, 0.6
            _pt, _nt = 1.10, 0.90
        else:
            _lo, _hi, _coef = G5_MIN_MULT, G5_MAX_MULT, 0.2
            _pt, _nt = 1.05, 0.95
        mult = min(_hi, max(_lo, 1.0 + _coef * (soft - 0.5)))
        tag = "[P+ soft]" if mult >= _pt else ("[P- brutal]"
                                              if mult <= _nt else "")
        out[nkey] = (round(mult, 3), tag)
    return out


def trade_lock_countdown(games_gz, trade_dl_week, today=None, season="2026"):
    """Days until the trade lock, read off the nflverse schedule (E12).

    Sleeper trade_deadline=N means trades are legal through NFL Week N;
    the lock takes effect when the state week rolls to N+1, estimated here
    as the first scheduled gameday of Week N+1. Returns (days_left:int,
    lock_date:"YYYY-MM-DD", approx:bool) — approx when no Week-(N+1) rows
    exist (falls back to the last gameday of Week N + 2 days). (None,
    None, True) when the schedule has nothing usable: the caller prints
    the degraded path, never a fake countdown. days_left clamps at 0.
    """
    today = today or date.today()
    opener = gzip.open if str(games_gz or "").endswith(".gz") else open
    lock_days, dl_days = [], []
    try:
        with opener(games_gz, "rt") as fh:
            for r in csv.DictReader(fh):
                if (not _reg_game_row(r)
                        or str(r.get("season") or "") != season
                        or not r.get("gameday")):
                    continue
                try:
                    wk = int(r.get("week") or 0)
                except (TypeError, ValueError):
                    continue
                if wk == trade_dl_week + 1:
                    lock_days.append(r["gameday"])
                elif wk == trade_dl_week:
                    dl_days.append(r["gameday"])
    except Exception:  # noqa: BLE001 - no schedule, no countdown
        return None, None, True
    if lock_days:
        lock, approx = min(lock_days), False
    elif dl_days:
        lock, approx = (str(date.fromisoformat(max(dl_days))
                            + timedelta(days=2)), True)
    else:
        return None, None, True
    return max((date.fromisoformat(lock) - today).days, 0), lock, approx


# ---------------------------------------------------------------- G6 handcuff leverage map

def parse_depth_charts(dc_csv):
    """Latest depth-chart snapshot per team/position.

    Returns {team: {pos_abb: [(rank, name, gsis), ...]}} sorted by rank.
    Deduplicates the daily snapshots (dt) — latest dt wins per player.
    """
    latest = {}
    with open(dc_csv) as fh:
        for r in csv.DictReader(fh):
            pos = r.get("pos_abb")
            if pos not in ("RB", "QB", "WR", "TE"):
                continue
            # Key on gsis when present: player names change between
            # snapshots (trades/renames); keying on the name leaves
            # stale rows alive as phantom duplicates.
            gsis = (r.get("gsis_id") or "").strip()
            ident = gsis if gsis and gsis.lower() != "none" \
                else r.get("player_name")
            key = (r.get("team"), ident, pos)
            if key not in latest or (r.get("dt") or "") > latest[key]["dt"]:
                latest[key] = r
    depth = {}
    for (_team, _ident, pos), r in latest.items():
        try:
            rank = int(r.get("pos_rank") or 99)
        except (TypeError, ValueError):
            rank = 99
        depth.setdefault(_team, {}).setdefault(pos, []).append(
            (rank, r.get("player_name"), r.get("gsis_id")))
    for team in depth:
        for pos in depth[team]:
            depth[team][pos].sort()
    return depth


def handcuff_map(depth, my_ids, rostered_ids, players, rid2name, my_rid):
    """For each of MY rostered RBs: the direct backup and who holds him.

    Returns [{starter_sid, starter, team, lead (bool), backups:
    [{sid, name, status}]}] where status is 'mine' | 'free' |
    'opp:<manager>' | 'unknown'. A tie at rank 2 lists every co-backup.

    E8 scope note: RB-only is deliberate, not a gap. The handcuff is a
    contingent-value concept — a backup who inherits the starter's full
    workload — and only RB backups have it. A WR/TE backup inherits a
    fraction of targets redistributed across the depth chart (no 1:1
    cuff), and for QB the actionable insurance in Superflex is a
    rostered QB3 (covered by the waiver-wire QB line), not stashing your
    QB's named NFL backup — a bench spot on a zero until the starter is
    actually out. parse_depth_charts captures QB/WR/TE ranks too, but the
    audit intentionally reads only RB.
    """
    gsis_to_sid = {}
    for sid, p in (players.items() if isinstance(players, dict) else []):
        if isinstance(p, dict) and p.get("gsis_id"):
            gsis_to_sid[p["gsis_id"]] = str(sid)
    roster_owner = {}
    for rid, ids in rostered_ids.items():
        for pid in ids:
            roster_owner[str(pid)] = str(rid)
    out = []
    for sid in my_ids:
        p = players.get(str(sid), {}) if isinstance(players, dict) else {}
        if not isinstance(p, dict) or p.get("position") != "RB":
            continue
        team = p.get("team")
        rbs = (depth.get(team) or {}).get("RB", [])
        if not rbs:
            out.append({"starter_sid": str(sid), "starter": p.get("full_name"),
                        "team": team, "lead": None, "backups": [],
                        "note": "no depth-chart data"})
            continue
        me_norm = norm_name(p.get("full_name"))
        my_rank = next((rk for rk, nm, _ in rbs
                        if norm_name(nm) == me_norm), None)
        lead = (my_rank == 1)
        backs = []
        if lead:
            for rk, nm, gsis in rbs:
                if rk != 2:
                    continue
                bsid = gsis_to_sid.get(gsis or "")
                if bsid is None:
                    # fallback: normalized-name match on the same team
                    for csid, cp in players.items():
                        if (isinstance(cp, dict)
                                and norm_name(cp.get("full_name")) ==
                                norm_name(nm)
                                and cp.get("team") == team):
                            bsid = str(csid)
                            break
                if bsid is not None and bsid in my_ids:
                    status = "mine"
                elif bsid is not None and bsid in roster_owner:
                    orid = roster_owner[bsid]
                    status = ("mine" if orid == str(my_rid)
                              else f"opp:{rid2name.get(orid, orid)}")
                elif bsid is not None:
                    status = "free"
                else:
                    status = "unknown"
                backs.append({"sid": bsid, "name": nm, "status": status})
        out.append({"starter_sid": str(sid), "starter": p.get("full_name"),
                    "team": team, "lead": lead, "backups": backs,
                    "rank": my_rank,
                    "note": "" if lead else f"not the lead back (rank {my_rank})"})
    return out


def render_handcuff_lines(hm):
    """Board lines for handcuff_map rows (section header printed by caller).

    The <-- UNPROTECTED flag fires exactly when a lead back's direct
    backup is free (status 'free'): the starter has no insurance and the
    cuff is claimable. Backups that are mine / opp-held / unknown never
    flag — only a free backup is actionable. A lead with no listed
    backup prints '(no listed backup)' with no flag (unknown, not free).
    """
    lines = []
    for h in hm:
        if h["lead"]:
            backs = ", ".join(
                f"{b['name']} [{b['status']}]" for b in h["backups"])
            flag = ("  <-- UNPROTECTED"
                    if any(b["status"] == "free" for b in h["backups"])
                    else "")
            lines.append(f"  {h['starter']} ({h['team']} RB1): "
                         f"backup {backs or '(no listed backup)'}{flag}")
        else:
            lines.append(f"  {h['starter']}: {h.get('note') or 'no data'}")
    return lines


def infer_backups_from_snaps(snaps_csv, team):
    """G6 fallback when the depth-chart source is thin: top-2 RBs by
    average offense snaps for a team, labeled INFERRED (never presented
    as a real depth chart)."""
    tot, n = {}, {}
    with open(snaps_csv) as fh:
        for r in csv.DictReader(fh):
            if (not _reg_game_row(r) or r.get("team") != team
                    or r.get("position") != "RB"):
                continue
            nm = r.get("player")
            try:
                tot[nm] = tot.get(nm, 0.0) + float(r.get("offense_snaps") or 0)
            except (TypeError, ValueError):
                continue
            n[nm] = n.get(nm, 0) + 1
    avg = sorted(((tot[k] / n[k], k) for k in tot), reverse=True)
    return [(nm, round(a, 1), "INFERRED from snap share") for a, nm in avg[:2]]


# ---------------------------------------------------------------- coverage-gap audit
# Starting-slot positions with no eligible backup beyond the projected
# starters. TE base slots can only be filled by TEs, so a lone TE is a
# structural gap: a late scratch is a forced zero (the Oct 16/17 Loveland
# case — flagged by hand twice before this was mechanized). RB/WR/TE
# share the flex pool, so the pool check is eligible-vs-slots across all
# three. K/DEF are excluded (the forced-replacement path owns the
# hurt-unit case; small-league streaming owns the rest) and QB depth is
# owned by the roster-context veto (the Lock lesson). Skipped entirely in
# wire-rich leagues (<=6 teams): the wire replaces a scratch the same
# morning. Bye-week overlap is intentionally out of scope — G9 owns it.

def coverage_gaps(bypos, base_slots, flex_slots, injury_of, num_teams,
                  is_sf=False):
    """Return a list of gap dicts: {pos, starter, inj, detail}.

    pos is "TE", "QB" (Superflex only), or "FLEX-POOL"; starter is the
    lone starter's name (or None when no TE is rostered at all); inj is
    the live injury designation of the exposed starter ("" when clean) —
    any designation at all counts as exposed, Questionable included.
    The QB gap fires when rostered QBs number no more than the QB slots
    (base QB + SUPER_FLEX): a QB scratch then drops SUPER_FLEX to a flex
    player — a lineup hit, not a forced zero, but the Drew Lock lesson
    position, so it is named plainly rather than left to the needs
    table's "!" flag.
    """
    gaps = []
    if num_teams <= 6:
        return gaps
    flex_pool = ("RB", "WR", "TE")
    tes = sorted(bypos.get("TE", []), key=lambda x: -x["val"])
    if len(tes) <= base_slots.get("TE", 0):
        starter = tes[0] if tes else None
        inj = injury_of(starter["id"]) if starter else ""
        gaps.append({"pos": "TE",
                     "starter": starter["name"] if starter else None,
                     "inj": inj or ""})
    if is_sf:
        qbs = sorted(bypos.get("QB", []), key=lambda x: -x["val"])
        qb_slots = base_slots.get("QB", 0) + 1  # QB + SUPER_FLEX
        if len(qbs) <= qb_slots:
            inj = ""
            for s in qbs[:qb_slots]:
                d = injury_of(s["id"])
                if d:
                    inj = d
                    break
            gaps.append({"pos": "QB", "starter": None, "inj": inj or "",
                         "detail": (f"only {len(qbs)} QBs for {qb_slots} QB "
                                    f"slots (QB + SUPER_FLEX) — a QB scratch "
                                    f"drops SUPER_FLEX to a flex player")})
    eligible = sum(len(bypos.get(p, [])) for p in flex_pool)
    slots = sum(base_slots.get(p, 0) for p in flex_pool) + flex_slots
    if eligible <= slots:
        gaps.append({"pos": "FLEX-POOL", "starter": None, "inj": "",
                     "detail": (f"only {eligible} RB/WR/TE for "
                                f"{slots} slots")})
    return gaps


# ---------------------------------------------------------------- G7 schedule-luck audit

def schedule_luck(matchups_by_week, records):
    """All-play expected wins vs actual record, per roster.

    matchups_by_week: {week: [(rid, points), ...]} completed weeks.
    records: {rid: (w, l, t)}.
    expected[rid] = sum over weeks of (opponents beaten that week / (n-1))
    — the win total a league-average schedule would produce (0..weeks
    scale, so two completed weeks max out at 2.0).
    Returns {rid: {wins, expected, weeks}}; luck = wins - expected.
    """
    exp = {}
    n_weeks = 0
    for wk in sorted(matchups_by_week):
        rows = [(str(r), pts) for r, pts in matchups_by_week[wk]]
        n = len(rows)
        if n < 2:
            continue
        n_weeks += 1
        for rid, pts in rows:
            beaten = sum(1 for o, op in rows if o != rid and pts > op)
            exp[rid] = exp.get(rid, 0.0) + beaten / (n - 1)
    return {rid: {"wins": records.get(rid, (0, 0, 0))[0],
                  "expected": round(exp.get(rid, 0.0), 2),
                  "weeks": n_weeks}
            for rid in exp}


# ---------------------------------------------------------------- G8 roster-clog audit

def clog_audit(bench, handcuff_of=None, ahead_out=None, rising=None,
               onblock=None, droppable_unpriced=None, this_week=None,
               contingent=None):
    """Rank the bench by contingent value (lowest = most droppable).

    bench: [{sid, name, pos, val, inj}]. handcuff_of: {sid: True} (or a
    set of sids) if the player is the direct backup to one of MY starters
    (G6). ahead_out: {sid: True} (or a set of sids) if the starter ahead
    of him is Out/IR (he'd start). rising: {sid: True} (or a set of sids)
    if usage is climbing (G1 buy-low). onblock: set of sids with open
    offers (never named as drops). this_week: set of sids starting THIS
    week on bye/injury cover (2026-12-03 — a ROS bench player who fills
    a slot this week because a ROS starter is on bye or hurt; the Dec 1
    Ty Johnson case) — never named as drops, same as on-block, and the
    ranked dicts carry this_week=True so the call site can tag the line.
    contingent: set/dict of sids who are the absorbed heir to an
    injured starter on ANOTHER roster (2026-12-24 contingent bench,
    Bigsby/Barkley — wire rule 8 mirror). +0.5 (the x1.5 raised bar)
    in the contingent value, ranked dicts carry contingent_bench=True
    for the call-site tag, and — unlike handcuff/ahead_out/rising —
    a contingent-only boost does NOT remove him from drops: no slot
    of Wesley's strands, so a priced contingent who is still among
    the cheapest by contingent value stays a named DROP CANDIDATE
    (flagged at the call site), exactly as the wire board prices him.
    A val-0 contingent still never drops here (unpriced rule below).
    contingent = val * (1 + 0.9*handcuff + 1.1*ahead_out + 0.25*rising
    + 0.5*contingent).
    Membership tests (not .get()) so a set-form argument works — the
    board passes handcuff_of as a set, and the old .get() crashed the
    whole audit the first time a handcuff backup landed on the roster
    (2026-11-22 WW: Emmett Johnson behind Kenneth Walker III), hidden
    until then because an empty set is falsy and the `or {}` guard
    silently replaced it with a dict.
    Returns (ranked, drops): ranked asc by contingent value; drops = the
    bottom names that are safe to name (priced, not on-block, not IR-stashed).
    Unpriced players (no value feed — e.g. K/DEF at val 0) stay in the
    ranking for completeness but are NEVER named as drops: unpriced is not
    droppable. The call site feeds K/DEF as bench because the lineup model
    has no K/DEF slots, so without this guard the only K and DEF on the
    roster always bottom the ranking and get named as drop candidates.
    droppable_unpriced: set of sids that ARE droppable despite val 0
    (2026-11-15: duplicate K/DEF units from duplicate_kdef_drops() — a
    second kicker behind a healthy starter is dead weight, and the
    waiver suggestion engine draws its DROP from the same pool, so the
    two sections must agree). A duplicate still needs no contingency
    boost to qualify (contingent <= val, both 0).
    """
    handcuff_of = handcuff_of or {}
    ahead_out = ahead_out or {}
    rising = rising or {}
    onblock = onblock or set()
    this_week = {str(x) for x in (this_week or set())}
    contingent = {str(x) for x in (contingent or set())}
    ranked = []
    for b in bench:
        sid = str(b["sid"])
        # Membership, not .get(): the contingency args arrive as dicts
        # from the tests and as a set (handcuff_of) from the board.
        mult = (1.0 + 0.9 * (sid in handcuff_of)
                + 1.1 * (sid in ahead_out)
                + 0.25 * (sid in rising)
                + 0.5 * (sid in contingent))
        ranked.append(dict(b, contingent=round(b.get("val", 0) * mult, 1),
                           blocked=sid in onblock,
                           this_week=sid in this_week,
                           contingent_bench=sid in contingent,
                           _other_boost=(sid in handcuff_of
                                         or sid in ahead_out
                                         or sid in rising)))
    ranked.sort(key=lambda d: d["contingent"])
    # Drops: lowest contingent value AND no contingency boost (no handcuff
    # role, no hurt starter ahead, no rising usage), never on-block/IR,
    # and priced — val > 0 means a value feed exists to judge the cost.
    # The droppable_unpriced exception is a duplicate K/DEF only: the
    # call site has already established a healthy, non-bye keeper at the
    # position, so the duplicate's cost is zero by construction.
    _dup = {str(x) for x in (droppable_unpriced or set())}
    drops = [d["name"] for d in ranked
             if not d["blocked"] and not d.get("this_week")
             and (d.get("inj") or "") != "IR"
             and ((d.get("val", 0) or 0) > 0 or d["sid"] in _dup)
             and (d["contingent"] <= d.get("val", 0)
                  or (d.get("contingent_bench")
                      and not d.get("_other_boost")))][:3]
    return ranked, drops
# ---------------------------------------------------------------- G9 bye-crater forecast

def bye_craters(byes, my_ids, lineup_ids, nfl_week, horizon=4):
    """{week: {total, starters, crater}} for the next `horizon` weeks AFTER
    the current one (W{nfl_week+1}..W{nfl_week+horizon}).

    byes: {sid: bye_week}. A week with >=2 projected starters on bye is a
    CRATER — the forecast names exactly who is out.
    """
    my_ids, lineup_ids = set(map(str, my_ids)), set(map(str, lineup_ids))
    out = {}
    for wk in range(nfl_week + 1, nfl_week + horizon + 1):
        on_bye = [sid for sid in my_ids if byes.get(str(sid)) == wk]
        starters = [sid for sid in on_bye if sid in lineup_ids]
        out[wk] = {"total": len(on_bye), "starters": starters,
                   "crater": len(starters) >= 2}
    return out

# ---------------------------------------------------------------- E15 IR stash hunt

# Value bar for an IR stash: tuned to 250 (same order as a startable flex
# in 14-team). The 300 first guess left the wire permanently empty — the
# only IR/Out free agent on the 2026-10-13 snapusa wire (Jadarian Price,
# 284) sat below it, so the section would never fire.
IR_STASH_MIN_VALUE = 250
IR_STASH_FLAGS = ("IR", "Out")
IR_STASH_POSITIONS = ("QB", "RB", "WR", "TE")

# Cratering threshold: 30-day trend that erased >= half the player's
# current value. A cratering stash is watchlist-only — the market is
# moving away from the player (2026-10-13 live case: a 285-value stash
# with a -1565 trend was recommended, then fell to 248 and below the
# bar the same day).
STASH_CRATER_RATIO = 0.5


def stash_trend_class(value, trend):
    """E15: classify an IR stash candidate by its 30-day value trend.

    'surging'  — trend > 0: market is pricing him up (best stash).
    'flat'     — small or no move.
    'cratering' — trend <= -50% of current value: the market is moving
    away. Boundary at exactly -50% counts as cratering.
    """
    t = trend or 0
    if t > 0:
        return "surging"
    if value and t <= -STASH_CRATER_RATIO * value:
        return "cratering"
    return "flat"


def ir_stash_candidates(players, fval, rostered,
                        min_value=IR_STASH_MIN_VALUE,
                        flags=IR_STASH_FLAGS):
    """E15: IR stash hunt — free agents flagged IR/Out with meaningful value.

    players: Sleeper players DB {sid: player}. fval: {sid: (value,
    positionRank, overallRank, trend30Day, displayTrend)} (same tuple the
    board builds from FantasyCalc). rostered: {sid} on any roster in the
    league (players + reserve). Returns [{sid, name, pos, team, value,
    trend, flag}] sorted by value desc.

    Deliberate exception to the injury veto: these players are added
    PRECISELY because they're injured, to stash in the IR slot.

    Return-timeline gate: Sleeper carries no return date, and no return
    week is ever invented. The gate is the value itself — FantasyCalc
    redraft value is ROS-based, so a >= min_value value on an IR/Out
    player means the market still prices a return; a season-ending
    injury prices near zero. The call site must still print the
    "verify timeline in beat reports" caveat.
    """
    rostered = {str(x) for x in (rostered or [])}
    out = []
    for sid, entry in (fval or {}).items():
        sid = str(sid)
        if sid in rostered:
            continue
        if isinstance(entry, (tuple, list)):
            value = entry[0] if len(entry) > 0 else 0
            trend = entry[3] if len(entry) > 3 else 0
        else:
            value, trend = entry, 0
        if (value or 0) < min_value:
            continue
        p = (players or {}).get(sid) or {}
        if p.get("position") not in IR_STASH_POSITIONS:
            continue
        if not p.get("team"):
            continue  # no NFL team — no return to stash for (same
            # 2026-11-10 Koo lesson as the waiver pool: a teamless
            # player cannot score, so there is no stash case)
        flag = p.get("injury_status") or ""
        if flag not in flags:
            continue
        out.append({"sid": sid,
                    "name": p.get("full_name") or sid,
                    "pos": p.get("position"),
                    "team": p.get("team") or "?",
                    "value": value,
                    "trend": trend,
                    "trend_class": stash_trend_class(value, trend),
                    "flag": flag})
    # Rank surging stashes ahead of flat ahead of cratering; within a
    # class, value desc. A cratering high-value stash is a worse
    # recommendation than a surging low-value one — the market is
    # already moving away from the former.
    _TC_ORDER = {"surging": 0, "flat": 1, "cratering": 2}
    out.sort(key=lambda d: (_TC_ORDER.get(d["trend_class"], 1), -d["value"]))
    return out


def stash_emit_add(candidate, mode):
    """E15: True when the board may print an ADD/DROP for this stash.

    Cratering candidates are watchlist-only even in suggest mode — no
    ADD, no DROP. Missing trend_class fails open (old behavior) so a
    fixture or caller without the key never drops a candidate silently.
    """
    if mode != "suggest":
        return False
    return (candidate.get("trend_class") or "") != "cratering"


def ir_stash_mode(num_teams, nfl_week, trade_dl, ir_open, ir_slots):
    """E15 gating: 'suppress' | 'watchlist' | 'suggest'.

    suppress: 4-team league (wire is an ocean — stashing never pays),
    deadline passed (waivers-only mode), or no IR mechanism at all.
    watchlist: IR full — stash needs a player to return first; list
    candidates with no ADD/DROP. suggest: open IR slot — emit ADD/DROP.
    """
    if num_teams <= 4:
        return "suppress"
    if nfl_week > trade_dl:
        return "suppress"
    if ir_slots <= 0:
        return "suppress"
    if ir_open <= 0:
        return "watchlist"
    return "suggest"


# ---------------------------------------------------------------- G10 betting-market cross-check (start/sit)

# Game-level only: spread + total + moneylines from a single provider
# (DraftKings) via ESPN's undocumented core API. No player props exist in
# this feed and none are synthesized. Any fetch failure -> degraded path
# ("No pricing data available today"), never presented as advice.
G10_PROVIDER_MATCH = "draft"


def parse_odds_item(item, away, home):
    """Parse one ESPN core-API odds item into a game-pricing dict.

    Returns None when the item carries no usable spread/total.
    spread_home: home-team spread (negative = home favored).
    """
    if not isinstance(item, dict):
        return None
    try:
        total = float(item.get("overUnder"))
    except (TypeError, ValueError):
        return None
    try:
        spread_home = float(item.get("spread"))
    except (TypeError, ValueError):
        spread_home = 0.0
    details = item.get("details") or ""
    m = re.match(r"\s*([A-Z]{2,3})\s*([+-])\s*([\d.]+)", details)
    fav_abbr, line = None, abs(spread_home)
    if m:
        fav_abbr = m.group(1)
        line = float(m.group(3))
        if m.group(2) == "+":
            line = -line  # "+6" in details = getting points (dog)
            fav_abbr = None
    elif details.strip().upper() in ("PK", "PICK", "EVEN"):
        line = 0.0
    home_ml = ((item.get("homeTeamOdds") or {}).get("moneyLine"))
    away_ml = ((item.get("awayTeamOdds") or {}).get("moneyLine"))
    open_total = None
    try:
        open_total = float((item.get("open") or {}).get("total", {})
                           .get("alternateDisplayValue"))
    except (TypeError, ValueError):
        open_total = None
    # who is favored: trust the team-odds flags, fall back to the sign
    home_fav = (item.get("homeTeamOdds") or {}).get("favorite")
    if home_fav is None:
        home_fav = spread_home < 0
    fav = home if home_fav else away
    dog = away if home_fav else home
    fav_impl = total / 2 + line / 2
    dog_impl = total / 2 - line / 2
    return {"away": away, "home": home, "fav": fav, "dog": dog,
            "line": round(line, 1), "total": round(total, 1),
            "open_total": open_total,
            "fav_impl": round(fav_impl, 1), "dog_impl": round(dog_impl, 1),
            "home_ml": home_ml, "away_ml": away_ml,
            "provider": ((item.get("provider") or {}).get("name")
                         or "unknown")}


def fetch_week_odds(games_gz, nfl_week, season="2026"):
    """DraftKings game odds for every game of an NFL week.

    Event IDs come from nflverse games.csv (espn column), filtered to
    `season` — the cached file spans 1999-2026 and unfiltered reads match
    every prior year's same-numbered week. Pricing from the ESPN core API
    odds endpoint (undocumented, game-level only). Returns [game dicts].
    Raises RuntimeError when nothing usable comes back — the caller must
    print the degraded path, not advice.
    """
    games = []
    opener = gzip.open if str(games_gz).endswith(".gz") else open
    with opener(games_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            try:
                wk = int(r.get("week") or 0)
            except (TypeError, ValueError):
                continue
            if (not _reg_game_row(r) or wk != nfl_week
                    or str(r.get("season") or "") != season
                    or not r.get("espn")):
                continue
            games.append({"eid": r["espn"], "away": r["away_team"],
                          "home": r["home_team"],
                          "gameday": r.get("gameday")})
    priced, errors = [], []
    for g in games:
        url = (f"{ESPN_CORE}/events/{g['eid']}/competitions/"
               f"{g['eid']}/odds")
        try:
            d = fetch_json(url)
            items = d.get("items") or []
            item = next(
                (i for i in items
                 if G10_PROVIDER_MATCH in
                 str(((i.get("provider") or {}).get("name")) or "").lower()),
                None)
            if item is None:
                item = next((i for i in items if "spread" in i), None)
            parsed = parse_odds_item(item, g["away"], g["home"])
            if parsed:
                parsed["gameday"] = g["gameday"]
                priced.append(parsed)
            else:
                errors.append(f"{g['away']}@{g['home']}: no spread/total")
        except Exception as e:  # noqa: BLE001 - per-game degrade
            errors.append(f"{g['away']}@{g['home']}: {e}")
        time.sleep(0.4)  # polite: ~14 games, one call each
    if not priced:
        raise RuntimeError("odds feed unreachable: "
                           + "; ".join(errors[:3]))
    return priced, errors


G10_SHOOTOUT = 48.0
G10_GRIND = 41.5
G10_BLOWOUT = 7.0


def start_sit_signals(priced_games, my_players):
    """Game-script start/sit notes from game-level pricing.

    my_players: {sid: (name, pos, team)}. Returns [lines]. Signals are
    directional (script/total driven) — never a start/bench verdict on
    their own, and the header says so.
    """
    lines = []
    for g in priced_games:
        mine = [(s, n, p) for s, (n, p, t) in my_players.items()
                if t == g["away"] or t == g["home"]]
        if not mine:
            continue
        ml = (f"{g['away']} @ {g['home']}: {g['fav']} -{g['line']} "
              f"O/U {g['total']} (impl {g['fav']} {g['fav_impl']}, "
              f"{g['dog']} {g['dog_impl']})")
        notes = []
        if g["line"] >= G10_BLOWOUT:
            notes.append(f"heavy favorite ({g['fav']} -{g['line']}): "
                         "positive script for RB/DEF/K")
            notes.append(f"{g['dog']} catching {g['line']}: negative script "
                         "— fade their RB, pass-catchers get garbage-time "
                         "funnel")
        if g["total"] >= G10_SHOOTOUT:
            notes.append("shootout total: green light for all pieces")
        elif g["total"] <= G10_GRIND:
            notes.append("grind total: fringe FLEX fades")
        if g["open_total"] and abs(g["total"] - g["open_total"]) >= 2:
            d = "up" if g["total"] > g["open_total"] else "down"
            notes.append(f"market moved total {d} "
                         f"({g['open_total']} -> {g['total']})")
        who = ", ".join(f"{n} ({p})" for _, n, p in mine)
        lines.append(f"  {ml}\n    your pieces: {who}")
        for n_ in notes:
            lines.append(f"    -> {n_}")
    return lines


# ---------------------------------------------------------------- CLI

def _ts_pt():
    return time.strftime("%Y-%m-%d %H:%M PT", time.localtime())


def cmd_playoff_odds(a):
    """G4+G7 weekly job: simulate playoffs, audit schedule luck.

    Writes a markdown snapshot for the Wednesday trade job and Friday
    matchup preview to read. Exits nonzero on total failure (keeps the
    last good snapshot instead of overwriting with a stub).
    """
    nfl_week = int((fetch_json(f"{SLEEPER}/state/nfl") or {}).get("week") or 1)
    parts = [f"# Playoff odds + schedule luck — generated {_ts_pt()} "
             f"(NFL Week {nfl_week})\n"]
    for lid in a.league:
        league = fetch_json(f"{SLEEPER}/league/{lid}")
        lname = league.get("name", lid)
        settings = league.get("settings") or {}
        pstart = settings.get("playoff_week_start") or 15
        pteams = settings.get("playoff_teams") or 6
        rosters = fetch_json(f"{SLEEPER}/league/{lid}/rosters")
        users = fetch_json(f"{SLEEPER}/league/{lid}/users")
        uname = {u["user_id"]: u.get("display_name", "?") for u in users}
        records, pfpg, names = {}, {}, {}
        for r in rosters:
            rid = str(r["roster_id"])
            rs = r.get("settings") or {}
            records[rid] = (rs.get("wins") or 0, rs.get("losses") or 0,
                            rs.get("ties") or 0)
            names[rid] = uname.get(r.get("owner_id"), "?")
        # fetch_remaining_schedule already returns points FOR PER GAME —
        # assigning directly. (Dividing again by weeks-played was a real
        # bug: it shrank every team's PF/G and corrupted the sim odds.)
        # Only regular-season weeks enter the sim: Sleeper publishes
        # playoff-week matchups, and simulating them as regular-season
        # games distorted every bubble team's probability (#23).
        sched, pfpg = fetch_remaining_schedule(lid, nfl_week,
                                               last_week=pstart - 1)
        max_reg_games = max(0, pstart - nfl_week)  # one game/team/week
        per_team = max((len(v) for v in sched.values()), default=0)
        assert per_team <= max_reg_games, (
            f"G4: {per_team} remaining games for a team exceeds the "
            f"{max_reg_games} regular-season weeks left (playoff-week "
            "matchups leaked into the simulation)")
        probs = simulate_playoffs(records, sched, pteams, pfpg=pfpg)
        my_rid = next((str(r["roster_id"]) for r in rosters
                       if r.get("owner_id") == a.me), None)
        my_prob = probs.get(my_rid, (0, 0))[0] if my_rid else 0
        parts.append(f"## {lname} (playoffs W{pstart}, {pteams} teams)\n")
        parts.append(f"Wesley playoff probability: {my_prob:.0%} — "
                     f"{posture_for(my_prob)}\n")
        parts.append("| team | W-L | PF/G | playoff% | exp wins |")
        parts.append("|---|---|---|---|---|")
        for rid in sorted(probs, key=lambda r: -probs[r][0]):
            w, l, t = records.get(rid, (0, 0, 0))
            rec = f"{w}-{l}" + (f"-{t}" if t else "")
            p, ew = probs[rid]
            me = " <-- YOU" if rid == my_rid else ""
            parts.append(f"| {names.get(rid, rid)} | {rec} | "
                         f"{pfpg.get(rid, 0):.1f} | {p:.0%} | {ew:.1f} |{me}")
        # G7 schedule luck from completed weeks
        mbw = {}
        for wk in range(1, nfl_week):
            try:
                ms = fetch_json(f"{SLEEPER}/league/{lid}/matchups/{wk}")
            except Exception:  # noqa: BLE001 - skip failed weeks
                continue
            mbw[wk] = [(m.get("roster_id"), m.get("points") or 0) for m in ms]
        luck = schedule_luck(mbw, records)
        parts.append("\n### Schedule luck (all-play expected wins)\n")
        parts.append("| team | actual | expected | luck |")
        parts.append("|---|---|---|---|")
        for rid in sorted(luck, key=lambda r: luck[r]["expected"]):
            w = records.get(rid, (0, 0, 0))[0]
            e = luck[rid]["expected"]
            me = " <-- YOU" if rid == my_rid else ""
            parts.append(f"| {names.get(rid, rid)} | {w} | {e:.1f} | "
                         f"{w - e:+.1f} |{me}")
        parts.append("")
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w") as fh:
        fh.write("\n".join(parts) + "\n")
    print(f"wrote {a.out}")


def cmd_game_odds(a):
    """G10 weekly job: DraftKings game pricing -> start/sit cross-check.

    Writes hidden_files/game-odds.md for the Saturday auto-sub reminder
    and Sunday inactives checks. Degraded path: keeps the last good file
    and exits nonzero with 'No pricing data available today'.
    """
    nfl_week = int((fetch_json(f"{SLEEPER}/state/nfl") or {}).get("week") or 1)
    players = json.load(open(a.players_cache))
    my_players = {}
    for lid in a.league:
        rosters = fetch_json(f"{SLEEPER}/league/{lid}/rosters")
        mine = next((r for r in rosters if r.get("owner_id") == a.me), None)
        if not mine:
            continue
        for pid in (mine.get("players") or []):
            p = players.get(str(pid), {})
            pos = p.get("position") or "?"
            team = (str(pid) if pos == "DEF"
                    else (p.get("team") or "?"))
            my_players[str(pid)] = (def_display_name(pid, players), pos, team)
    try:
        paths = nflverse_paths(keys=("games",))
        priced, errors = fetch_week_odds(paths["games"], nfl_week)
    except RuntimeError as e:
        print(f"No pricing data available today ({e})")
        sys.exit(3)
    parts = [f"# Game odds cross-check — generated {_ts_pt()} "
             f"(NFL Week {nfl_week}, DraftKings via ESPN core API)\n",
             "Game-level pricing only (spread/total/moneyline). No player "
             "props exist in this feed. Signals are directional game-script "
             "notes, not start/bench verdicts.\n"]
    for g in priced:
        parts.append(f"## {g['away']} @ {g['home']} ({g['gameday']})")
        parts.append(f"spread: {g['fav']} -{g['line']} | total: {g['total']} "
                     f"(open {g['open_total'] or 'n/a'}) | implied: "
                     f"{g['fav']} {g['fav_impl']}, {g['dog']} {g['dog_impl']} "
                     f"| ML {g['home']} {g['home_ml']}, {g['away']} "
                     f"{g['away_ml']}")
    parts.append("\n## Start/sit signals for your pieces\n")
    sig = start_sit_signals(priced, my_players)
    parts.extend(sig if sig else ["(none of your players' games priced)"])
    if errors:
        parts.append(f"\n_unpriced games: {'; '.join(errors[:6])}_")
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w") as fh:
        fh.write("\n".join(parts) + "\n")
    print(f"wrote {a.out} ({len(priced)} games priced)")


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("playoff-odds", cmd_playoff_odds),
                     ("game-odds", cmd_game_odds)):
        p = sub.add_parser(name)
        p.add_argument("--league", action="append", required=True)
        p.add_argument("--me", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--players-cache",
                       default=os.path.expanduser(
                           "~/workspace/sleeper/players.json"))
        p.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
