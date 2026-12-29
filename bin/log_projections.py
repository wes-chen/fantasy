#!/usr/bin/env python3
"""Weekly pre-kickoff projection + game-lines snapshot.

Sleeper projections evaporate after the week rolls; this logs them (with
DraftKings game lines via ESPN core API, same source as G10) so
projection-vs-actual calibration data accumulates. Zero spend, no personal
data. Player props: no free source exists; recorded as unavailable, never
synthesized.

OFF by default. Without --live it checks the schedule and the destination,
makes no request, writes nothing and exits 2. --live needs an approved
source and private storage (sanctum #14).

    log_projections.py --season 2026 --week 17 --out-dir ~/private/projections
    log_projections.py ... --live

--out-dir must be outside this repository, which is public, and outside any
other git checkout. raw/ and runs/ in it must be real folders, not links.
Whether that place is private is for whoever picks it to check. A live run
adds:

    raw/<time>-<hash>.json          the provider's response, byte for byte
    raw/<time>-<hash>.receipt.json  its url, times, size and sha256
    runs/<run_id>.jsonl             one row per player and stat
    runs/<run_id>.manifest.json     label, coverage, schedule, game lines

Nothing is ever overwritten. snapshot_core.py reads the clock around the
fetch and decides per game whether a row counts as pregame. Nothing does if
the --games file was last modified more than 48 hours ago, because kickoffs
get moved. That time is all it goes by, so download the file again rather
than copying an old one. The raw response is saved before it is parsed, so a
malformed feed can still be recovered.

Exit 0: both teams in every game still to come have a projection at each
position. A particular missing player can't be detected, because there is no
authorized list to compare with. Exit 1: something is missing or late, and
stderr says what. Exit 2: off, or refused before any request.
"""
import argparse
import csv
import gzip
import hashlib
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fantasy_insights as fi  # noqa: E402  (import runs no network)
import snapshot_core as core  # noqa: E402

REPO = os.path.dirname(HERE)
GAMES_GZ = os.path.expanduser(
    "~/workspace/goals/fantasy-football-2026-season-monitoring/"
    "hidden_files/nflverse/games.csv.gz")
SOURCE = "sleeper-projections"
POSITIONS = ["QB", "RB", "WR", "TE", "K", "DEF"]
STAT_KEYS = ["pts_ppr", "pts_half_ppr", "pts_std", "pass_att", "pass_yd",
             "pass_td", "pass_int", "rush_att", "rush_yd", "rush_td",
             "rec_tgt", "rec", "rec_yd", "rec_td", "fum_lost",
             "fgm", "xpm", "sack", "int", "def_td", "pts_allow"]
SLEEPER_TEAM = {"LA": "LAR"}  # nflverse -> Sleeper


def load_schedule(games_gz, season, week):
    """Return (schedule for snapshot_core, {team: game}) for one week.

    Kickoffs come from fi.load_game_kickoffs, which handles the Eastern time
    columns. A game without a usable time gets kickoff None, which makes its
    rows ineligible.
    """
    kickoffs = fi.load_game_kickoffs(games_gz, season=season, week=week)
    opener = gzip.open if str(games_gz).endswith(".gz") else open
    schedule, by_team = {}, {}
    with opener(games_gz, "rt") as fh:
        for r in csv.DictReader(fh):
            if (not fi._reg_game_row(r) or str(r.get("season")) != season
                    or str(r.get("week")) != str(week)):
                continue
            ms = kickoffs.get(r["home_team"])
            teams = [SLEEPER_TEAM.get(t, t)
                     for t in (r["away_team"], r["home_team"])]
            schedule[r["game_id"]] = {
                "teams": teams,
                "kickoff_at": None if ms is None else datetime.fromtimestamp(
                    ms / 1000, timezone.utc).isoformat()}
            for team, opponent in (teams, teams[::-1]):
                by_team[team] = {"game_id": r["game_id"],
                                 "opponent": opponent,
                                 "gameday": r.get("gameday")}
    if not schedule:
        raise ValueError(f"no games for {season} week {week} in {games_gz}")
    return core.normalize_schedule(schedule), by_team


def projections_url(season, week):
    pos = "&".join(f"position[]={p}" for p in POSITIONS)
    return (f"https://api.sleeper.com/projections/nfl/{season}/{week}"
            f"?season_type=regular&{pos}&order_by=pts_ppr")


