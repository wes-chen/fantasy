#!/usr/bin/env python3
"""Tests for bin/log_projections.py. Made-up teams and players, no network.

Run: python3 tests/test_projection_logger.py
"""
import contextlib
import csv
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SKILL, "bin"))
import log_projections as lp  # noqa: E402
import snapshot_core  # noqa: E402

THURSDAY = {"season": "2099", "week": "17", "game_type": "REG",
            "game_id": "2099_17_AAA_BBB", "gameday": "2099-12-31",
            "gametime": "20:15", "away_team": "AAA", "home_team": "BBB"}
# nflverse says LA where Sleeper says LAR.
SUNDAY = {**THURSDAY, "game_id": "2099_17_CCC_LA", "gameday": "2100-01-03",
          "gametime": "13:00", "away_team": "CCC", "home_team": "LA"}
OTHER_WEEK = {**THURSDAY, "week": "16", "game_id": "2099_16_AAA_LA",
              "home_team": "LA"}
THURSDAY_KICKOFF = "2100-01-01T01:15:00Z"
SUNDAY_KICKOFF = "2100-01-03T18:00:00Z"
WEDNESDAY = datetime(2099, 12, 30, 17, tzinfo=timezone.utc)
FRIDAY = datetime(2100, 1, 1, 17, tzinfo=timezone.utc)


def player(team, opponent, date, position, points=9.5, **change):
    return {"player_id": f"{team}-{position}", "team": team,
            "opponent": opponent, "date": date, "updated_at": 1,
            "player": {"first_name": "Made", "last_name": "Up",
                       "position": position},
            "stats": {} if points is None else {"pts_ppr": points, "rec": 2},
            **change}


def full_week():
    return [player(team, opponent, date, position)
            for team, opponent, date in (
                ("AAA", "BBB", "2099-12-31"), ("BBB", "AAA", "2099-12-31"),
                ("CCC", "LAR", "2100-01-03"), ("LAR", "CCC", "2100-01-03"))
            for position in lp.POSITIONS]


class LoggerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.out_dir = os.path.join(tmp.name, "private")
        self.games = os.path.join(tmp.name, "games.csv")
        self.write_games(THURSDAY, SUNDAY, OTHER_WEEK)
        self.body = json.dumps(full_week()).encode()
        self.fetch_takes = timedelta(seconds=2)
        self.set_clock(WEDNESDAY)
        self.lines = mock.Mock(side_effect=lambda *a: (
            [{"away": "CCC", "home": "LA", "line": 3.5}], []))
        self.urlopen = mock.Mock(side_effect=self.respond)
        for target, name, new in (
                (snapshot_core, "_utc_now", lambda: self.now),
                (lp.urllib.request, "urlopen", self.urlopen),
                (lp.fi, "fetch_week_odds", self.lines),
                (os.path, "lexists", self.lexists)):
            patcher = mock.patch.object(target, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def lexists(self, path, real=os.path.lexists):
        """Hide a checkout around the temp folder, so tests pass in one."""
        outside = not path.startswith(os.path.realpath(self.root) + os.sep)
        return real(path) and not (
            outside and os.path.basename(path) == ".git")

    def write_games(self, *rows):
        with open(self.games, "w", newline="") as fh:
            writer = csv.DictWriter(fh, THURSDAY)
            writer.writeheader()
            writer.writerows(rows)

    def set_clock(self, now, schedule_age=timedelta(hours=1)):
        self.now = now
        modified = (now - schedule_age).timestamp()
        os.utime(self.games, (modified, modified))

    def respond(self, request, timeout):
        self.now += self.fetch_takes
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = self.body
        response.headers = {"Date": "made-up date"}
        return response

    def feed(self, entries):
        self.body = json.dumps(entries).encode()

    def run_logger(self, *extra, out_dir=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lp.main(["--season", "2099", "--week", "17", "--games",
                            self.games, "--out-dir", out_dir or self.out_dir,
                            *extra])
        self.err = err.getvalue()
        return code

    def names(self, folder):
        path = os.path.join(self.out_dir, folder)
        return sorted(os.listdir(path)) if os.path.isdir(path) else []

    def runs(self):
        """[(manifest, rows)], oldest capture first."""
        found = []
        for name in self.names("runs"):
            if name.endswith(".manifest.json"):
                base = os.path.join(self.out_dir, "runs", name)
                with open(base) as fh:
                    manifest = json.load(fh)
                with open(base.replace(".manifest.json", ".jsonl")) as fh:
                    found.append((manifest, [json.loads(x) for x in fh]))
        return sorted(found, key=lambda run: run[0]["captured_start_at"])

    # Off, and refusals before any request.

    def assert_nothing_happened(self):
        self.urlopen.assert_not_called()
        self.lines.assert_not_called()
        self.assertFalse(os.path.exists(self.out_dir))

    def test_off_by_default(self):
        self.assertEqual(self.run_logger(), 2)
        self.assertIn("OFF: nothing requested or written", self.err)
        self.assertIn("2 games, 0 without a kickoff", self.err)
        self.assert_nothing_happened()

    def test_public_repository_refused_even_through_a_link(self):
        link = os.path.join(self.root, "looks-private")
        os.symlink(SKILL, link)
        for out_dir in (SKILL, os.path.join(SKILL, "data", "projections"),
                        os.path.join(link, "data")):
            with self.subTest(out_dir=out_dir):
                self.assertEqual(self.run_logger("--live", out_dir=out_dir), 2)
                self.assertIn("inside this public repository", self.err)
        self.assert_nothing_happened()

    def test_linked_subfolder_refused_before_any_request(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        inside = tempfile.mkdtemp(prefix=".link-target-", dir=SKILL)
        self.addCleanup(shutil.rmtree, inside)
        os.mkdir(elsewhere)
        for folder in ("raw", "runs"):
            for target in (inside, elsewhere, os.path.join(self.root, "gone")):
                for flags in ((), ("--live",)):
                    out_dir = tempfile.mkdtemp(dir=self.root)
                    os.symlink(target, os.path.join(out_dir, folder))
                    with self.subTest(folder=folder, target=target,
                                      flags=flags):
                        self.assertEqual(
                            self.run_logger(*flags, out_dir=out_dir), 2)
                        self.assertIn(f"{folder} is a link", self.err)
        self.urlopen.assert_not_called()
        self.assertEqual(os.listdir(inside) + os.listdir(elsewhere), [])

    def test_file_in_place_of_a_subfolder_refused(self):
        os.mkdir(self.out_dir)
        with open(os.path.join(self.out_dir, "runs"), "w"):
            pass
        for flags in ((), ("--live",)):
            self.assertEqual(self.run_logger(*flags), 2)
            self.assertIn("runs is not a folder", self.err)
        self.urlopen.assert_not_called()

    def test_folder_swapped_for_a_link_during_the_fetch_gets_nothing(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        os.mkdir(elsewhere)
        for folder in ("raw", "runs"):
            def swap(*args, **kwargs):
                os.rmdir(os.path.join(out_dir, folder))
                os.symlink(elsewhere, os.path.join(out_dir, folder))
                return self.respond(*args, **kwargs)

            out_dir = tempfile.mkdtemp(dir=self.root)
            self.urlopen.side_effect = swap
            with self.subTest(folder=folder):
                self.assertEqual(self.run_logger("--live", out_dir=out_dir), 1)
                self.assertIn(f"{folder} is a link", self.err)
                self.assertEqual(os.listdir(elsewhere), [])

    def test_any_git_checkout_refused(self):
        checkout = os.path.join(self.root, "another-copy")
        os.makedirs(os.path.join(checkout, ".git"))
        inner = os.path.join(self.root, "plain", "runs")
        os.makedirs(os.path.join(inner, ".git"))
        for out_dir in (checkout, os.path.join(checkout, "data", "new"),
                        os.path.dirname(inner)):
            with self.subTest(out_dir=out_dir):
                self.assertEqual(self.run_logger("--live", out_dir=out_dir), 2)
                self.assertIn("inside a git checkout", self.err)
        self.assert_nothing_happened()

    def test_this_repository_as_a_subfolder_refused(self):
        repo = os.path.join(self.root, "home", "raw")
        os.makedirs(repo)
        with mock.patch.object(lp, "REPO", repo):
            self.assertEqual(self.run_logger(
                "--live", out_dir=os.path.dirname(repo)), 2)
        self.assertIn("inside this public repository", self.err)
        self.assert_nothing_happened()

    def test_no_schedule_no_request(self):
        self.write_games(OTHER_WEEK)
        self.assertEqual(self.run_logger("--live"), 2)
        os.unlink(self.games)
        self.assertEqual(self.run_logger("--live"), 2)
        self.assert_nothing_happened()

    def test_unusable_storage_no_request(self):
        with mock.patch.object(snapshot_core.os, "link",
                               side_effect=PermissionError("no hard links")):
            self.assertEqual(self.run_logger("--live"), 2)
        self.assertIn("no hard links", self.err)
        self.urlopen.assert_not_called()

    # A complete week.

    def test_complete_capture(self):
        self.assertEqual(self.run_logger("--live"), 0)
        self.assertEqual(self.err, "")
        [(manifest, rows)] = self.runs()
        self.assertEqual(manifest["label"], "pre-kickoff")
        self.assertEqual(manifest["captured_start_at"], "2099-12-30T17:00:00Z")
        self.assertEqual(manifest["captured_end_at"], "2099-12-30T17:00:02Z")
        self.assertEqual(manifest["coverage"]["covered_team_positions"], 24)
        self.assertEqual(manifest["schedule"], {
            "2099_17_AAA_BBB": {"teams": ["AAA", "BBB"],
                                "kickoff_at": THURSDAY_KICKOFF},
            "2099_17_CCC_LA": {"teams": ["CCC", "LAR"],
                               "kickoff_at": SUNDAY_KICKOFF}})
        self.assertEqual(len(rows), 48)
        self.assertTrue(all(r["pre_kickoff_eligible"] for r in rows))
        content = manifest["details"]["content"]
        self.assertEqual(content["game_lines"]["games"][0]["game_id"],
                         "2099_17_CCC_LA")
        self.assertEqual(content["player_props"],
                         "unavailable: no free source")

    def test_raw_response_kept_byte_for_byte(self):
        self.body = b"  " + self.body + b"\n"
        self.run_logger("--live")
        raw = [n for n in self.names("raw") if not n.endswith("receipt.json")]
        with open(os.path.join(self.out_dir, "raw", raw[0]), "rb") as fh:
            self.assertEqual(fh.read(), self.body)
        [(manifest, _)] = self.runs()
        self.assertEqual(
            manifest["details"]["content"]["projections"]["raw"]["sha256"],
            hashlib.sha256(self.body).hexdigest())

    def test_later_capture_keeps_the_first(self):
        self.run_logger("--live")
        first = self.runs()[0]
        self.set_clock(FRIDAY)
        self.run_logger("--live")
        self.assertEqual(len(self.runs()), 2)
        self.assertEqual(self.runs()[0], first)
        self.assertEqual(len(self.names("raw")), 4)

    # Late data never counts as pregame.

    def test_sunday_capture_counts_only_games_still_to_come(self):
        self.set_clock(FRIDAY)
        self.assertEqual(self.run_logger("--live"), 0)
        [(manifest, rows)] = self.runs()
        self.assertEqual(manifest["label"], "not-pre-kickoff")
        self.assertEqual({r["game_id"] for r in rows
                          if r["pre_kickoff_eligible"]}, {"2099_17_CCC_LA"})

    def test_fetch_that_crosses_kickoff(self):
        self.set_clock(datetime(2100, 1, 1, 1, 14, tzinfo=timezone.utc))
        self.fetch_takes = timedelta(minutes=2)
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("2099_17_AAA_BBB: fetch_spanned_kickoff", self.err)
        [(_, rows)] = self.runs()
        self.assertEqual({r["game_id"] for r in rows
                          if r["pre_kickoff_eligible"]}, {"2099_17_CCC_LA"})

    def test_everything_already_started(self):
        self.set_clock(datetime(2100, 1, 4, tzinfo=timezone.utc))
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("no game was still to come", self.err)

    def test_game_without_a_time_is_never_pregame(self):
        self.write_games({**THURSDAY, "gametime": ""}, SUNDAY)
        self.set_clock(WEDNESDAY)
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("2099_17_AAA_BBB: unknown_schedule", self.err)

    def test_moved_game_is_never_pregame(self):
        entries = full_week()
        for entry in entries:
            if entry["team"] in ("AAA", "BBB"):
                entry["date"] = "2099-12-30"
        self.feed(entries)
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("unmatched:AAA:BBB:2099-12-30", self.err)
        [(_, rows)] = self.runs()
        self.assertEqual({r["game_id"] for r in rows
                          if r["pre_kickoff_eligible"]}, {"2099_17_CCC_LA"})

    def test_old_schedule_makes_nothing_pregame(self):
        self.set_clock(WEDNESDAY, schedule_age=timedelta(hours=49))
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("schedule is out of date", self.err)
        [(manifest, rows)] = self.runs()
        self.assertEqual(manifest["label"], "not-pre-kickoff")
        self.assertIn("schedule_out_of_date", manifest["label_withheld_for"])
        self.assertEqual(manifest["eligible_rows"], 0)
        self.assertEqual(manifest["schedule_as_of"], "2099-12-28T16:00:00Z")
        self.assertEqual(manifest["details"]["pre_kickoff_games"], [])
        self.assertEqual({r["eligibility_reason"] for r in rows},
                         {"schedule_out_of_date"})
        self.assertEqual(len(self.names("raw")), 2)

    def test_schedule_just_under_the_limit_is_trusted(self):
        self.set_clock(WEDNESDAY, schedule_age=timedelta(
            hours=48, seconds=-2))  # the fetch takes two seconds
        self.assertEqual(self.run_logger("--live"), 0)
        self.assertEqual(self.runs()[0][0]["label"], "pre-kickoff")

    def test_schedule_from_the_future_makes_nothing_pregame(self):
        self.set_clock(WEDNESDAY, schedule_age=timedelta(hours=-1))
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("modified time in the future", self.err)
        self.assertEqual(self.runs()[0][0]["eligible_rows"], 0)

    def test_schedule_replaced_while_it_is_read_is_refused(self):
        load, calls = lp.load_schedule, []

        def swap(*args):
            result = load(*args)
            calls.append(args)
            if len(calls) == 2:  # the capture's own read
                self.write_games(THURSDAY)
            return result

        with mock.patch.object(lp, "load_schedule", swap):
            self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("changed while it was read", self.err)
        self.urlopen.assert_not_called()

    def test_off_mode_reports_an_old_schedule(self):
        self.set_clock(WEDNESDAY, schedule_age=timedelta(hours=49))
        self.assertEqual(self.run_logger(), 2)
        self.assertIn("schedule is out of date", self.err)
        self.assert_nothing_happened()

    # Missing data is recorded, not hidden.

    def test_missing_position_is_named(self):
        self.feed([e for e in full_week() if e["player_id"] != "LAR-K"])
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("2099_17_CCC_LA: no projection for LAR K", self.err)

    def test_player_without_projection_is_unavailable_not_dropped(self):
        self.feed(full_week() + [
            player("AAA", "BBB", "2099-12-31", "QB", None, player_id="P9"),
            player("AAA", "BBB", "2099-12-31", "QB", 0, player_id="P0")])
        self.assertEqual(self.run_logger("--live"), 0)
        [(manifest, rows)] = self.runs()
        by_id = {r["player_id"]: r for r in rows if r["metric"] == "pts_ppr"}
        self.assertEqual((by_id["P9"]["value"], by_id["P9"]["status"]),
                         (None, "unavailable"))
        self.assertEqual((by_id["P0"]["value"], by_id["P0"]["status"]),
                         (0, "ok"))
        self.assertEqual(manifest["coverage"]["players_unavailable"], 1)

    def test_free_agents_are_counted(self):
        self.feed(full_week() + [
            player(None, None, None, "WR", None, player_id="FA"),
            player("BBB", None, None, "WR", None, player_id="CUT")])
        self.assertEqual(self.run_logger("--live"), 0)
        [(manifest, _)] = self.runs()
        self.assertEqual(manifest["details"]["content"]["projections"][
            "players_without_game"], 2)

    def test_missing_game_lines_do_not_cost_the_projections(self):
        self.lines.side_effect = [RuntimeError("odds feed unreachable")]
        self.assertEqual(self.run_logger("--live"), 0)
        [(manifest, _)] = self.runs()
        lines = manifest["details"]["content"]["game_lines"]
        self.assertEqual(lines["games"], [])
        self.assertIn("odds feed unreachable", lines["errors"][0])

    def test_unusable_game_lines_do_not_cost_the_projections(self):
        self.lines.side_effect = [([{"home": "LA", "line": float("nan")}], [])]
        self.assertEqual(self.run_logger("--live"), 0)
        self.assertEqual(len(self.runs()), 1)

    # Failures are loud and keep what arrived.

    def test_malformed_feed_keeps_the_raw_response_only(self):
        good = json.dumps(full_week())
        bodies = {
            "not json": b"<html>", "not a list": b'{"error": "x"}',
            "empty": b"[]", "bad entry": b"[7]",
            "nan": good.replace("9.5", "NaN", 1).encode(),
            "text": good.replace("9.5", '"9.5"', 1).encode(),
            "true": good.replace("9.5", "true", 1).encode(),
            "duplicate player": json.dumps(
                full_week() + full_week()[:1]).encode()}
        for name, self.body in bodies.items():
            self.now += timedelta(minutes=1)
            before = len(self.names("raw"))
            with self.subTest(feed=name):
                self.assertEqual(self.run_logger("--live"), 1)
                self.assertIn("FAIL: no snapshot", self.err)
                self.assertEqual(len(self.names("raw")), before + 2)
                self.assertEqual(self.runs(), [])

    def test_failed_request(self):
        self.urlopen.side_effect = urllib.error.URLError("unreachable")
        self.assertEqual(self.run_logger("--live"), 1)
        self.assertIn("unreachable", self.err)
        self.assertEqual(self.names("raw") + self.names("runs"), [])


if __name__ == "__main__":
    unittest.main()
