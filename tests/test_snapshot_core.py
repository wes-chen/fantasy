#!/usr/bin/env python3
"""Tests for bin/snapshot_core.py. Made-up data only, no network.

Run: python3 tests/test_snapshot_core.py
"""
import copy
import json
import multiprocessing
import os
import signal
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
import snapshot_core  # noqa: E402
from snapshot_core import (  # noqa: E402
    COVERAGE_POSITIONS, ConflictingRunError, InvalidSnapshotError,
    capture_snapshot, check_storage, row_eligibility, write_snapshot)

KICKOFF = "2099-09-13T17:00:00Z"
SCHEDULE_AS_OF = "2099-09-13T06:00:00Z"


def games(**kickoffs):
    """A schedule of made-up games, each between teams A-<id> and H-<id>."""
    return {game: {"kickoff_at": kickoff, "teams": [f"A-{game}", f"H-{game}"]}
            for game, kickoff in kickoffs.items()}


def row(player, game, value, **change):
    return {"player_id": player, "game_id": game, "team": f"A-{game}",
            "position": "QB", "metric": "pts_ppr", "value": value,
            "status": "unavailable" if value is None else "ok", **change}


def full_game(game, value=1.5):
    """One projected player at each position for both teams."""
    return [row(f"{side}{position}-{game}", game, value,
                team=f"{side}-{game}", position=position)
            for side in "AH" for position in COVERAGE_POSITIONS]


FIXTURE = {
    "season": "2099", "week": 1, "source": "made-up",
    "schedule": games(EARLY=KICKOFF, LATE="2099-09-13T20:25:00Z",
                      UNKNOWN=None),
    "rows": [row("P001", "EARLY", 12.5), row("P002", "EARLY", 0),
             row("P003", "LATE", None), row("P004", "UNKNOWN", 7.25)]}


def build(start, end, schedule=None, rows=None, as_of=SCHEDULE_AS_OF):
    """Capture made-up rows with the clock reading start, then end."""
    clock = [datetime.fromisoformat(t) for t in (start, end)]
    with mock.patch.object(snapshot_core, "_utc_now", side_effect=clock):
        return capture_snapshot(
            lambda: copy.deepcopy(FIXTURE["rows"]) if rows is None else rows,
            season=FIXTURE["season"], week=FIXTURE["week"],
            source=FIXTURE["source"],
            schedule=FIXTURE["schedule"] if schedule is None else schedule,
            schedule_as_of=as_of)


class CutoffTests(unittest.TestCase):
    def test_completed_before_kickoff_eligible(self):
        ok, reason = row_eligibility(
            "2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z", KICKOFF)
        self.assertTrue(ok)
        self.assertEqual(reason, "completed_before_kickoff")

    def test_completed_after_kickoff_ineligible(self):
        ok, reason = row_eligibility(
            "2099-09-13T17:30:00Z", "2099-09-13T17:35:00Z", KICKOFF)
        self.assertFalse(ok)
        self.assertEqual(reason, "completed_after_kickoff")

    def test_fetch_spanning_kickoff_ineligible(self):
        ok, reason = row_eligibility(
            "2099-09-13T16:59:00Z", "2099-09-13T17:01:00Z", KICKOFF)
        self.assertFalse(ok)
        self.assertEqual(reason, "fetch_spanned_kickoff")

    def test_completed_exactly_at_kickoff_ineligible(self):
        ok, _ = row_eligibility(
            "2099-09-13T16:55:00Z", KICKOFF, KICKOFF)
        self.assertFalse(ok)

    def test_unknown_schedule_fails_closed(self):
        ok, reason = row_eligibility(
            "2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z", None)
        self.assertFalse(ok)
        self.assertEqual(reason, "unknown_schedule")

    def test_game_absent_from_schedule_is_unknown(self):
        manifest, rows = build("2099-09-13T16:00:00Z",
                               "2099-09-13T16:05:00Z",
                               schedule=games(OTHER=KICKOFF))
        self.assertEqual(manifest["eligible_rows"], 0)
        self.assertEqual(manifest["label"], "not-pre-kickoff")
        self.assertTrue(all(r["eligibility_reason"] == "unknown_schedule"
                            for r in rows))

    def test_any_ineligible_row_forfeits_pre_kickoff_label(self):
        manifest, rows = build("2099-09-13T16:00:00Z",
                               "2099-09-13T16:05:00Z")
        self.assertEqual(manifest["label"], "not-pre-kickoff")
        self.assertEqual(manifest["eligible_rows"], 3)
        self.assertEqual(manifest["total_rows"], 4)

    def test_full_week_before_kickoff_earns_label(self):
        manifest, _ = build(
            "2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z",
            schedule=games(EARLY=KICKOFF, LATE="2099-09-13T20:25:00Z"),
            rows=full_game("EARLY") + full_game("LATE"))
        self.assertEqual(manifest["label"], "pre-kickoff")
        self.assertEqual(manifest["label_withheld_for"], [])