def fetch_raw(url, out_dir):
    """Fetch url and keep the response as received. Returns (bytes, receipt).

    The receipt has its own times, so the raw copy is usable evidence even
    if parsing it fails.
    """
    def request():
        req = urllib.request.Request(
            url, headers={"User-Agent": "fantasy-projection-logger"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read(), r.headers.get("Date")

    (body, server_date), started, ended = core.timed(request)
    digest = hashlib.sha256(body).hexdigest()
    receipt = {"url": url, "captured_start_at": started,
               "captured_end_at": ended, "server_date": server_date,
               "bytes": len(body), "sha256": digest}
    raw_dir = core.open_folder(out_dir, "raw")
    stamp = started.replace("-", "").replace(":", "")
    base = os.path.join(raw_dir, f"{stamp}-{digest[:16]}")
    core.create_file(base + ".json", body)
    core.create_file(base + ".receipt.json", (
        json.dumps(receipt, indent=1, sort_keys=True) + "\n").encode())
    return body, receipt


def match_game(entry, by_team):
    """game_id if team, opponent and date all agree with the schedule, or None.

    Any disagreement, such as a moved game, means the kickoff on file can't
    be trusted for this player.
    """
    game = by_team.get(entry.get("team"))
    if (game and game["opponent"] == entry.get("opponent")
            and game["gameday"] == entry.get("date")):
        return game["game_id"]
    return None


def projection_rows(data, by_team):
    """Turn the provider's list into (rows, players_without_game).

    One row per player and stat. pts_ppr always gets a row, "unavailable"
    when the provider has no value, so no player drops out silently. Players
    with neither a game nor a projection (free agents, byes) are counted. A
    projection without a matching game keeps an "unmatched" game_id, which
    isn't in the schedule and so never counts as pregame.
    """
    if not isinstance(data, list):
        raise ValueError("projections response is not a list")
    rows, without_game = [], 0
    for entry in data:
        stats, player = entry.get("stats") or {}, entry.get("player") or {}
        game_id = match_game(entry, by_team)
        if game_id is None and stats.get("pts_ppr") is None:
            without_game += 1
            continue
        shared = {
            "player_id": entry.get("player_id"),
            "game_id": game_id or "unmatched:{team}:{opponent}:{date}".format(
                **{k: entry.get(k) for k in ("team", "opponent", "date")}),
            "team": entry.get("team") or "none",
            "position": player.get("position") or "unknown",
            "name": " ".join(filter(None, (player.get("first_name"),
                                           player.get("last_name")))),
            "opponent": entry.get("opponent"),
            "injury_status": player.get("injury_status"),
            "source_updated_at": entry.get("updated_at"),
        }
        for metric in STAT_KEYS:
            value = stats.get(metric)
            if value is None and metric != "pts_ppr":
                continue
            rows.append({**shared, "metric": metric, "value": value,
                         "status": "unavailable" if value is None else "ok"})
    return rows, without_game


def pull_lines(games_gz, season, week, by_team):
    """Game lines via existing G10 source; degraded, never invented."""
    try:
        priced, errors = fi.fetch_week_odds(games_gz, week, season)
        for line in priced:
            home = SLEEPER_TEAM.get(line["home"], line["home"])
            line["game_id"] = by_team[home]["game_id"]
        json.dumps(priced, allow_nan=False)
        return {"games": priced, "errors": errors}
    except Exception as e:  # noqa: BLE001 - lines are optional
        return {"games": [], "errors": [f"game lines unavailable: {e}"]}


def schedule_file(games_gz):
    """Which schedule file this is, and when it was last modified."""
    with open(games_gz, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    modified = datetime.fromtimestamp(os.path.getmtime(games_gz), timezone.utc)
    return {"sha256": digest, "modified_at": core.utc_text(modified)}


def capture(out_dir, season, week, games_gz):
    """One live capture. Returns (manifest, write_snapshot result)."""
    used = schedule_file(games_gz)
    schedule, by_team = load_schedule(games_gz, season, week)
    if schedule_file(games_gz) != used:
        raise RuntimeError("the schedule file changed while it was read")
    seen = {}

    def fetch():
        body, seen["raw"] = fetch_raw(projections_url(season, week), out_dir)
        rows, seen["players_without_game"] = projection_rows(
            json.loads(body), by_team)
        seen["unmatched_games"] = sorted(
            {row["game_id"] for row in rows} - set(schedule))
        return rows

    def details():
        return {"projections": seen, "schedule_file": used,
                "game_lines": pull_lines(games_gz, season, week, by_team),
                "player_props": "unavailable: no free source"}

    manifest, rows = core.capture_snapshot(
        fetch, season=season, week=week, source=SOURCE, schedule=schedule,
        schedule_as_of=used["modified_at"], fetch_details=details)
    return manifest, core.write_snapshot(out_dir, manifest, rows)


def schedule_problem(as_of, started, ended):
    """One line on a schedule that can't be relied on, or None."""
    doubt = core.schedule_doubt(as_of, started, ended)
    if not doubt:
        return None
    if doubt == "schedule_out_of_date":
        age = core.parse_ts(ended, "end") - core.parse_ts(as_of, "as of")
        doubt = ("schedule is out of date, last modified "
                 f"{age.total_seconds() / 3600:.1f} hours before")
    else:
        doubt = "schedule has a modified time in the future"
    return f"{doubt}, so nothing counts as pregame"


def problems(manifest):
    """What a person has to know about this capture. Empty means complete."""
    found = []
    started, ended = manifest["captured_start_at"], manifest["captured_end_at"]
    upcoming = 0
    for game_id, game in manifest["schedule"].items():
        eligible, reason = core.row_eligibility(
            started, ended, game["kickoff_at"])
        upcoming += eligible
        gaps = manifest["coverage"]["missing_team_positions"].get(game_id)
        if reason in ("unknown_schedule", "fetch_spanned_kickoff"):
            found.append(f"{game_id}: {reason}")
        elif eligible and gaps:
            found.append(f"{game_id}: no projection for {', '.join(gaps)}")
    if not upcoming:
        found.append("no game was still to come, so nothing here is pregame")
    content = manifest["details"]["content"]
    if content["projections"]["unmatched_games"]:
        found.append("not on the schedule as the provider lists it: "
                     + ", ".join(content["projections"]["unmatched_games"]))
    stale = schedule_problem(manifest["schedule_as_of"], started, ended)
    return [stale, *found] if stale else found


def destination_problem(out_dir):
    """Why out_dir can't be used, or None. Creates nothing.

    out_dir must have its links resolved. Its folders are checked as well,
    because they are where the files go. Any git checkout is refused, since
    another copy of this repository is as public as this one.
    """
    repo = os.path.realpath(REPO)
    for name in core.FOLDERS:
        try:
            path = core.folder_path(out_dir, name)
        except OSError as e:
            return str(e)
        if os.path.commonpath([repo, path]) == repo:
            return "it is inside this public repository"
        while path != os.path.dirname(path):
            if os.path.lexists(os.path.join(path, ".git")):
                return f"it is inside a git checkout, {path}"
            path = os.path.dirname(path)
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Log one week's projections. Off unless --live is given.")
    ap.add_argument("--season", required=True)
    ap.add_argument("--week", type=int, required=True)
    ap.add_argument("--out-dir", required=True,
                    help="private folder, outside this public repository")
    ap.add_argument("--games", default=GAMES_GZ, help="nflverse games.csv.gz")
    ap.add_argument("--live", action="store_true",
                    help="make the requests and store the result")
    a = ap.parse_args(argv)
    out_dir = os.path.realpath(os.path.expanduser(a.out_dir))
    refused = destination_problem(out_dir)
    if refused:
        print(f"REFUSED: can't use {out_dir}: {refused}", file=sys.stderr)
        return 2
    try:
        schedule, _ = load_schedule(a.games, a.season, a.week)
        modified = schedule_file(a.games)["modified_at"]
    except (OSError, ValueError, KeyError) as e:
        print(f"REFUSED: no usable schedule: {e}", file=sys.stderr)
        return 2
    if not a.live:
        unknown = sum(g["kickoff_at"] is None for g in schedule.values())
        print(f"OFF: nothing requested or written. {a.season} week {a.week} "
              f"has {len(schedule)} games, {unknown} without a kickoff time. "
              "--live turns it on.", file=sys.stderr)
        now = core.utc_text(core._utc_now())
        stale = schedule_problem(modified, now, now)
        if stale:
            print(f"BEFORE A LIVE RUN: {stale}", file=sys.stderr)
        return 2
    try:
        core.check_storage(out_dir)
    except OSError as e:
        print(f"REFUSED: can't store a snapshot in {out_dir}: {e}",
              file=sys.stderr)
        return 2
    try:
        manifest, result = capture(out_dir, a.season, a.week, a.games)
    except Exception as e:  # noqa: BLE001 - reported, and exit is nonzero
        print(f"FAIL: no snapshot: {type(e).__name__}: {e}\nIf a response "
              f"arrived, it is in {os.path.join(out_dir, 'raw')}",
              file=sys.stderr)
        return 1
    cov = manifest["coverage"]
    print(f"{a.season} week {a.week}: {result} run {manifest['run_id']}, "
          f"{cov['players_with_projection']} players projected, "
          f"{cov['players_unavailable']} unavailable, "
          f"{cov['covered_games']}/{cov['expected_games']} games covered, "
          f"{len(manifest['details']['content']['game_lines']['games'])} "
          "game lines, "
          f"label={manifest['label']}")
    found = problems(manifest)
    for line in found:
        print(f"INCOMPLETE: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
