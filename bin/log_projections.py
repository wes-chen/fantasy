#!/usr/bin/env python3
"""Weekly pre-kickoff projection + game-lines snapshot.

Sleeper projections evaporate after the week rolls; this logs them
(with DraftKings game lines via ESPN core API, same source as G10)
so projection-vs-actual calibration data accumulates. Deterministic,
zero spend, no personal data. Player props: no free source exists;
recorded as unavailable, never synthesized.

Writes data/projections/<season>-week<NN>.jsonl (one row/player)
and <season>-week<NN>.manifest.json (counts, sources, degraded
flags). Idempotent: a same-week re-run overwrites only with a
fresher timestamp and notes the overwrite. Empty pull = nonzero
exit, no file written as success.
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

POSITIONS = ["QB", "RB", "WR", "TE", "K", "DEF"]
STAT_KEYS = ["pts_ppr", "pts_half_ppr", "pts_std", "pass_att", "pass_yd",
             "pass_td", "pass_int", "rush_att", "rush_yd", "rush_td",
             "rec_tgt", "rec", "rec_yd", "rec_td", "fum_lost",
             "fgm", "xpm", "sack", "int", "def_td", "pts_allow"]


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def current_week():
    s = fetch_json("https://api.sleeper.app/v1/state/nfl")
    return str(s["season"]), int(s["week"])


def pull_projections(season, week):
    pos = "&".join(f"position[]={p}" for p in POSITIONS)
    url = (f"https://api.sleeper.com/projections/nfl/{season}/{week}"
           f"?season_type=regular&{pos}&order_by=pts_ppr")
    data = fetch_json(url)
    rows = []
    for r in data:
        stats = r.get("stats") or {}
        if stats.get("pts_ppr") is None:
            continue
        p = r.get("player") or {}
        rows.append({
            "player_id": r.get("player_id"),
            "name": f"{p.get('first_name','')} {p.get('last_name','')}".strip(),
            "position": p.get("position"),
            "team": r.get("team"),
            "opponent": r.get("opponent"),
            "game_date": r.get("date"),
            "injury_status": p.get("injury_status"),
            "stats": {k: stats[k] for k in STAT_KEYS if k in stats},
            "source_updated_at": r.get("updated_at"),
        })
    return url, rows


def pull_lines(season, week):
    """Game lines via existing G10 source; degraded, never invented."""
    try:
        import fantasy_insights as fi
        games_gz = os.path.expanduser(
            "~/workspace/goals/fantasy-football-2026-season-monitoring/"
            "hidden_files/nflverse/games.csv.gz")
        priced, errors = fi.fetch_week_odds(games_gz, week, season)
        return priced, errors
    except Exception as e:  # noqa: BLE001
        return [], [f"game lines unavailable: {e}"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season")
    ap.add_argument("--week", type=int)
    ap.add_argument("--label", default="pre-kickoff",
                    help="snapshot label, e.g. late")
    ap.add_argument("--out-dir", default=os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "projections"))
    a = ap.parse_args()
    season, week = a.season, a.week
    if not season or not week:
        season, week = current_week()
    now = datetime.now(timezone.utc)
    url, rows = pull_projections(season, week)
    if len(rows) < 100:
        print(f"FAIL: only {len(rows)} projection rows for "
              f"{season} week {week}; refusing to write", file=sys.stderr)
        return 1
    lines, line_errors = pull_lines(season, week)
    os.makedirs(a.out_dir, exist_ok=True)
    base = os.path.join(a.out_dir, f"{season}-week{week:02d}")
    manifest_path = base + ".manifest.json"
    overwritten = None
    if os.path.exists(manifest_path):
        try:
            prev = json.load(open(manifest_path))
            if prev.get("captured_at", "") >= now.isoformat():
                print("FAIL: existing snapshot is not older; "
                      "refusing overwrite", file=sys.stderr)
                return 1
            overwritten = prev.get("captured_at")
        except (ValueError, OSError):
            overwritten = "unreadable-manifest"
    with open(base + ".jsonl", "w") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    manifest = {
        "season": season, "week": week, "label": a.label,
        "captured_at": now.isoformat(),
        "overwrites": overwritten,
        "projection_rows": len(rows),
        "projection_source": url,
        "game_lines": lines,
        "game_line_errors": line_errors,
        "player_props": "unavailable: no free source",
        "degraded": bool(line_errors) or not lines,
    }
    with open(manifest_path, "w") as fh:
        json.dump(manifest, fh, indent=1, sort_keys=True)
    print(f"{season} week {week}: {len(rows)} projection rows, "
          f"{len(lines)} game lines, label={a.label}, "
          f"degraded={manifest['degraded']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