class ScheduleAgeTests(unittest.TestCase):
    """A schedule nobody can vouch for makes nothing pregame."""

    START, END = "2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z"

    def capture(self, as_of):
        return build(self.START, self.END, schedule=games(EARLY=KICKOFF),
                     rows=full_game("EARLY"), as_of=as_of)

    def test_current_schedule_is_trusted_up_to_the_limit(self):
        for as_of in (self.START, SCHEDULE_AS_OF, "2099-09-11T16:05:00Z"):
            with self.subTest(as_of=as_of):
                manifest, _ = self.capture(as_of)
                self.assertEqual(manifest["label"], "pre-kickoff")
                self.assertEqual(manifest["schedule_as_of"], as_of)

    def test_doubtful_schedule_makes_every_row_ineligible(self):
        for as_of, reason in (
                ("2099-09-11T16:04:59Z", "schedule_out_of_date"),
                ("2099-09-01T00:00:00Z", "schedule_out_of_date"),
                ("2099-09-13T16:00:01Z", "schedule_age_unknown"),
                (None, "schedule_age_unknown")):
            with self.subTest(as_of=as_of):
                manifest, rows = self.capture(as_of)
                self.assertEqual(manifest["label"], "not-pre-kickoff")
                self.assertEqual(manifest["label_withheld_for"],
                                 [reason, "ineligible_rows"])
                self.assertEqual(manifest["eligible_rows"], 0)
                self.assertEqual(manifest["schedule_as_of"], as_of)
                for r in rows:
                    self.assertFalse(r["pre_kickoff_eligible"])
                    self.assertEqual(r["eligibility_reason"], reason)

    def test_schedule_can_go_out_of_date_before_the_details(self):
        clock = [datetime.fromisoformat(t) for t in (
            self.START, self.END, self.END, "2099-09-13T16:06:00Z")]
        with mock.patch.object(snapshot_core, "_utc_now", side_effect=clock):
            manifest, _ = capture_snapshot(
                lambda: full_game("EARLY"), season="2099", week=1, source="x",
                schedule=games(EARLY=KICKOFF),
                schedule_as_of="2099-09-11T16:05:00Z", fetch_details=dict)
        self.assertEqual(manifest["label"], "pre-kickoff")
        self.assertEqual(manifest["details"]["pre_kickoff_games"], [])

    def test_age_must_be_given_and_valid_before_fetching(self):
        fetch = mock.Mock()
        run = {"season": "2099", "week": 1, "source": "x",
               "schedule": games(EARLY=KICKOFF)}
        with self.assertRaises(TypeError):
            capture_snapshot(fetch, **run)
        for bad in ("2099-09-13T06:00:00", "yesterday", 0, ""):
            with self.subTest(as_of=bad), self.assertRaises(ValueError):
                capture_snapshot(fetch, schedule_as_of=bad, **run)
        fetch.assert_not_called()

    def test_later_edit_of_the_age_is_caught(self):
        manifest, rows = self.capture("2099-09-01T00:00:00Z")
        manifest["schedule_as_of"] = SCHEDULE_AS_OF
        with tempfile.TemporaryDirectory() as out_dir:
            with self.assertRaises(InvalidSnapshotError):
                write_snapshot(out_dir, manifest, rows)


