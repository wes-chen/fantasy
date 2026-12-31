#!/usr/bin/env python3
"""Append-only, tamper-checked snapshots of pregame projections.

Used by log_projections.py. Ported from the reviewed prototype in the
private sanctum repo (#14, PR #32). No network code, stdlib only.

  1. Cutoff: a row is pre-kickoff eligible only if the fetch completed
     strictly before a known kickoff. Late, spanning, exactly-at and
     unknown-schedule captures are ineligible. So is everything captured
     with a schedule that is out of date or of unknown age, because its
     kickoffs may have moved.
  2. Clock: capture_snapshot reads the time around the fetch itself.
     Nothing takes a capture time from the caller.
  3. Preservation: run_id is a content hash, and files are created once
     and never replaced.
  4. Missing vs zero: null with status "unavailable" is distinct from a
     real 0.
  5. Label: derived from eligibility and coverage, never supplied.
  6. Place: files go into real folders under the one chosen. A link in
     place of such a folder is refused, because it could lead anywhere.
"""
import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone

SCHEMA_VERSION = "projections-1"
SCHEDULE_MAX_AGE = timedelta(hours=48)  # kickoffs get moved
FOLDERS = ("raw", "runs")

_CLOCK = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_TIMESTAMP = re.compile(
    rf"[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T{_CLOCK}:[0-5][0-9]"
    rf"(?:\.[0-9]{{1,6}})?(?:Z|(?!-00:00)[+-]{_CLOCK})")