class ScheduleTests(unittest.TestCase):
    def test_bad_schedules_rejected_before_fetching(self):
        good = games(EARLY=KICKOFF)
        bad = [{}, [], None, {"EARLY": KICKOFF}, {"": good["EARLY"]},
               {"EARLY": {"kickoff_at": KICKOFF}},
               {"EARLY": {"kickoff_at": KICKOFF, "teams": ["A"]}},
               {"EARLY": {"kickoff_at": KICKOFF, "teams": ["A", "A"]}},
               {"EARLY": {"kickoff_at": KICKOFF, "teams": ["A", None]}},
               {"G1": {"kickoff_at": KICKOFF, "teams": ["A", "B"]},
                "G2": {"kickoff_at": KICKOFF, "teams": ["B", "C"]}}]
        for schedule in bad:
            fetch = mock.Mock()
            with self.subTest(schedule=schedule), \
                    self.assertRaises(ValueError):
                capture_snapshot(fetch, season="2099", week=1, source="x",
                                 schedule=schedule,
                                 schedule_as_of=SCHEDULE_AS_OF)
            fetch.assert_not_called()


class CoverageTests(unittest.TestCase):
    SCHEDULE = games(G1="2099-09-13T17:00:00Z", G2="2099-09-13T20:25:00Z")

    def capture(self, rows, schedule=None):
        manifest, _ = build("2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z",
                            schedule=schedule or self.SCHEDULE, rows=rows)
        return manifest

    def test_all_unavailable_does_not_earn_label(self):
        manifest = self.capture(full_game("G1", None) + full_game("G2", None))
        self.assertEqual(manifest["label"], "not-pre-kickoff")
        self.assertEqual(manifest["label_withheld_for"],
                         ["incomplete_coverage"])
        self.assertEqual(manifest["coverage"]["covered_team_positions"], 0)
        self.assertEqual(manifest["coverage"]["players_unavailable"], 24)

    def test_game_with_no_rows_is_reported_missing(self):
        coverage = self.capture(full_game("G1"))["coverage"]
        self.assertEqual(coverage["covered_games"], 1)
        self.assertEqual(coverage["expected_games"], 2)
        self.assertEqual(coverage["covered_team_positions"], 12)
        self.assertEqual(coverage["expected_team_positions"], 24)
        self.assertEqual(list(coverage["missing_team_positions"]), ["G2"])
        self.assertEqual(len(coverage["missing_team_positions"]["G2"]), 12)

    def test_one_missing_position_withholds_label_and_is_named(self):
        rows = [r for r in full_game("G1") + full_game("G2")
                if (r["team"], r["position"]) != ("H-G2", "K")]
        manifest = self.capture(rows)
        self.assertEqual(manifest["label"], "not-pre-kickoff")
        self.assertEqual(manifest["coverage"]["missing_team_positions"],
                         {"G2": ["H-G2 K"]})

    def test_other_stats_do_not_stand_in_for_a_projection(self):
        rows = full_game("G1") + full_game("G2")
        rows[0].update(metric="rec_yd")
        self.assertEqual(self.capture(rows)["coverage"][
            "missing_team_positions"], {"G1": ["A-G1 QB"]})

    def test_real_zero_counts_as_coverage(self):
        manifest = self.capture(full_game("G1", 0) + full_game("G2", 0))
        self.assertEqual(manifest["label"], "pre-kickoff")

    def test_unavailable_backup_does_not_forfeit_a_covered_game(self):
        manifest = self.capture(full_game("G1") + full_game("G2")
                                + [row("BACKUP", "G1", None)])
        self.assertEqual(manifest["label"], "pre-kickoff")
        self.assertEqual(manifest["coverage"]["players_unavailable"], 1)

    def test_player_pool_is_never_claimed_as_checked(self):
        manifest = self.capture(full_game("G1") + full_game("G2"))
        self.assertTrue(
            manifest["coverage"]["player_pool"].startswith("unverified"))

    def test_unknown_kickoff_withholds_label_even_without_rows(self):
        manifest = self.capture(full_game("G1"), schedule=games(
            G1=KICKOFF, G3=None))
        self.assertEqual(manifest["label"], "not-pre-kickoff")

    def test_both_reasons_are_reported(self):
        manifest = self.capture(full_game("G1") + [row("P1", "BYE", 2.0)])
        self.assertEqual(manifest["label_withheld_for"],
                         ["ineligible_rows", "incomplete_coverage"])


class TimestampTests(unittest.TestCase):
    BAD = [
        "2099-09-13T16:00:00",
        "2099-09-13T16:00:00-00:00",
        "2099-09-13T16:00:00 EST",
        "2099-09-13T16:00:00+25:00",
        "2099-09-13T16:00:00+24:00",
        "2099-09-13T16:00:00+05:60",
        "2099-09-13T16:00:00-05:99",
        "2099-09-13T24:00:00Z",
        "2099-09-13T16:60:00Z",
        "2099-09-13T16:00:60Z",
        "2099-09-13T16:00Z",
        "2099-09-13",
        "2099-02-30T16:00:00Z",
        "0001-01-01T00:00:00+05:00",
        "2099-09-13T16:00:00Z\n",
        "", None, 0,
    ]

    def test_zoneless_or_malformed_timestamps_rejected(self):
        good = ["2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z", KICKOFF]
        for bad in self.BAD:
            for position in range(3):
                if bad is None and position == 2:
                    continue
                times = list(good)
                times[position] = bad
                with self.subTest(bad=bad, position=position):
                    with self.assertRaises(ValueError):
                        row_eligibility(*times)

    def test_all_zoneless_timestamps_are_not_eligible(self):
        with self.assertRaises(ValueError):
            row_eligibility("2099-09-13T16:00:00", "2099-09-13T16:05:00",
                            "2099-09-13T17:00:00")

    def test_malformed_kickoff_never_reaches_a_snapshot(self):
        for bad in self.BAD:
            if bad is None:
                continue
            fetch = mock.Mock()
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                capture_snapshot(fetch, season="2099", week=1, source="fake",
                                 schedule=games(EARLY=bad),
                                 schedule_as_of=SCHEDULE_AS_OF)
            fetch.assert_not_called()

    def test_offsets_compare_as_instants(self):
        self.assertTrue(row_eligibility(
            "2099-09-13T09:00:00-07:00", "2099-09-13T09:59:00-07:00",
            KICKOFF)[0])
        self.assertFalse(row_eligibility(
            "2099-09-13T09:00:00-07:00", "2099-09-13T10:01:00-07:00",
            KICKOFF)[0])

    def test_same_instant_gives_one_run_id(self):
        def build(start, end, schedule=FIXTURE["schedule"],
                  as_of=SCHEDULE_AS_OF):
            return snapshot_core._build_snapshot(
                season="2099", week=1, source="fake", captured_start_at=start,
                captured_end_at=end, schedule=schedule, schedule_as_of=as_of,
                rows=copy.deepcopy(FIXTURE["rows"]))

        first, first_rows = build("2099-09-13T16:00:00Z",
                                  "2099-09-13T16:05:00.500Z")
        respelled = games(EARLY="2099-09-13T10:00:00-07:00",
                          LATE="2099-09-13T20:25:00.000+00:00", UNKNOWN=None)
        second, second_rows = build("2099-09-13T16:00:00+00:00",
                                    "2099-09-13T09:05:00.500000-07:00",
                                    schedule=respelled,
                                    as_of="2099-09-12T23:00:00.000-07:00")
        self.assertEqual(first, second)
        self.assertEqual(first_rows, second_rows)