def parse_ts(value, field):
    """Return an aware UTC datetime, or raise ValueError."""
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError(
            f"{field} must be an ISO timestamp with a time zone: {value!r}")
    try:
        return datetime.fromisoformat(
            value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{field} is not a valid timestamp: {value!r}") from exc


def utc_text(moment):
    """One spelling per instant, so equal instants hash the same."""
    return moment.isoformat().replace("+00:00", "Z")


def normalize_schedule(schedule):
    """{game_id: {"kickoff_at": time or None, "teams": [away, home]}}"""
    if not isinstance(schedule, dict) or not schedule:
        raise ValueError("schedule must be a non-empty object keyed by game_id")
    normalized, playing = {}, set()
    for game_id, game in schedule.items():
        if not isinstance(game_id, str) or not game_id:
            raise ValueError("schedule game_id must be a non-empty string")
        if not isinstance(game, dict) or set(game) != {"kickoff_at", "teams"}:
            raise ValueError(f"{game_id} needs exactly kickoff_at and teams")
        teams, kickoff = game["teams"], game["kickoff_at"]
        if (not isinstance(teams, list) or len(teams) != 2
                or not all(isinstance(t, str) and t for t in teams)
                or teams[0] == teams[1] or playing & set(teams)):
            raise ValueError(
                f"{game_id} needs two teams that play no other game: {teams!r}")
        playing |= set(teams)
        normalized[game_id] = {
            "teams": list(teams),
            "kickoff_at": None if kickoff is None else utc_text(
                parse_ts(kickoff, f"kickoff_at for {game_id}"))}
    return normalized


def row_eligibility(captured_start_at, captured_end_at, kickoff_at):
    """Return (eligible: bool, reason: str) for one game row.

    Eligible only when the fetch *completed* strictly before a known
    kickoff. Unknown schedule fails closed.
    """
    start = parse_ts(captured_start_at, "captured_start_at")
    end = parse_ts(captured_end_at, "captured_end_at")
    if end < start:
        raise ValueError("captured_end_at precedes captured_start_at")
    if kickoff_at is None:
        return False, "unknown_schedule"
    kickoff = parse_ts(kickoff_at, "kickoff_at")
    if end < kickoff:
        return True, "completed_before_kickoff"
    if start < kickoff <= end:
        return False, "fetch_spanned_kickoff"
    if end == kickoff:
        return False, "completed_at_kickoff_not_before"
    return False, "completed_after_kickoff"


def schedule_doubt(schedule_as_of, captured_start_at, captured_end_at):
    """Why the schedule's kickoffs can't be relied on, or None if they can.

    schedule_as_of is when the schedule was obtained. None, or a time after
    the capture began, means nobody knows how old it is.
    """
    if schedule_as_of is None:
        return "schedule_age_unknown"
    as_of = parse_ts(schedule_as_of, "schedule_as_of")
    if as_of > parse_ts(captured_start_at, "captured_start_at"):
        return "schedule_age_unknown"
    age = parse_ts(captured_end_at, "captured_end_at") - as_of
    return "schedule_out_of_date" if age > SCHEDULE_MAX_AGE else None


STATUSES = ("ok", "unavailable")
DERIVED_FIELDS = ("kickoff_at", "pre_kickoff_eligible", "eligibility_reason")


def _is_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _canonical(obj):
    """Hashing form. Refuses NaN and infinity anywhere, extra fields too."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _validate_run(season, week, source):
    for field, value in (("season", season), ("source", source)):
        if not isinstance(value, str) or not value:
            raise ValueError(f"{field} must be a non-empty string")
    if isinstance(week, bool) or not isinstance(week, int) or week < 1:
        raise ValueError("week must be a positive integer")


def _validate_rows(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("rows must be a non-empty list")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each row must be an object")
        for field in ("player_id", "game_id", "team", "position",
                      "metric", "status"):
            if not isinstance(row.get(field), str) or not row[field]:
                raise ValueError(f"row missing non-empty string field: {field}")
        if "value" not in row:
            raise ValueError("row missing 'value' (use null for unavailable)")
        for field in DERIVED_FIELDS:
            if field in row:
                raise ValueError(f"row may not supply derived field: {field}")
        value, status = row["value"], row["status"]
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}: {status!r}")
        if status == "ok" and not _is_finite_number(value):
            raise ValueError("status 'ok' needs a finite number")
        if status == "unavailable" and value is not None:
            raise ValueError("status 'unavailable' needs a null value")
        key = (row["player_id"], row["game_id"], row["metric"])
        if key in seen:
            raise ValueError(f"duplicate row key: {key}")
        seen.add(key)


# Every team fields these, so a scheduled team without a real projection at
# one of them means the feed was incomplete. This is a floor that needs no
# outside player list. It can't show that a particular player is missing.
COVERAGE_METRIC = "pts_ppr"
COVERAGE_POSITIONS = ("QB", "RB", "WR", "TE", "K", "DEF")
PLAYER_POOL = "unverified: no authorized list of expected players"


def _coverage(schedule, rows):
    """What the schedule promised against what has a real value."""
    filled = {(row["game_id"], row["team"], row["position"]) for row in rows
              if row["status"] == "ok" and row["metric"] == COVERAGE_METRIC}
    missing = {}
    for game_id, game in schedule.items():
        gaps = [f"{team} {position}" for team in game["teams"]
                for position in COVERAGE_POSITIONS
                if (game_id, team, position) not in filled]
        if gaps:
            missing[game_id] = gaps
    expected = len(schedule) * 2 * len(COVERAGE_POSITIONS)
    projected = {status: len({row["player_id"] for row in rows
                              if row["metric"] == COVERAGE_METRIC
                              and row["status"] == status})
                 for status in STATUSES}
    return {
        "expected_games": len(schedule),
        "covered_games": len(schedule) - len(missing),
        "expected_team_positions": expected,
        "covered_team_positions": expected - sum(map(len, missing.values())),
        "missing_team_positions": missing,
        "players_with_projection": projected["ok"],
        "players_unavailable": projected["unavailable"],
        "player_pool": PLAYER_POOL,
    }


def _build_snapshot(*, season, week, source, captured_start_at,
                    captured_end_at, schedule, schedule_as_of, rows,
                    details=None):
    """Validate + annotate rows; derive label; compute immutable run_id.

    Private: it believes the times it is given. capture_snapshot is the
    way in, because it reads them itself.

    A game absent from the schedule is unknown-schedule (ineligible), not
    an error.
    """
    captured_start_at = utc_text(parse_ts(captured_start_at, "captured_start_at"))
    captured_end_at = utc_text(parse_ts(captured_end_at, "captured_end_at"))
    schedule = normalize_schedule(schedule)
    if schedule_as_of is not None:
        schedule_as_of = utc_text(parse_ts(schedule_as_of, "schedule_as_of"))
    doubt = schedule_doubt(schedule_as_of, captured_start_at, captured_end_at)
    _validate_run(season, week, source)
    _validate_rows(rows)
    annotated = []
    for row in sorted(rows, key=lambda r: (r["player_id"], r["game_id"], r["metric"])):
        kickoff = schedule.get(row["game_id"], {}).get("kickoff_at")
        eligible, reason = row_eligibility(
            captured_start_at, captured_end_at, kickoff)
        if doubt:
            eligible, reason = False, doubt
        annotated.append({**row, "kickoff_at": kickoff,
                          "pre_kickoff_eligible": eligible,
                          "eligibility_reason": reason})
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "season": season,
        "week": week,
        "source": source,
        "captured_start_at": captured_start_at,
        "captured_end_at": captured_end_at,
        "schedule": schedule,
        "schedule_as_of": schedule_as_of,
        "eligible_rows": sum(r["pre_kickoff_eligible"] for r in annotated),
        "total_rows": len(annotated),
        "details": details,
    }
    manifest["coverage"] = _coverage(schedule, annotated)
    reasons = [doubt] if doubt else []
    if manifest["eligible_rows"] < manifest["total_rows"]:
        reasons.append("ineligible_rows")
    if manifest["coverage"]["missing_team_positions"]:
        reasons.append("incomplete_coverage")
    manifest["label"] = "not-pre-kickoff" if reasons else "pre-kickoff"
    manifest["label_withheld_for"] = reasons
    digest = hashlib.sha256(_canonical(
        {"manifest": manifest, "rows": annotated}).encode()).hexdigest()
    manifest["run_id"] = digest[:32]
    manifest["content_sha256"] = digest
    return manifest, annotated


def _utc_now():
    return datetime.now(timezone.utc)


def timed(fetch):
    """Run fetch() between two clock reads: (result, started, ended)."""
    started = _utc_now()
    result = fetch()
    return result, utc_text(started), utc_text(_utc_now())


def capture_snapshot(fetch, *, season, week, source, schedule,
                     schedule_as_of, fetch_details=None):
    """Run fetch() between two clock reads and build the snapshot.

    The only public way to make a snapshot. There is no argument for the
    capture time, so late data can't be passed off as pregame. fetch must
    make every request itself and return finished rows as a list; a
    generator is refused, because it would do its work after the second
    clock read. The schedule is checked first, so a bad one fails before
    any request instead of throwing away what was fetched. schedule_as_of is
    when the schedule was obtained, or None if that isn't known; without a
    recent one the data is kept, but no row counts as pregame.

    fetch_details runs afterwards on its own clock, so a slow extra source
    can't push the projections past kickoff. Its result is stored under
    "details" with the games that hadn't kicked off when it finished.
    """
    schedule = normalize_schedule(schedule)
    if schedule_as_of is not None:
        parse_ts(schedule_as_of, "schedule_as_of")
    _validate_run(season, week, source)
    rows, started, ended = timed(fetch)
    _validate_rows(rows)
    details = None
    if fetch_details is not None:
        content, details_started, details_ended = timed(fetch_details)
        details = {
            "content": content,
            "captured_start_at": details_started,
            "captured_end_at": details_ended,
            "pre_kickoff_games": sorted(
                game_id for game_id, game in schedule.items()
                if row_eligibility(details_started, details_ended,
                                   game["kickoff_at"])[0]
                and not schedule_doubt(schedule_as_of, details_started,
                                       details_ended))}
    return _build_snapshot(
        season=season, week=week, source=source, captured_start_at=started,
        captured_end_at=ended, schedule=schedule,
        schedule_as_of=schedule_as_of, rows=rows, details=details)


class InvalidSnapshotError(ValueError):
    """The manifest and rows aren't what capture_snapshot produced."""


class ConflictingRunError(RuntimeError):
    pass


def _check_intact(manifest, rows):
    """Rebuild the snapshot from its own inputs and require the same result.

    Covers the hash, run_id, label, counts, eligibility and row order, so an
    edit to any of them is caught before the first write. It can't prove
    where the data came from: whoever can run this module can build a new
    snapshot with a matching hash.
    """
    try:
        rebuilt = _build_snapshot(
            **{field: manifest[field] for field in (
                "season", "week", "source", "captured_start_at",
                "captured_end_at", "schedule", "schedule_as_of",
                "details")},
            rows=[{k: v for k, v in row.items() if k not in DERIVED_FIELDS}
                  for row in rows])
        same = _canonical(rebuilt) == _canonical([manifest, rows])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InvalidSnapshotError(f"snapshot is not valid: {exc}") from exc
    if not same:
        raise InvalidSnapshotError(
            "manifest or rows were changed after the snapshot was built")


def _read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create_file(path, content):
    """Put a complete file at path, or leave path alone.

    Returns True if this call created it and False if an identical file was
    there. The content goes to a temp file first, and os.link then fails if
    path exists, where os.rename would replace it. A filesystem without hard
    links raises OSError here and nothing is written to path.
    """
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            if _read_bytes(path) != content:
                raise ConflictingRunError(
                    f"{os.path.basename(path)} already exists with different "
                    "content; refusing to overwrite") from None
            return False
        _sync_directory(os.path.dirname(path))
        return True
    finally:
        os.unlink(tmp)


def folder_path(out_dir, name):
    """out_dir/name, which must be a real folder or not exist yet.

    A link is refused wherever it leads, so files can't end up outside the
    folder that was checked.
    """
    path = os.path.join(out_dir, name)
    if os.path.islink(path):
        raise NotADirectoryError(f"{name} is a link, not a folder")
    if os.path.lexists(path) and not os.path.isdir(path):
        raise NotADirectoryError(f"{name} is not a folder")
    return path


def open_folder(out_dir, name):
    """Create out_dir/name if needed and return its path."""
    path = folder_path(out_dir, name)
    os.makedirs(path, exist_ok=True)
    return folder_path(out_dir, name)


def check_storage(out_dir):
    """Raise OSError now if out_dir can't take a snapshot.

    Called before a request, because a pregame response can't be fetched
    again after kickoff.
    """
    for path in [open_folder(out_dir, name) for name in FOLDERS]:
        with tempfile.TemporaryDirectory(dir=path, prefix=".check-") as probe:
            create_file(os.path.join(probe, "probe"), b"")


def write_snapshot(out_dir, manifest, rows):
    """Write runs/<run_id>.{jsonl,manifest.json}, append-only.

    The manifest goes last and marks the run as complete, so readers must
    ignore a .jsonl that has no manifest.

    Returns "written", "duplicate_suppressed" when both files were already
    there, or "completed_partial_write" when an interrupted write had left
    only one. Raises InvalidSnapshotError if the snapshot was altered, and
    ConflictingRunError if the run_id is taken by different content. No
    failure changes a file that was already there.
    """
    runs_dir = folder_path(out_dir, "runs")
    try:
        _check_intact(manifest, rows)
    except InvalidSnapshotError as exc:
        run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
        if isinstance(run_id, str) and re.fullmatch("[0-9a-f]{32}", run_id) \
                and os.path.exists(
                    os.path.join(runs_dir, f"{run_id}.manifest.json")):
            raise ConflictingRunError(
                f"run {run_id} already exists with different content; "
                "refusing to overwrite") from exc
        raise
    base = os.path.join(runs_dir, manifest["run_id"])
    files = [
        (base + ".jsonl", "".join(
            json.dumps(r, sort_keys=True, allow_nan=False) + "\n"
            for r in rows).encode()),
        (base + ".manifest.json", (json.dumps(
            manifest, indent=1, sort_keys=True, allow_nan=False)
            + "\n").encode()),
    ]
    open_folder(out_dir, "runs")
    for path, content in files:
        existing = _read_bytes(path)
        if existing is not None and existing != content:
            raise ConflictingRunError(
                f"{os.path.basename(path)} already exists with different "
                "content; refusing to overwrite")
    created = [create_file(path, content) for path, content in files]
    if all(created):
        return "written"
    return "completed_partial_write" if any(created) else "duplicate_suppressed"