class ClockTests(unittest.TestCase):
    """The wrapper owns the clock, so the caller can't misreport it."""

    ROWS = full_game("EARLY")

    def setUp(self):
        self.now = datetime(2099, 9, 13, 16, 59, tzinfo=timezone.utc)
        patcher = mock.patch.object(snapshot_core, "_utc_now",
                                    side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def capture(self, fetch, schedule=None):
        return capture_snapshot(fetch, season="2099", week=1, source="fake",
                                schedule=schedule or games(EARLY=KICKOFF),
                                schedule_as_of=SCHEDULE_AS_OF)

    def fetch_taking(self, **duration):
        def fetch():
            self.now += timedelta(**duration)
            return copy.deepcopy(self.ROWS)
        return fetch

    def test_fetch_that_crosses_kickoff_is_not_pregame(self):
        manifest, rows = self.capture(self.fetch_taking(minutes=2))
        self.assertEqual(manifest["captured_start_at"], "2099-09-13T16:59:00Z")
        self.assertEqual(manifest["captured_end_at"], "2099-09-13T17:01:00Z")
        self.assertEqual(rows[0]["eligibility_reason"], "fetch_spanned_kickoff")
        self.assertEqual(manifest["label"], "not-pre-kickoff")

    def test_fetch_that_finishes_in_time_is_pregame(self):
        manifest, _ = self.capture(self.fetch_taking(seconds=59))
        self.assertEqual(manifest["label"], "pre-kickoff")

    def test_caller_cannot_supply_capture_times(self):
        self.now += timedelta(hours=1)
        with self.assertRaises(TypeError):
            capture_snapshot(self.fetch_taking(seconds=1), season="2099",
                             week=1, source="fake",
                             schedule=games(EARLY=KICKOFF),
                             schedule_as_of=SCHEDULE_AS_OF,
                             captured_end_at="2099-09-13T16:00:00Z")
        self.assertFalse(hasattr(snapshot_core, "build_snapshot"))

    def test_unfinished_fetch_is_refused(self):
        with self.assertRaises(ValueError):
            self.capture(lambda: (row for row in self.ROWS))

    def test_bad_schedule_fails_before_fetching(self):
        fetch = mock.Mock()
        with self.assertRaises(ValueError):
            self.capture(fetch, schedule=games(EARLY="2099-09-13T17:00:00"))
        fetch.assert_not_called()

    def test_clock_moving_backwards_is_refused(self):
        with self.assertRaises(ValueError):
            self.capture(self.fetch_taking(minutes=-5))


    def test_details_run_on_their_own_clock(self):
        def slow_details():
            self.now += timedelta(minutes=5)
            return {"lines": 1}

        manifest, _ = capture_snapshot(
            self.fetch_taking(seconds=30), season="2099", week=1,
            source="fake", fetch_details=slow_details,
            schedule_as_of=SCHEDULE_AS_OF, schedule=games(
                EARLY=KICKOFF, LATER="2099-09-13T20:25:00Z"))
        self.assertEqual(manifest["captured_end_at"], "2099-09-13T16:59:30Z")
        self.assertEqual(manifest["eligible_rows"], 12)
        self.assertEqual(manifest["details"], {
            "content": {"lines": 1}, "pre_kickoff_games": ["LATER"],
            "captured_start_at": "2099-09-13T16:59:30Z",
            "captured_end_at": "2099-09-13T17:04:30Z"})


class RealClockTests(unittest.TestCase):
    def test_default_clock_brackets_the_fetch_in_utc(self):
        seen = []

        def fetch():
            seen.append(datetime.now(timezone.utc))
            return copy.deepcopy(ClockTests.ROWS)

        manifest, _ = capture_snapshot(
            fetch, season="2099", week=1, source="fake",
            schedule=games(EARLY=KICKOFF), schedule_as_of=None)
        start, end = (datetime.fromisoformat(manifest[k]) for k in
                      ("captured_start_at", "captured_end_at"))
        self.assertLessEqual(start, seen[0])
        self.assertLessEqual(seen[0], end)
        self.assertEqual(start.utcoffset(), timedelta(0))


class ValueTests(unittest.TestCase):
    def test_zero_is_distinct_from_unavailable(self):
        _, rows = build("2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z")
        by_id = {r["player_id"]: r for r in rows}
        self.assertEqual(by_id["P002"]["value"], 0)
        self.assertEqual(by_id["P002"]["status"], "ok")
        self.assertIsNone(by_id["P003"]["value"])
        self.assertEqual(by_id["P003"]["status"], "unavailable")

    def test_malformed_rows_rejected(self):
        no_value = row("P1", "EARLY", 1)
        del no_value["value"]
        bad_cases = [
            [], ["row"], [no_value],
            [row("P1", "EARLY", None, status="ok")],
            [row("P1", "EARLY", "high")],
            [row("P1", "EARLY", 1), row("P1", "EARLY", 2)],
            *([row("P1", "EARLY", 1, **{field: bad})]
              for field in ("player_id", "game_id", "team", "position",
                            "metric") for bad in (None, "", 7)),
        ]
        for rows in bad_cases:
            with self.assertRaises(ValueError):
                build("2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z",
                      rows=rows)


    def _reject(self, **change):
        changed = {**row("P1", "EARLY", 1), **change}
        with self.subTest(**{k: str(v)[:30] for k, v in change.items()}):
            with self.assertRaises(ValueError):
                build("2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z",
                      rows=[changed])

    def test_unchanged_row_is_accepted(self):
        manifest, _ = build("2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z",
                            rows=[row("P1", "EARLY", 1)])
        self.assertEqual(manifest["total_rows"], 1)

    def test_non_numbers_rejected(self):
        for value in (True, False, float("nan"), float("inf"),
                      float("-inf"), 10 ** 400, "5", [5]):
            self._reject(value=value)
            self._reject(value=value, status="unavailable")

    def test_status_and_value_must_agree(self):
        self._reject(value=5, status="unavailable")
        self._reject(value=0, status="unavailable")
        self._reject(value=None, status="ok")
        for status in ("stale", "OK", "confirmed"):
            self._reject(status=status)
            self._reject(status=status, value=None)

    def test_non_finite_extra_field_rejected(self):
        self._reject(stats={"rec_yd": float("nan")})

    def test_caller_cannot_supply_derived_fields(self):
        self._reject(pre_kickoff_eligible=True)
        self._reject(kickoff_at="2099-09-14T17:00:00Z")

    def test_bad_run_details_rejected(self):
        for change in ({"week": True}, {"week": 0}, {"week": "1"},
                       {"season": 2099}, {"season": ""}, {"source": None}):
            with self.subTest(**change), \
                    mock.patch.dict(FIXTURE, change), \
                    self.assertRaises(ValueError):
                build("2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z")


class PreservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest, self.rows = build(
            "2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z")

    def _read(self, suffix):
        path = os.path.join(self.tmp.name, "runs",
                            self.manifest["run_id"] + suffix)
        with open(path) as fh:
            return fh.read()

    def test_run_id_is_deterministic_content_hash(self):
        again, _ = build("2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z")
        self.assertEqual(again["run_id"], self.manifest["run_id"])
        changed_rows = copy.deepcopy(FIXTURE["rows"])
        changed_rows[0]["value"] = 99.0
        changed, _ = build("2099-09-13T16:00:00Z",
                           "2099-09-13T16:05:00Z", rows=changed_rows)
        self.assertNotEqual(changed["run_id"], self.manifest["run_id"])

    def test_duplicate_write_suppressed_original_untouched(self):
        self.assertEqual(write_snapshot(self.tmp.name, self.manifest,
                                        self.rows), "written")
        before = (self._read(".jsonl"), self._read(".manifest.json"))
        self.assertEqual(write_snapshot(self.tmp.name, self.manifest,
                                        self.rows), "duplicate_suppressed")
        self.assertEqual((self._read(".jsonl"),
                          self._read(".manifest.json")), before)

    def test_conflicting_content_same_run_id_rejected(self):
        write_snapshot(self.tmp.name, self.manifest, self.rows)
        before = self._read(".jsonl")
        tampered = copy.deepcopy(self.rows)
        tampered[0]["value"] = 12345
        with self.assertRaises(ConflictingRunError):
            write_snapshot(self.tmp.name, self.manifest, tampered)
        self.assertEqual(self._read(".jsonl"), before)

    def test_different_run_coexists_earlier_preserved(self):
        write_snapshot(self.tmp.name, self.manifest, self.rows)
        later_manifest, later_rows = build(
            "2099-09-13T18:00:00Z", "2099-09-13T18:05:00Z")
        self.assertEqual(later_manifest["label"], "not-pre-kickoff")
        self.assertEqual(write_snapshot(self.tmp.name, later_manifest,
                                        later_rows), "written")
        runs = sorted(os.listdir(os.path.join(self.tmp.name, "runs")))
        self.assertEqual(len([r for r in runs
                              if r.endswith(".manifest.json")]), 2)
        earlier = json.loads(self._read(".manifest.json"))
        self.assertEqual(earlier["eligible_rows"], 3)


def _killed_between_files(out_dir, manifest, rows):
    """Child process: die for real right after the first file appears."""
    real_link = os.link

    def link_then_die(src, dst):
        real_link(src, dst)
        os.kill(os.getpid(), signal.SIGKILL)

    os.link = link_then_die
    write_snapshot(out_dir, manifest, rows)


def _racing_writer(barrier, results, out_dir, manifest, rows):
    barrier.wait()
    results.put(write_snapshot(out_dir, manifest, rows))


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = os.path.join(self.tmp.name, "runs")
        self.manifest, self.rows = build(
            "2099-09-13T16:00:00Z", "2099-09-13T16:05:00Z")
        base = os.path.join(self.runs, self.manifest["run_id"])
        self.data_path, self.manifest_path = (
            base + ".jsonl", base + ".manifest.json")

    def write(self):
        return write_snapshot(self.tmp.name, self.manifest, self.rows)

    def files(self):
        found = {}
        for name in os.listdir(self.runs) if os.path.isdir(self.runs) else ():
            with open(os.path.join(self.runs, name), "rb") as fh:
                found[name] = fh.read()
        return found

    def expected(self):
        """What a clean write leaves, from a separate directory."""
        with tempfile.TemporaryDirectory() as clean:
            write_snapshot(clean, self.manifest, self.rows)
            self.runs, runs = os.path.join(clean, "runs"), self.runs
            try:
                return self.files()
            finally:
                self.runs = runs


    def test_altered_snapshot_rejected_on_first_write(self):
        def change(target, key, value):
            def apply(manifest, rows):
                (manifest if target == "manifest" else rows[0])[key] = value
            return apply
        edits = {
            "value": change("row", "value", 777),
            "value to true": change("row", "value", True),
            "value to NaN": change("row", "value", float("nan")),
            "eligibility": change("row", "pre_kickoff_eligible", False),
            "row kickoff": change("row", "kickoff_at", None),
            "label": change("manifest", "label", "pre-kickoff"),
            "capture time": change("manifest", "captured_end_at",
                                   "2099-09-13T15:00:00Z"),
            "schedule": change("manifest", "schedule", {}),
            "coverage": change("manifest", "coverage", {}),
            "details": change("manifest", "details", {"added": "later"}),
            "hash": change("manifest", "content_sha256", "0" * 64),
            "run_id": change("manifest", "run_id", "0" * 32),
            "run_id path": change("manifest", "run_id", "../escaped"),
            "extra field": change("manifest", "note", "x"),
            "row removed": lambda manifest, rows: rows.pop(),
            "row order": lambda manifest, rows: rows.reverse(),
            "field removed": lambda manifest, rows: manifest.pop("source"),
        }
        for name, edit in edits.items():
            manifest, rows = copy.deepcopy((self.manifest, self.rows))
            edit(manifest, rows)
            with self.subTest(edit=name):
                with self.assertRaises(InvalidSnapshotError):
                    write_snapshot(self.tmp.name, manifest, rows)
                self.assertEqual(os.listdir(self.tmp.name), [])


    def test_retry_finishes_a_write_that_failed_between_files(self):
        real_link, calls = os.link, []

        def fail_second(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("simulated failure between files")
            real_link(src, dst)

        with mock.patch.object(snapshot_core.os, "link", fail_second):
            with self.assertRaises(OSError):
                self.write()
        self.assertEqual(list(self.files()), [os.path.basename(self.data_path)])
        self.assertEqual(self.write(), "completed_partial_write")
        self.assertEqual(self.files(), self.expected())
        self.assertEqual(self.write(), "duplicate_suppressed")

    def test_retry_after_the_process_is_killed_between_files(self):
        child = multiprocessing.get_context("fork").Process(
            target=_killed_between_files,
            args=(self.tmp.name, self.manifest, self.rows))
        child.start()
        child.join(30)
        self.assertEqual(child.exitcode, -signal.SIGKILL)
        self.assertTrue(os.path.exists(self.data_path))
        self.assertFalse(os.path.exists(self.manifest_path))
        self.assertEqual(self.write(), "completed_partial_write")
        kept = {name: content for name, content in self.files().items()
                if not name.endswith(".tmp")}
        self.assertEqual(kept, self.expected())

    def test_partial_write_with_different_data_is_a_conflict(self):
        os.makedirs(self.runs)
        with open(self.data_path, "w") as fh:
            fh.write("EARLIER EVIDENCE\n")
        with self.assertRaises(ConflictingRunError):
            self.write()
        self.assertEqual(list(self.files().values()), [b"EARLIER EVIDENCE\n"])

    def test_conflicting_manifest_adds_no_data_file(self):
        os.makedirs(self.runs)
        with open(self.manifest_path, "w") as fh:
            fh.write("{}\n")
        with self.assertRaises(ConflictingRunError):
            self.write()
        self.assertEqual(list(self.files().values()), [b"{}\n"])


    def test_file_that_appears_after_the_check_is_kept(self):
        real_mkstemp = tempfile.mkstemp

        def other_writer_first(*args, **kwargs):
            if not os.path.exists(self.data_path):
                with open(self.data_path, "w") as fh:
                    fh.write("EARLIER EVIDENCE\n")
            return real_mkstemp(*args, **kwargs)

        with mock.patch.object(snapshot_core.tempfile, "mkstemp",
                               other_writer_first):
            with self.assertRaises(ConflictingRunError):
                self.write()
        self.assertEqual(list(self.files().values()), [b"EARLIER EVIDENCE\n"])

    def test_no_hard_links_fails_without_writing(self):
        with mock.patch.object(snapshot_core.os, "link",
                               side_effect=PermissionError("not supported")):
            with self.assertRaises(PermissionError):
                self.write()
        self.assertEqual(self.files(), {})

    def test_linked_folder_gets_nothing(self):
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        os.mkdir(elsewhere)
        for target in (elsewhere, os.path.join(self.tmp.name, "gone")):
            os.symlink(target, self.runs)
            with self.subTest(target=target):
                for attempt in (self.write,
                                lambda: check_storage(self.tmp.name)):
                    with self.assertRaisesRegex(OSError, "runs is a link"):
                        attempt()
                self.assertEqual(os.listdir(elsewhere), [])
                self.assertFalse(os.path.lexists(
                    os.path.join(self.tmp.name, "gone")))
            os.unlink(self.runs)

    def test_storage_check_leaves_only_empty_folders(self):
        out_dir = os.path.join(self.tmp.name, "new")

        def left():
            return [(name, os.listdir(os.path.join(out_dir, name)))
                    for name in sorted(os.listdir(out_dir))]

        empty = [("raw", []), ("runs", [])]
        check_storage(out_dir)
        self.assertEqual(left(), empty)
        with mock.patch.object(snapshot_core.os, "link",
                               side_effect=PermissionError("not supported")):
            with self.assertRaises(PermissionError):
                check_storage(out_dir)
        self.assertEqual(left(), empty)

    def test_simultaneous_writers_leave_one_intact_run(self):
        context = multiprocessing.get_context("fork")
        for _ in range(10):
            with tempfile.TemporaryDirectory() as out_dir:
                barrier, results = context.Barrier(6), context.Queue()
                writers = [context.Process(
                    target=_racing_writer,
                    args=(barrier, results, out_dir, self.manifest, self.rows))
                    for _ in range(6)]
                for writer in writers:
                    writer.start()
                outcomes = [results.get(timeout=30) for _ in writers]
                for writer in writers:
                    writer.join(30)
                self.assertIn(sorted(o for o in outcomes
                                     if o != "duplicate_suppressed"),
                              [["written"], ["completed_partial_write"] * 2])
                self.runs = os.path.join(out_dir, "runs")
                self.assertEqual(self.files(), self.expected())


if __name__ == "__main__":
    unittest.main()
