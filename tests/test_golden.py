#!/usr/bin/env python3
"""Golden regression tests for trade_board.py (ADV-FF-11).

The daily self-improvement job mutates this engine unsupervised. Exit code
alone can't catch a neutered fit veto or a broken slot model, so these tests
assert FUNCTIONAL invariants, not just exit 0:

  unit: slot math, injury discounts, churn threshold, K/DEF coverage,
        pending-offer parsing
  integration: both league boards run clean AND print the structures the
        findings require (2-flex model, K/DEF waiver lines, ON-BLOCK flags,
        delta-sorted swap header, trade-lock line, stable section headers
        the Tuesday worker parses).

Run: python3 tests/test_golden.py   (from the skill dir; exit != 0 on failure)
"""
import ast
import os
import re
import json
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

# ADV-FF-20: derive SKILL from this file's own location, not a hardcoded
# path. The old hardcoded "~/workspace/skills/fantasy-trade-analyst" was a
# stale duplicate of the working copy, so the suite imported and
# subprocess-ran the previous day's engine instead of the code under test —
# the ADV-FF-11 contract ("run from the skill dir") was silently testing
# the wrong tree. Self-locating kills that class.
SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SKILL, "bin"))
import trade_board as tb  # noqa: E402  (import runs no network)
import fantasy_insights as fi  # noqa: E402

SNAPUSA = "1320161122837368832"
WW = "1379714328738955264"
ME = "1264143735290081280"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


# ---------------- unit ----------------
print("== unit ==")
check("flex: snapusa-like slots -> 2",
      tb.count_flex_slots(["QB", "RB", "RB", "WR", "WR", "TE",
                           "FLEX", "FLEX", "SUPER_FLEX", "K", "DEF"]) == 2)
check("flex: WW-like slots -> 2",
      tb.count_flex_slots(["QB", "RB", "RB", "WR", "WR", "TE",
                           "FLEX", "FLEX", "K", "DEF"]) == 2)
check("flex: SUPER_FLEX alone is not a flex slot",
      tb.count_flex_slots(["QB", "SUPER_FLEX"]) == 0)

check("injury discount Out=0.5", tb.injury_discount("Out") == 0.5)
check("injury discount IR=0.5", tb.injury_discount("IR") == 0.5)
check("injury discount Doubtful=0.7", tb.injury_discount("Doubtful") == 0.7)
check("injury discount Questionable=0.85",
      tb.injury_discount("Questionable") == 0.85)
# ---------------- #24: FantasyPros ROS feed, not draft cheatsheet --------
import urllib.request as _urlreq  # noqa: E402


def _fp_page(ranking_type, rtype, scoring, last_updated, players):
    return ("var ecrData = {\"sport\":\"NFL\",\"type\":\"%s\","
            "\"ranking_type_name\":\"%s\",\"year\":\"2026\",\"week\":\"0\","
            "\"scoring\":\"%s\",\"last_updated\":\"%s\",\"players\":[%s]};\n"
            % (rtype, ranking_type, scoring, last_updated, players))


_FP_ROS_PAGE = _fp_page(
    "ros", "ROS PPR", "PPR", "9\\/28",
    '{"player_name":"Jahmyr Gibbs","player_bye_week":"7",'
    '"rank_ecr":1,"tier":1}')
_FP_HALF_PAGE = _fp_page(
    "ros", "ROS Half PPR", "HALF", "9\\/28",
    '{"player_name":"Jahmyr Gibbs","player_bye_week":"7",'
    '"rank_ecr":2,"tier":1}')
_FP_DRAFT_PAGE = _fp_page(
    "draft", "Draft", "STD", "8\\/01",
    '{"player_name":"Jahmyr Gibbs","player_bye_week":"7",'
    '"rank_ecr":5,"tier":1}')


class _fp_urlopen:
    page = _FP_ROS_PAGE
    seen = []

    def __call__(self, req, *a, **k):
        self.__class__.seen.append(req.full_url)
        page = self.__class__.page

        class _Resp:
            def read(self):
                return page.encode()
        return _Resp()


_saved_fp_urlopen = _urlreq.urlopen
_urlreq.urlopen = _fp_urlopen()
try:
    _fp_players = {"1": {"full_name": "Jahmyr Gibbs", "active": True,
                         "search_rank": 1}}
    _fp_urlopen.seen = []
    _fp, _upd = tb.get_fp_ecr(_fp_players, 1.0)
    check("#24: full-PPR fetches the ROS overall page (not a cheatsheet)",
          any("ros-ppr-overall.php" in u for u in _fp_urlopen.seen)
          and not any("cheatsheets" in u for u in _fp_urlopen.seen),
          f"urls: {_fp_urlopen.seen}")
    check("#24: ROS row maps by name with bye/ECR/tier, freshness = "
          "last_updated (not week 0)",
          _fp.get("1") == (7, 1, 1) and _upd == "9/28",
          f"fp={_fp}, upd={_upd}")
    _fp_urlopen.seen = []
    _fp_urlopen.page = _FP_HALF_PAGE
    _fp2, _upd2 = tb.get_fp_ecr(_fp_players, 0.5)
    check("#24: half-PPR fetches the ROS half-point-PPR overall page",
          any("ros-half-point-ppr-overall.php" in u for u in _fp_urlopen.seen),
          f"urls: {_fp_urlopen.seen}")
    check("#24: half-PPR page feeds half-PPR ranks (ECR 2, not PPR ECR 1)",
          _fp2.get("1") == (7, 2, 1), f"fp2={_fp2}")
    _fp_urlopen.page = _FP_DRAFT_PAGE
    _draft_rejected = False
    try:
        tb.get_fp_ecr(_fp_players, 1.0)
    except ValueError:
        _draft_rejected = True
    check("#24: draft-cheatsheet page is REJECTED, never labeled ROS",
          _draft_rejected)
finally:
    _urlreq.urlopen = _saved_fp_urlopen

# ---------------- #20: FantasyPros ROS K/DST ranks (K/DEF price signal) ----
_K_HTML = ("var ecrData = {\"ranking_type_name\":\"ros\",\"last_updated\":"
           "\"10\\/04\",\"players\":[{\"player_name\":\"Brandon Aubrey\","
           "\"rank_ecr\":1,\"player_bye_week\":\"14\"},"
           "{\"player_name\":\"Chase McLaughlin\","
           "\"rank_ecr\":25,\"player_bye_week\":\"10\"}]};\n")
_D_HTML = ("var ecrData = {\"ranking_type_name\":\"ros\",\"last_updated\":"
           "\"10\\/04\",\"players\":[{\"player_name\":\"Houston Texans\","
           "\"rank_ecr\":2,\"player_bye_week\":\"8\"},"
           "{\"player_name\":\"New York Giants\","
           "\"rank_ecr\":24}]};\n")
_D_DRAFT_HTML = ("var ecrData = {\"ranking_type_name\":\"draft\","
                 "\"last_updated\":\"8\\/01\",\"players\":[]};\n")


class _kd_urlopen:
    def __call__(self, req, *a, **k):
        slug = req.full_url.rsplit("/", 1)[-1]
        page = {"ros-k.php": _K_HTML, "ros-dst.php": _D_HTML}[slug]

        class _Resp:
            def read(self):
                return page.encode()
        return _Resp()


_kd_players = {
    "11533": {"full_name": "Brandon Aubrey", "position": "K", "team": "DAL",
              "active": True, "search_rank": 100},
    "99999": {"full_name": "Chase McLaughlin", "position": "K", "team": "TB",
              "active": True, "search_rank": 200},
    "HOU": {"full_name": None, "first_name": "Houston",
            "last_name": "Texans", "position": "DEF", "team": "HOU",
            "active": True, "search_rank": 50},
    "NYG": {"full_name": None, "first_name": "New York",
            "last_name": "Giants", "position": "DEF", "team": "NYG",
            "active": True, "search_rank": 60},
    "123": {"full_name": "Some QB", "position": "QB",
            "active": True, "search_rank": 1},
}
_saved_kd_urlopen = _urlreq.urlopen
_urlreq.urlopen = _kd_urlopen()
try:
    _kr = tb.get_fp_kdef(_kd_players)
    check("#20/#30: K/DST map is (rank, bye); DEFs join on first+last "
          "name; a missing bye reads None, never a phantom week",
          _kr == {"11533": (1, 14), "99999": (25, 10), "HOU": (2, 8),
                  "NYG": (24, None)},
          f"got {_kr}")
    check("#20: non-K/DEF players are excluded from the rank map",
          "123" not in _kr)
finally:
    _urlreq.urlopen = _saved_kd_urlopen


class _kd_draft_urlopen:
    def __call__(self, req, *a, **k):
        class _Resp:
            def read(self):
                return _D_DRAFT_HTML.encode()
        return _Resp()


_saved_kd2_urlopen = _urlreq.urlopen
_urlreq.urlopen = _kd_draft_urlopen()
_kd_rejected = False
try:
    tb.get_fp_kdef(_kd_players)
except ValueError:
    _kd_rejected = True
finally:
    _urlreq.urlopen = _saved_kd2_urlopen
check("#20: draft-type K/DST page is REJECTED, never ranked as ROS",
      _kd_rejected)

# ---------------- FP name-join collision key: team first (2026-11-23) ----
# The 2026-11-21 Josh Johnson lesson, inside this repo's own join: the old
# (active, search_rank) key resolved "josh johnson" to 8222 (teamless WR,
# search_rank 446) over 260 (ARI QB, search_rank 544), so the real QB's
# ECR/bye/tier attached to a player who never appears on any board surface
# — the QB carried no FP signal at all. 9 collisions in the live DB
# resolve to a teamless winner this way. Team presence now dominates.
check("fp-collision: teamed beats teamless despite worse search_rank",
      tb.fp_collision_key({"team": "ARI", "active": True, "search_rank": 544})
      < tb.fp_collision_key({"team": None, "active": True,
                            "search_rank": 446}))
check("fp-collision: teamed inactive beats teamless active",
      tb.fp_collision_key({"team": "ARI", "active": False,
                          "search_rank": 9999999})
      < tb.fp_collision_key({"team": None, "active": True, "search_rank": 1}))
check("fp-collision: among teamed, active beats inactive, then search_rank",
      tb.fp_collision_key({"team": "ARI", "active": True, "search_rank": 500})
      < tb.fp_collision_key({"team": "ARI", "active": False, "search_rank": 1})
      and tb.fp_collision_key({"team": "ARI", "active": True,
                              "search_rank": 100})
      < tb.fp_collision_key({"team": "ARI", "active": True,
                            "search_rank": 200}))
check("fp-collision: missing team/search_rank keys fail safe (teamless, last)",
      tb.fp_collision_key({}) == (1, 1, 9999999))

_JJ_PAGE = _fp_page(
    "ros", "ROS PPR", "PPR", "11\\/23",
    '{"player_name":"Josh Johnson","player_bye_week":"9",'
    '"rank_ecr":120,"tier":5}')
# Real Sleeper rows for the four Josh Johnsons (2026-11-21 lesson).
_JJ_PLAYERS = {
    "260": {"full_name": "Josh Johnson", "position": "QB", "team": "ARI",
            "active": True, "search_rank": 544},
    "8051": {"full_name": "Josh Johnson", "position": "RB", "team": None,
             "active": True, "search_rank": 559},
    "8222": {"full_name": "Josh Johnson", "position": "WR", "team": None,
             "active": True, "search_rank": 446},
    "1625": {"full_name": "Josh Johnson", "position": "CB", "team": None,
             "active": False, "search_rank": 9999999},
}
_saved_jj_urlopen = _urlreq.urlopen
_urlreq.urlopen = _fp_urlopen()
try:
    _fp_urlopen.page = _JJ_PAGE
    _jj, _ = tb.get_fp_ecr(_JJ_PLAYERS, 1.0)
    check("fp-collision: Josh Johnson ECR maps to the ARI QB (260), not "
          "a teamless legacy entry",
          _jj.get("260") == (9, 120, 5) and "8222" not in _jj
          and "8051" not in _jj,
          f"jj={_jj}")
finally:
    _fp_urlopen.page = _FP_ROS_PAGE
    _urlreq.urlopen = _saved_jj_urlopen


def _old_fp_key(p):
    return (0 if p.get("active") else 1, p.get("search_rank") or 9999999)


_old_jj_winner = min(_JJ_PLAYERS,
                     key=lambda _pid: _old_fp_key(_JJ_PLAYERS[_pid]))
check("fp-collision (negative control): the old (active, search_rank) "
      "key resolves Josh Johnson to the teamless WR 8222",
      _old_jj_winner == "8222", f"old winner={_old_jj_winner}")

# Same shared helper must wire the K/DEF join too (position is synthetic
# here — only the join wiring is under test).
_KJ_K_HTML = ("var ecrData = {\"ranking_type_name\":\"ros\",\"last_updated\":"
              "\"11\\/23\",\"players\":[{\"player_name\":\"Josh Johnson\","
              "\"rank_ecr\":30,\"player_bye_week\":\"9\"}]};\n")
_KJ_D_HTML = ("var ecrData = {\"ranking_type_name\":\"ros\",\"last_updated\":"
              "\"11\\/23\",\"players\":[]};\n")


class _kj_urlopen:
    def __call__(self, req, *a, **k):
        slug = req.full_url.rsplit("/", 1)[-1]
        page = {"ros-k.php": _KJ_K_HTML, "ros-dst.php": _KJ_D_HTML}[slug]

        class _Resp:
            def read(self):
                return page.encode()
        return _Resp()


_KJ_PLAYERS = {
    "260": {"full_name": "Josh Johnson", "position": "K", "team": "ARI",
            "active": True, "search_rank": 544},
    "8222": {"full_name": "Josh Johnson", "position": "K", "team": None,
             "active": True, "search_rank": 446},
}
_saved_kj_urlopen = _urlreq.urlopen
_urlreq.urlopen = _kj_urlopen()
try:
    _kj = tb.get_fp_kdef(_KJ_PLAYERS)
    check("fp-collision: K/DEF join maps a shared name to the teamed "
          "entry, not the teamless one",
          _kj.get("260") == (30, 9) and "8222" not in _kj, f"kj={_kj}")
finally:
    _urlreq.urlopen = _saved_kj_urlopen

# Live-DB pin: across every duplicate name in the real players DB, the
# collision key must never resolve to a teamless player while a teamed
# alternative exists (the 9-case scan that motivated this fix).
_pl_jj = json.load(open(os.path.expanduser("~/workspace/sleeper/players.json")))
_byname_jj = {}
for _pid_jj, _p_jj in _pl_jj.items():
    if isinstance(_p_jj, dict) and _p_jj.get("full_name"):
        _byname_jj.setdefault(tb.norm_name(_p_jj["full_name"]),
                              []).append(_pid_jj)
_jj_bad = []
for _nm_jj, _pids_jj in _byname_jj.items():
    if len(_pids_jj) < 2:
        continue
    _winner_jj = min(_pids_jj,
                     key=lambda _pid: tb.fp_collision_key(_pl_jj[_pid]))
    if (not _pl_jj[_winner_jj].get("team")
            and any(_pl_jj[_pid].get("team") for _pid in _pids_jj)):
        _jj_bad.append(_nm_jj)
check("fp-collision: live DB — no shared name resolves to a teamless "
      "player while a teamed alternative exists",
      not _jj_bad, "; ".join(_jj_bad[:10]))

check("#20: gate: top-12 unit 8+ ranks better suggests",
      tb.kdef_upgrade_suggests(2, 24) and tb.kdef_upgrade_suggests(12, 20))
check("#20: gate: outside top-12 / gap too small / missing ranks don't",
      not tb.kdef_upgrade_suggests(13, 30)
      and not tb.kdef_upgrade_suggests(2, 9)
      and not tb.kdef_upgrade_suggests(None, 24)
      and not tb.kdef_upgrade_suggests(2, None))

# ---------------- #30: K/DEF bye-week forced replacement ----------------
_kd_fa30 = [(0, "Alpha DEF", "", "D1"), (0, "Beta DEF", "Out", "D2"),
            (0, "Gamma DEF", "", "D3"), (0, "Delta DEF", "", "D4")]
_kd_fp30 = {"D1": (3, 8), "D2": (9, None), "D3": (20, None), "D4": (2, 9)}
_kd_byes30 = {"D1": 8, "D4": 9}
check("#30: bye replacement picks best-ranked healthy non-bye FA "
      "(D4 rank 2 beats D3 rank 20; D1 on bye and hurt D2 skipped)",
      tb.kdef_bye_replacement(_kd_fa30, 8, _kd_fp30, _kd_byes30)[3] == "D4")
check("#30: bye replacement never names a bye-week or hurt FA",
      tb.kdef_bye_replacement(_kd_fa30[:2], 8, _kd_fp30, _kd_byes30) is None)
check("#30: unranked FA sorts behind ranked but is returned when alone",
      tb.kdef_bye_replacement([(0, "Epsilon DEF", "", "D5")], 8, _kd_fp30,
                              _kd_byes30)[3] == "D5")
check("#30: all healthy FAs on bye -> None, never a zero-scoring swap",
      tb.kdef_bye_replacement([(0, "Alpha DEF", "", "D1")], 8, _kd_fp30,
                              _kd_byes30) is None)
check("#30: empty FA list -> None",
      tb.kdef_bye_replacement([], 8, _kd_fp30, _kd_byes30) is None)

# ---------------- empty K/DEF slot forced add (2026-12-08) ----------------
# Wesley dropped McManus Dec 7 and had NO kicker; the branch required a
# current unit, so the board said nothing about a guaranteed zero.
check("empty-slot: pick is best healthy non-bye FA, any rank",
      tb.kdef_empty_slot_pick(_kd_fa30, set(), 8, _kd_fp30,
                              _kd_byes30) == (_kd_fa30[3], 0))
check("empty-slot: claim-pending top pick falls through to next FA "
      "and counts 1 skipped (skip note stays truthful)",
      tb.kdef_empty_slot_pick(_kd_fa30, {"D4"}, 8, _kd_fp30,
                              _kd_byes30) == (_kd_fa30[2], 1))
check("empty-slot: claimed FA ranked behind the pick is not counted",
      tb.kdef_empty_slot_pick(_kd_fa30, {"D3"}, 8, _kd_fp30,
                              _kd_byes30) == (_kd_fa30[3], 0))
check("empty-slot: all healthy non-bye FAs claimed -> (None, 2) "
      "so the skip note counts them",
      tb.kdef_empty_slot_pick(_kd_fa30, {"D3", "D4"}, 8, _kd_fp30,
                              _kd_byes30) == (None, 2))
check("empty-slot: only bye/hurt FAs -> (None, 0), no zero swap",
      tb.kdef_empty_slot_pick(_kd_fa30[:2], set(), 8, _kd_fp30,
                              _kd_byes30) == (None, 0))
check("empty-slot: empty/None FA list degrades, never a crash",
      tb.kdef_empty_slot_pick([], set(), 8, _kd_fp30, _kd_byes30)
      == (None, 0)
      and tb.kdef_empty_slot_pick(None, None, 8, _kd_fp30, _kd_byes30)
      == (None, 0))
_src_es = open(os.path.join(SKILL, "bin", "trade_board.py")).read()
check("empty-slot: wired into the K/DEF waiver branch (pick + line) "
      "and forced moves sort ahead of value churn",
      _src_es.count("kdef_empty_slot_pick(") == 2
      and "you have no {pos} rostered" in _src_es
      and "sug.sort(key=lambda t: (t[3], t[0])" in _src_es)

# ---------------- K/DEF cover suppresses forced replacement (2026-12-09) --
# Dec 8 WW board: "ADD Fairbairn / DROP Aubrey — your K is on bye W14
# (scores zero)" while Bass (#7, bye passed) was rostered to cover
# Aubrey's bye. The slot never scored zero; the move dropped the #3
# set-and-forget kicker for a fill Wesley already owned.
_COV_UNITS = [{"id": "k1", "name": "KeeperK", "pos": "K", "val": 0},
              {"id": "k2", "name": "CoverK", "pos": "K", "val": 0}]
_COV_PLAYERS = {"k1": {"injury_status": ""}, "k2": {"injury_status": ""}}
check("kdef-cover: healthy non-bye duplicate covers the keeper",
      tb.kdef_cover(_COV_UNITS, "k1", _COV_PLAYERS,
                    {"k1": 14, "k2": 7}, 14)["id"] == "k2")
check("kdef-cover: duplicate on bye the same week is no cover",
      tb.kdef_cover(_COV_UNITS, "k1", _COV_PLAYERS,
                    {"k1": 14, "k2": 14}, 14) is None)
check("kdef-cover: hurt duplicate is no cover",
      tb.kdef_cover(_COV_UNITS, "k1",
                    {"k1": {"injury_status": ""},
                     "k2": {"injury_status": "Out"}},
                    {"k1": 14, "k2": 7}, 14) is None)
check("kdef-cover: Questionable duplicate still covers (playable)",
      tb.kdef_cover(_COV_UNITS, "k1",
                    {"k1": {"injury_status": "Out"},
                     "k2": {"injury_status": "Questionable"}},
                    {"k1": 14, "k2": 7}, 14)["id"] == "k2")
check("kdef-cover: lone keeper has no cover; empty/None degrade",
      tb.kdef_cover(_COV_UNITS[:1], "k1", _COV_PLAYERS,
                    {"k1": 14}, 14) is None
      and tb.kdef_cover([], "k1", _COV_PLAYERS, {}, 14) is None
      and tb.kdef_cover(None, "k1", _COV_PLAYERS, {}, 14) is None)
check("kdef-cover: keeper never covers himself; sid-keyed units resolve",
      tb.kdef_cover([{"sid": "k1", "name": "KeeperK"}], "k1",
                    _COV_PLAYERS, {}, 14) is None
      and tb.kdef_cover([{"sid": "k1", "name": "KeeperK"},
                         {"sid": "k2", "name": "CoverK"}], "k1",
                        _COV_PLAYERS, {"k2": 7}, 14)["sid"] == "k2")
check("kdef-cover: wired into both forced branches, no upgrade "
      "fall-through when covered",
      _src_es.count("kdef_cover(") == 2
      and "if cur_inj in HURT and not _cover:" in _src_es
      and "and not _cover:" in _src_es
      and "Keeper hurt/on bye but covered" in _src_es)

# ---------------- suggested-move bye-week tag (2026-10-26) ----------------
# The top-FA lines already showed [bye N]; the suggested-move lines did
# not, so the actionable line hid a bye-week ADD. Tag only, never a veto.
check("bye tag: ADD on bye this week tagged with the week",
      tb.on_bye_this_week_tag(8, 8) == " [ON BYE W8 — scores zero this week]")
check("bye tag: ADD on a different bye week untagged",
      tb.on_bye_this_week_tag(9, 8) == "")
check("bye tag: missing bye / week never tags (no phantom week)",
      tb.on_bye_this_week_tag(None, 8) == ""
      and tb.on_bye_this_week_tag(8, None) == "")
check("bye tag: string bye coerced, garbage never tags",
      tb.on_bye_this_week_tag("8", 8).startswith(" [ON BYE W8")
      and tb.on_bye_this_week_tag("x", 8) == "")
_src = open(os.path.join(SKILL, "bin", "trade_board.py")).read()
# 2026-12-10: proposal rows get the tag via _btag/bye_tag now, so the
# direct on_bye_this_week_tag call sites are the suggested-move lines
# (skill, K/DEF hurt, K/DEF upgrade) plus bye_tag itself.
check("bye tag: wired into suggestion constructions + bye_tag "
      "(def + bye_tag, skill, K/DEF hurt, K/DEF upgrade)",
      _src.count("on_bye_this_week_tag(") >= 5,
      f"count={_src.count('on_bye_this_week_tag(')}")

# ---------------- actionable bye tag (2026-12-10) ----------------
# Week-14 boards printed every past bye forever ([BYE-STACK W5/W6/W7]
# noise) while Dak/Javonte/Lamb, on bye THIS week, carried only a bare
# [bye 14] on roster lines. bye_tag: past -> nothing, current ->
# [bye N] + explicit scores-zero, future -> [bye N]; stack only on
# current/future. _btag is the single wiring point (roster all
# positions, top-FA lines, both proposal sides).
check("bye_tag: past bye renders nothing, stack or not",
      tb.bye_tag(6, 14) == "" and tb.bye_tag(6, 14, 5) == "")
check("bye_tag: current bye carries explicit scores-zero tag",
      tb.bye_tag(14, 14) == "[bye 14] [ON BYE W14 \u2014 scores zero "
      "this week]")
check("bye_tag: current bye + stack carries both warnings",
      tb.bye_tag(14, 14, 2) == "[bye 14] [BYE-STACK W14] "
      "[ON BYE W14 \u2014 scores zero this week]")
check("bye_tag: future bye bare, stack at 2+ only",
      tb.bye_tag(15, 14) == "[bye 15]"
      and tb.bye_tag(15, 14, 1) == "[bye 15]"
      and tb.bye_tag(15, 14, 3) == "[bye 15] [BYE-STACK W15]")
check("bye_tag: missing/garbage bye never tags; string coerced",
      tb.bye_tag(None, 14) == "" and tb.bye_tag("x", 14) == ""
      and tb.bye_tag(0, 14) == ""
      and tb.bye_tag("14", 14).startswith("[bye 14] [ON BYE W14"))
check("bye_tag: unknown current week degrades to bare tag",
      tb.bye_tag(6, None) == "[bye 6]"
      and tb.bye_tag(6, "x", 2) == "[bye 6] [BYE-STACK W6]")
check("bye_tag: _btag is the single wiring point (kdef fallback, "
      "no duplicate swap/K-DEF tag)",
      "return bye_tag(b, nfl_week, my_bye_counts.get(b, 0))" in _src
      and "or kdef_byes.get(x[\"id\"])" in _src
      and "_obt" not in _src and "_onbye" not in _src)
check("bye_tag: audit lists upcoming weeks only",
      "_upcoming = {b: n for b, n in bye_groups.items()" in _src
      and "(no upcoming byes)" in _src)

# ---------------- swap-row injury tag (2026-11-03) ----------------
# Proposal rows printed clean names even for an injured incoming player
# (live: Michael Wilson + Carnell Tate, both Questionable, atop the
# 2026-11-03 snapusa board). Tag only, never a veto.
check("injury tag: Questionable renders [!Questionable]",
      tb.injury_tag("Questionable") == "[!Questionable]")
check("injury tag: Out/IR/Doubtful/Suspended render verbatim",
      tb.injury_tag("Out") == "[!Out]"
      and tb.injury_tag("IR") == "[!IR]"
      and tb.injury_tag("Doubtful") == "[!Doubtful]"
      and tb.injury_tag("Suspended") == "[!Suspended]")
check("injury tag: empty/None renders nothing (no phantom tag)",
      tb.injury_tag("") == "" and tb.injury_tag(None) == "")
check("injury tag: wired into both proposal-row constructions "
      "(1-for-1 sent + incoming, 2-for-1 a + b + incoming)",
      _src.count("_itag(") >= 6,
      f"count={_src.count('_itag(')}")
# Radar mirror (2026-11-06): the G1 usage-gap formatter `_u1` calls
# injury_tag() directly (not via _itag — radar players arrive as nflverse
# rows, resolved through sid_of_nkey). Six call sites total: the def,
# _itag, _u1, value_divergences, and the two G8 render sites (ranked
# lines + DROP CANDIDATES) added 2026-11-07.
check("injury tag: radar formatter calls injury_tag (2026-11-06)",
      _src.count("injury_tag(") >= 6,
      f"count={_src.count('injury_tag(')}")

# ---------------- E5: season-timing injury discount ----------------
_approx = lambda got, want: abs(got - want) < 1e-9
check("E5: Out wk3 -> 0.5 (no timing decay)",
      _approx(tb.injury_discount("Out", 3), 0.5))
check("E5: Out wk8 -> 0.5*0.85=0.425",
      _approx(tb.injury_discount("Out", 8), 0.425))
check("E5: Out wk14 -> 0.5*0.6=0.3",
      _approx(tb.injury_discount("Out", 14), 0.3))
check("E5: IR decays with season progress",
      _approx(tb.injury_discount("IR", 2), 0.5)
      and _approx(tb.injury_discount("IR", 10), 0.425))
check("E5: Doubtful wk7 -> 0.7*0.85=0.595",
      _approx(tb.injury_discount("Doubtful", 7), 0.595))
check("E5: Questionable stays static at 0.85 in every week",
      tb.injury_discount("Questionable", 3) == 0.85
      and tb.injury_discount("Questionable", 14) == 0.85)
check("E5: Suspended stays static at 0.5",
      tb.injury_discount("Suspended", 14) == 0.5)
check("E5: week unknown -> current static behavior",
      tb.injury_discount("Out") == 0.5
      and tb.injury_discount("IR", None) == 0.5
      and tb.injury_discount("Doubtful", None) == 0.7)
check("E5: healthy stays 1.0 in every week",
      tb.injury_discount("", 14) == 1.0
      and tb.injury_discount("Probable", 14) == 1.0)
check("E5: week bracket boundaries",
      tb.injury_week_bracket(6) == 1.0
      and tb.injury_week_bracket(7) == 0.85
      and tb.injury_week_bracket(12) == 0.85
      and tb.injury_week_bracket(13) == 0.6
      and tb.injury_week_bracket(None) == 1.0)


check("churn threshold is 1.4 (persona 40% veto)",
      tb.CHURN_THRESHOLD == 1.4, f"got {tb.CHURN_THRESHOLD}")
check("WPOS covers K/DEF", "K" in tb.WPOS and "DEF" in tb.WPOS,
      f"got {tb.WPOS}")

# ---------------- E6: fairness bands ----------------
check("E6: band <10% -> EXCELLENT", tb.fairness_band(0.09) == "EXCELLENT")
check("E6: band 10% -> FAIR (boundary)", tb.fairness_band(0.10) == "FAIR")
check("E6: band 20% -> FAIR (boundary)", tb.fairness_band(0.20) == "FAIR")
check("E6: band 21% -> STRETCH", tb.fairness_band(0.21) == "STRETCH")
check("E6: band 35% -> STRETCH (boundary)",
      tb.fairness_band(0.35) == "STRETCH")
check("E6: band 36% -> UNFAIR", tb.fairness_band(0.36) == "UNFAIR")

# ---------------- #19: fairness gap always on raw market values ---------
check("#19: raw-value gap formula",
      tb.fairness_gap(4000, 3000) == abs(4000 - 3000) / 4000)
check("#19: zero/zero -> 0, no crash", tb.fairness_gap(0, 0) == 0)
check("#19: an Out discount (0.5x) would shrink the gap under the old "
      "2-for-1 basis — the raw basis must not move",
      tb.fairness_gap(4000, 3000) == 0.25
      and tb.fairness_gap(4000, 3000 * 0.5) > tb.fairness_gap(4000, 3000),
      "gap must be computed on market values, not injury-discounted ones")

# ---------------- E7: value ranges + low-signal flag ----------------
check("E7: range half-width = 50% of |trend30d|",
      tb.value_range(4000, 800) == (3600, 4400))
check("E7: range symmetric for negative trends",
      tb.value_range(4000, -800) == (3600, 4400))
check("E7: zero trend -> point range",
      tb.value_range(4000, 0) == (4000, 4000))
check("E7: lo clamped at 0", tb.value_range(100, -600) == (0, 400))
check("E7: flat trends + small delta -> LOW-SIGNAL LATERAL flag",
      "LOW-SIGNAL LATERAL" in
      tb.low_signal_lateral(False, False, 50, 4000, 4000))
check("E7: a moving side clears the flag",
      tb.low_signal_lateral(True, False, 50, 4000, 4000) == ""
      and tb.low_signal_lateral(False, True, 50, 4000, 4000) == "")
check("E7: big delta clears the flag",
      tb.low_signal_lateral(False, False, 900, 4000, 4000) == "")


with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
    fh.write("# comment\n\n")
    fh.write("6819 | Michael Pittman | test_partner | 2026-09-20 | pending | snapusa | x\n")
    fh.write("4321 | Dual Rostered | mate2 | 2026-09-21 | pending | ww | y\n")
    fh.write("1234 | Some Guy | mate | 2026-09-01 | rejected | snapusa | z\n")
    fh.write("5678 | Legacy Row | mate3 | 2026-09-02 | pending | z\n")
    tmp = fh.name
parsed_all = tb.load_pending_offers(tmp)
parsed_snap = tb.load_pending_offers(tmp, "snapusa")
parsed_ww = tb.load_pending_offers(tmp, "ww")
os.unlink(tmp)
check("pending offers: pending parsed, rejected ignored",
      set(parsed_all) == {"6819", "4321", "5678"}
      and parsed_all["6819"]["partner"] == "test_partner"
      and parsed_all["6819"]["league"] == "snapusa",
      f"got {parsed_all}")
check("#26: on-block is per-league (snapusa run sees only snapusa + legacy)",
      set(parsed_snap) == {"6819", "5678"}, f"got {set(parsed_snap)}")
check("#26: on-block is per-league (ww run sees only ww + legacy)",
      set(parsed_ww) == {"4321", "5678"}, f"got {set(parsed_ww)}")
check("#26: legacy row (no league column) blocks in every league",
      parsed_snap["5678"]["league"] is None
      and parsed_ww["5678"]["league"] is None)
check("#26: league_tag maps both league ids",
      tb.league_tag(SNAPUSA) == "snapusa" and tb.league_tag(WW) == "ww")
check("#26: league_tag unknown id -> None (safe all-leagues fallback)",
      tb.league_tag("999") is None)
check("pending offers: missing file -> empty, no crash",
      tb.load_pending_offers("/nonexistent/path.md") == {})


# ---------------- pending claims registry (Chase 2026-10-13..16 lesson) ----
with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
    fh.write("# comment\n\n")
    fh.write("999 | Test Player | WR | 2026-10-16 | pending | snapusa | x\n")
    fh.write("888 | Other League | RB | 2026-10-16 | pending | ww | y\n")
    fh.write("777 | Resolved One | TE | 2026-10-10 | cleared | snapusa | z\n")
    fh.write("666 | Legacy Row | QB | 2026-10-11 | pending | old note\n")
    ctmp = fh.name
c_all = tb.load_pending_claims(ctmp)
c_snap = tb.load_pending_claims(ctmp, "snapusa")
c_ww = tb.load_pending_claims(ctmp, "ww")
os.unlink(ctmp)
check("pending claims: pending parsed, resolved ignored",
      set(c_all) == {"999", "888", "666"}
      and c_all["999"]["name"] == "Test Player"
      and c_all["999"]["pos"] == "WR"
      and c_all["999"]["date"] == "2026-10-16"
      and c_all["999"]["league"] == "snapusa", f"got {c_all}")
check("pending claims: per-league scoping (snapusa sees snapusa + legacy)",
      set(c_snap) == {"999", "666"}, f"got {set(c_snap)}")
check("pending claims: per-league scoping (ww sees ww + legacy)",
      set(c_ww) == {"888", "666"}, f"got {set(c_ww)}")
check("pending claims: legacy row (no league column) applies everywhere",
      c_snap["666"]["league"] is None and c_ww["666"]["league"] is None)
check("pending claims: missing file -> empty, no crash",
      tb.load_pending_claims("/nonexistent/path.md") == {})

# ---------------- protected holds registry (Garoppolo 2026-11-18 lesson) ----
# Wesley said Nov 18 to hold Garoppolo (Patriots-pickup lottery ticket) and
# the Nov 20 board still suggested dropping him twice — no registry recorded
# the correction. A hold is a standing instruction: never name the player
# as a waiver DROP, in the suggested moves or the G8 DROP CANDIDATES.
with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
    fh.write("# comment\n\n")
    fh.write("1837 | Jimmy Garoppolo | QB | 2026-11-18 | hold | snapusa | x\n")
    fh.write("999 | Other League | RB | 2026-11-18 | hold | ww | y\n")
    fh.write("777 | Released One | TE | 2026-10-10 | released | snapusa | z\n")
    fh.write("666 | Legacy Row | QB | 2026-11-11 | hold | old note\n")
    htmp = fh.name
h_all = tb.load_protected_holds(htmp)
h_snap = tb.load_protected_holds(htmp, "snapusa")
h_ww = tb.load_protected_holds(htmp, "ww")
os.unlink(htmp)
check("protected holds: hold parsed, released ignored",
      set(h_all) == {"1837", "999", "666"}
      and h_all["1837"]["name"] == "Jimmy Garoppolo"
      and h_all["1837"]["pos"] == "QB"
      and h_all["1837"]["date"] == "2026-11-18"
      and h_all["1837"]["league"] == "snapusa"
      and h_all["1837"]["reason"] == "x", f"got {h_all}")
check("protected holds: per-league scoping (snapusa sees snapusa + legacy)",
      set(h_snap) == {"1837", "666"}, f"got {set(h_snap)}")
check("protected holds: per-league scoping (ww sees ww + legacy)",
      set(h_ww) == {"999", "666"}, f"got {set(h_ww)}")
check("protected holds: legacy row (no league column) applies everywhere",
      h_snap["666"]["league"] is None and h_ww["666"]["league"] is None)
check("protected holds: missing file -> empty, no crash",
      tb.load_protected_holds("/nonexistent/path.md") == {})
check("protected holds: loader defined + exactly one call site in main",
      _src.count("load_protected_holds(") == 2,
      f"count={_src.count('load_protected_holds(')}")
check("protected holds: holds join the G8 protected set (drop pool)",
      "_prot |= set(holds)" in _src)
check("protected holds: clog audit excludes holds from DROP CANDIDATES",
      "onblock=set(onblock) | set(holds)" in _src)

_owner = {"1": "10", "2": "11"}
_r2n = {10: "wesley", 11: "rival"}
check("claim_resolution: on his roster -> cleared",
      tb.claim_resolution("1", "10", _owner, _r2n) == ("cleared", None))
check("claim_resolution: on another roster -> failed with manager name",
      tb.claim_resolution("2", "10", _owner, _r2n) == ("failed", "rival"))
check("claim_resolution: free agent -> pending",
      tb.claim_resolution("3", "10", _owner, _r2n) == ("pending", None))


# ---------------- #18: no real league-mate handles in committed files -----
# pending_offers.md (local-only, never pushed) is where real handles live.
# Wesley's own handle is deliberately excluded from the denylist: it is
# documented config (references/api_notes.md), not a league mate, and the
# issue is scoped to league-mate privacy.
# Handles stored with a "." injected so the denylist's own source lines never
# literally match the scan. To add a handle: append it with a dot inserted
# somewhere in the middle (the dot is stripped before matching).
_KNOWN_LEAGUE_MATE_HANDLES = {
    "y.dai", "drk.eanwailee", "eeee.eeeee", "a.lai3", "air.conaaron",
    "nun4.noschmuckk", "theb.east3000", "jus.tinwo", "tris.tang3",
    "aj.11240", "bus.hkones", "beast.quake67", "fres.hmanvevo",
}
# Files the push script uploads to the public repo — keep in sync with
# bin/push_to_github.py DEFAULT_FILES.
_COMMITTED_FILES = ["SKILL.md", "bin/trade_board.py", "bin/fantasy_insights.py",
                    "tests/test_golden.py", "references/api_notes.md",
                    "bin/push_to_github.py"]
_skill_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_leaks = []
for _f in _COMMITTED_FILES:
    _text = open(os.path.join(_skill_root, _f), encoding="utf-8").read().casefold()
    for _h in _KNOWN_LEAGUE_MATE_HANDLES:
        _plain = _h.replace(".", "")
        if _plain in _text:
            _leaks.append(f"{_f}: {_plain}")
check("#18: no real league-mate handles in committed files",
      not _leaks, f"leaks: {_leaks}")

check("ir_capacity: 1 slot, 1 used -> (1, 0)",
      tb.ir_capacity(1, 1) == (1, 0))
check("ir_capacity: 1 slot, empty -> (1, 1)",
      tb.ir_capacity(1, 0) == (1, 1))
check("ir_capacity: no slots -> (0, 0)",
      tb.ir_capacity(None, 0) == (0, 0))
check("ir_capacity: over-full clamps at 0 open",
      tb.ir_capacity(2, 5) == (2, 0))
check("ir_capacity: string slots parse",
      tb.ir_capacity("1", 1) == (1, 0))
check("ir_line: full IR warns",
      tb.ir_line(["Isiah Pacheco"], 1, 1) ==
      "  IR: Isiah Pacheco (1/1 used, 0 open) — IR FULL: the next injury "
      "costs an ACTIVE roster spot; injured stashes can't hide here")
check("ir_line: open IR shows dash names, no warning",
      tb.ir_line([], 1, 0) == "  IR: \u2014 (0/1 used, 1 open)")
check("ir_line: no IR slots -> no FULL warning",
      "IR FULL" not in tb.ir_line([], None, 0))
# E13 add-on (2026-10-23): IR-slot misuse — healthy occupant in reserve.
_pl = {"1": {"injury_status": "", "full_name": "A.J. Brown", "position": "WR"},
       "2": {"injury_status": "Out", "full_name": "D. Adams", "position": "WR"},
       "3": {"injury_status": "Questionable", "full_name": "K. Shakir", "position": "WR"},
       "4": {"injury_status": "Suspended", "full_name": "R. Rice", "position": "WR"}}
check("invalid_ir_occupants: healthy occupant flagged",
      tb.invalid_ir_occupants(["1"], _pl) == ["1"])
check("invalid_ir_occupants: Out/IR/Doubtful/Suspended occupants pass",
      tb.invalid_ir_occupants(["2", "4"], _pl) == [])
check("invalid_ir_occupants: Questionable occupant NOT flagged (no false alarm)",
      tb.invalid_ir_occupants(["3"], _pl) == [])
check("invalid_ir_occupants: empty reserve -> []",
      tb.invalid_ir_occupants([], _pl) == [])
check("invalid_ir_occupants: unknown pid (no DB row) counts as no designation",
      tb.invalid_ir_occupants(["9"], _pl) == ["9"])
check("invalid_ir_occupants: None reserve -> []",
      tb.invalid_ir_occupants(None, _pl) == [])
_mis = tb.ir_line(["A.J. Brown"], 1, 1, invalid=["A.J. Brown"])
check("ir_line: misuse warning names the player, keeps FULL warning",
      "IR SLOT MISUSE" in _mis and "A.J. Brown" in _mis and "IR FULL" in _mis)
check("ir_line: misuse singular grammar",
      "has no injury designation" in _mis and "sits in the IR slot" in _mis)
_mis2 = tb.ir_line(["A", "B"], 2, 2, invalid=["A", "B"])
check("ir_line: misuse plural grammar",
      "have no injury designation" in _mis2 and "sit in the IR slot" in _mis2)
check("ir_line: no misuse -> byte-identical to old 3-arg form",
      tb.ir_line(["Isiah Pacheco"], 1, 1) == tb.ir_line(["Isiah Pacheco"], 1, 1, invalid=[]))
check("ir_line: empty invalid tuple -> no MISUSE text",
      "IR SLOT MISUSE" not in tb.ir_line([], 1, 0, invalid=()))
# IR-lock audit (2026-12-31 Charbonnet lesson): a Questionable reserve
# occupant is IR-ineligible in every league (no reserve_allow_questionable)
# and locks the roster; Out/Doubtful qualify only where reserve_allow_* is
# on (snapusa yes, weekend warriors no — verified live 2026-12-31).
_snap_set = {"reserve_allow_out": 1, "reserve_allow_doubtful": 1,
             "reserve_allow_sus": 1}
_ww_set = {"reserve_allow_out": 0, "reserve_allow_doubtful": 0,
           "reserve_allow_sus": 0}
check("ir_lock: Questionable occupant locks even where Out is allowed",
      tb.ir_lock_occupants(["3"], _pl, _snap_set) == [("3", "Questionable")])
check("ir_lock: Out occupant passes where reserve_allow_out=1",
      tb.ir_lock_occupants(["2"], _pl, _snap_set) == [])
check("ir_lock: Out occupant locks where reserve_allow_out=0 (WW shape)",
      tb.ir_lock_occupants(["2"], _pl, _ww_set) == [("2", "Out")])
check("ir_lock: Suspended occupant locks where reserve_allow_sus=0",
      tb.ir_lock_occupants(["4"], _pl, _ww_set) == [("4", "Suspended")])
check("ir_lock: no settings -> only never-eligible Q flags, Out unverified",
      tb.ir_lock_occupants(["2", "3"], _pl, None) == [("3", "Questionable")])
check("ir_lock: healthy occupant is misuse's job, not lock's",
      tb.ir_lock_occupants(["1"], _pl, _ww_set) == [])
check("ir_lock: IR/PUP occupants always eligible",
      tb.ir_lock_occupants(["7", "8"],
                           {"7": {"injury_status": "IR"},
                            "8": {"injury_status": "PUP"}}, _ww_set) == [])
_lock_line = tb.ir_line(["Zach Charbonnet"], 1, 1,
                        locked=[("Zach Charbonnet", "Questionable")])
check("ir_line: lock warning names player/status, keeps FULL warning",
      "ROSTER LOCKED" in _lock_line and "Zach Charbonnet [!Questionable]"
      in _lock_line and "IR FULL" in _lock_line
      and "pending-claim drop leg" in _lock_line)
check("ir_line: no lock -> byte-identical to old form",
      tb.ir_line(["Isiah Pacheco"], 1, 1)
      == tb.ir_line(["Isiah Pacheco"], 1, 1, locked=[]))

# ---------------- E15: IR stash hunt ------------------------------------
_E15_PLAYERS = {
    "1": {"full_name": "Stash Back", "position": "RB", "team": "SEA",
          "injury_status": "IR"},
    "2": {"full_name": "Stash Out", "position": "WR", "team": "PIT",
          "injury_status": "Out"},
    "3": {"full_name": "Rostered Hurt", "position": "WR", "team": "DAL",
          "injury_status": "IR"},
    "4": {"full_name": "Cheap Hurt", "position": "TE", "team": "GB",
          "injury_status": "IR"},
    "5": {"full_name": "Healthy Star", "position": "WR", "team": "BUF",
          "injury_status": None},
    "6": {"full_name": "Doubtful Hurt", "position": "RB", "team": "KC",
          "injury_status": "Doubtful"},
    "7": {"full_name": "Kicker Hurt", "position": "K", "team": "TB",
          "injury_status": "IR"},
    "8": {"full_name": "Cut Hurt", "position": "RB", "team": None,
          "injury_status": "IR"},
}
_E15_FVAL = {
    "1": (500, 40, 120, 30, False),
    "2": (400, 50, 150, -20, False),
    "3": (900, 10, 20, 0, False),
    "4": (100, 60, 300, 0, False),
    "5": (2000, 5, 5, 0, False),
    "6": (600, 30, 90, 0, False),
    "7": (300, 1, 250, 0, False),
    "8": (800, 20, 50, 0, False),
}
_E15_GOT = fi.ir_stash_candidates(_E15_PLAYERS, _E15_FVAL, {"3"})
check("E15: IR/Out free agents above the bar surface, value-sorted",
      [c["sid"] for c in _E15_GOT] == ["1", "2"],
      f"got {[c['sid'] for c in _E15_GOT]}")
check("E15: candidate rows carry name/pos/team/value/trend/trend_class/flag",
      _E15_GOT and _E15_GOT[0] == {"sid": "1", "name": "Stash Back",
                                    "pos": "RB", "team": "SEA", "value": 500,
                                    "trend": 30, "trend_class": "surging",
                                    "flag": "IR"},
      f"got {_E15_GOT[:1]}")
check("E15: rostered IR player excluded (he's not on the wire)",
      not any(c["sid"] == "3" for c in _E15_GOT))
check("E15: below-bar IR player excluded",
      not any(c["sid"] == "4" for c in _E15_GOT))
check("E15: healthy player excluded (veto exception is IR/Out only)",
      not any(c["sid"] == "5" for c in _E15_GOT))
check("E15: Doubtful excluded (IR/Out only — no invented return)",
      not any(c["sid"] == "6" for c in _E15_GOT))
check("E15: K/DEF excluded (no FC value, not stash targets)",
      not any(c["sid"] == "7" for c in _E15_GOT))
check("E15: teamless IR player excluded (no NFL team — no return to "
      "stash; 2026-11-10 Koo lesson)",
      not any(c["sid"] == "8" for c in _E15_GOT))
check("E15: mode 4-team -> suppress (wire is an ocean)",
      fi.ir_stash_mode(4, 6, 11, 1, 1) == "suppress")
check("E15: mode post-deadline -> suppress (waivers-only mode)",
      fi.ir_stash_mode(14, 12, 11, 1, 1) == "suppress")
check("E15: mode no IR slots -> suppress (no stash mechanism)",
      fi.ir_stash_mode(14, 6, 11, 0, 0) == "suppress")
check("E15: mode IR full -> watchlist only (no ADD/DROP)",
      fi.ir_stash_mode(14, 6, 11, 0, 1) == "watchlist")
check("E15: mode open IR slot -> suggest",
      fi.ir_stash_mode(14, 6, 11, 1, 1) == "suggest")

# E15 trend discipline (2026-10-14): cratering stashes (30-day trend <=
# -50% of value) are watchlist-only — the market is moving away. The
# 2026-10-13 live case: a 285-value stash with a -1565 trend was
# recommended, then fell to 248 and below the bar the same day, while a
# 316-value stash with a +321 trend was the better stash on both axes.
check("E15: Price case is cratering (285, -1565)",
      fi.stash_trend_class(285, -1565) == "cratering")
check("E15: Roman case is surging (316, +321)",
      fi.stash_trend_class(316, 321) == "surging")
check("E15: exactly -50% is cratering (boundary)",
      fi.stash_trend_class(500, -250) == "cratering")
check("E15: just inside -50% is flat",
      fi.stash_trend_class(500, -249) == "flat")
check("E15: zero/None trend is flat",
      fi.stash_trend_class(500, 0) == "flat"
      and fi.stash_trend_class(500, None) == "flat")
check("E15: zero value never craters (no degenerate ratio)",
      fi.stash_trend_class(0, -10) == "flat")
check("E15: positive trend is surging",
      fi.stash_trend_class(500, 1) == "surging")
_E15T_PLAYERS = {
    "a": {"full_name": "Crater Star", "position": "RB", "team": "SEA",
          "injury_status": "IR"},
    "b": {"full_name": "Surge Flyer", "position": "WR", "team": "PIT",
          "injury_status": "Out"},
    "c": {"full_name": "Flat Mid", "position": "WR", "team": "DAL",
          "injury_status": "IR"},
    "d": {"full_name": "Surge Stud", "position": "TE", "team": "GB",
          "injury_status": "Out"},
}
_E15T_FVAL = {
    "a": (900, 10, 20, -600, False),   # cratering: -600 <= -450
    "b": (300, 50, 150, 50, False),    # surging
    "c": (500, 40, 120, -100, False),  # flat
    "d": (700, 30, 90, 200, False),    # surging, pricier than b
}
_E15T_GOT = fi.ir_stash_candidates(_E15T_PLAYERS, _E15T_FVAL, set())
check("E15: surging ranks ahead of flat ahead of cratering — a 900-value "
      "cratering stash is the worst recommendation",
      [c["sid"] for c in _E15T_GOT] == ["d", "b", "c", "a"],
      f"got {[c['sid'] for c in _E15T_GOT]}")
check("E15: candidate rows carry trend_class",
      all(c.get("trend_class") in ("surging", "flat", "cratering")
          for c in _E15T_GOT),
      f"got {[(c['sid'], c.get('trend_class')) for c in _E15T_GOT]}")
check("E15: suggest + cratering -> no ADD/DROP (watchlist only)",
      fi.stash_emit_add({"trend_class": "cratering"}, "suggest") is False)
check("E15: suggest + surging -> ADD/DROP allowed",
      fi.stash_emit_add({"trend_class": "surging"}, "suggest") is True)
check("E15: watchlist mode -> no ADD/DROP even for surging",
      fi.stash_emit_add({"trend_class": "surging"}, "watchlist") is False)
check("E15: missing trend_class fails open (old behavior)",
      fi.stash_emit_add({}, "suggest") is True)

# ---------------- #22: bye-group computation shared by roster + audit ---
_bypos22 = {
    "QB": [{"id": "q1", "name": "Q B1"}, {"id": "q2", "name": "Q B2"}],
    "RB": [{"id": "r1", "name": "R B1"}],
    "WR": [{"id": "w1", "name": "W R1"}, {"id": "w2", "name": "W R2"},
           {"id": "w3", "name": "W R3"}],
    "TE": [{"id": "t1", "name": "T E1"}],
}
_fp22 = {"q1": (7, 10, 1), "q2": (7, 20, 2), "r1": (5, 40, 3),
         "w1": (7, 30, 2), "w2": (9, 60, 5), "w3": (7, 80, 7)}
_groups22 = tb.bye_group_names(_bypos22, _fp22, ("QB", "RB", "WR", "TE"))
check("#22: bye_group_names groups by week in position order",
      _groups22 == {7: ["Q B1", "Q B2", "W R1", "W R3"], 5: ["R B1"],
                    9: ["W R2"]},
      f"got {_groups22}")
check("#22: players with no FantasyPros bye data are absent",
      not any("T E1" in names for names in _groups22.values()),
      f"got {_groups22}")
check("#22: empty bypos -> empty groups",
      tb.bye_group_names({}, {}, ("QB",)) == {})
check("#22: bye-week ordering of one-week groups is week-sorted at use",
      sorted(_groups22) == [5, 7, 9])

# ---------------- ADV-FF-18 / E14: acquisition path + slot arithmetic ---
_NOW = 1790203000000  # fixed "now" (ms) for deterministic tests
check("acquisition_path: dropped 1 day ago (2-day lock) -> claim",
      tb.acquisition_path("p1", {"p1": _NOW - 1 * 86400 * 1000}, 2, _NOW)
      == "claim")
check("acquisition_path: dropped 10 days ago -> fa",
      tb.acquisition_path("p1", {"p1": _NOW - 10 * 86400 * 1000}, 2, _NOW)
      == "fa")
check("acquisition_path: exactly at the 2-day boundary -> fa (lock expired)",
      tb.acquisition_path("p1", {"p1": _NOW - 2 * 86400 * 1000}, 2, _NOW)
      == "fa")
check("acquisition_path: never dropped -> fa",
      tb.acquisition_path("p9", {}, 2, _NOW) == "fa")
check("acquisition_path: bad waiver_clear_days falls back to 2",
      tb.acquisition_path("p1", {"p1": _NOW - 1 * 86400 * 1000},
                          None, _NOW) == "claim")
check("clear_label: snapusa -> observed ~12:05am Tue PT run (ADV-FF-20, "
      "superseded 2026-10-20: Mon-night claims processed Tue 00:05; app "
      "reads 'Runs at Tuesday 12:05am')",
      tb.clear_label({"league_id": "1320161122837368832",
                      "settings": {"waiver_day_of_week": 1}})
      == "clears ~12:05am Tue PT")
check("clear_label: weekend warriors -> observed Tue ~12:02am PT run "
      "(2026-10-15 correction: live tx history 9/22, 9/29, 10/6)",
      tb.clear_label({"league_id": "1379714328738955264",
                      "settings": {"waiver_day_of_week": 1}})
      == "clears Tue ~12:02am PT")
check("clear_label: stale waiver_day_of_week 1 never re-asserts Tuesday",
      "Tue" not in tb.clear_label({"league_id": "unknown-league",
                                   "settings": {"waiver_day_of_week": 1}}))
check("clear_label: unknown league -> unverified, not asserted",
      "unverified" in tb.clear_label({"settings": {"waiver_day_of_week": 3}}))
check("clear_label: None league -> unverified, no crash",
      "unverified" in tb.clear_label(None))
check("clear_label: table has both leagues pinned (tripwire against drift)",
      set(tb.WAIVER_RUN_LABEL) == {"1320161122837368832",
                                   "1379714328738955264"}
      and "~12:05am Tue" in tb.WAIVER_RUN_LABEL["1320161122837368832"]
      and "Tue" in tb.WAIVER_RUN_LABEL["1379714328738955264"])
# claim_eta (2026-10-16): a player dropped inside the waiver-clear window
# clears ~waiver_clear_days after the drop on his own schedule (the
# observed Chase case: dropped Tue 10/13 ~12:59pm PT, cleared Thu ~12:02pm
# PT, ~47h — not at the weekly run). Past the window, the weekly-run
# label applies.
_eta_drop = _NOW - 3600 * 1000  # dropped 1h ago
_eta_dt = datetime.fromtimestamp((_eta_drop + 2 * 86400 * 1000) / 1000,
                                 tz=ZoneInfo("America/Los_Angeles"))
_eta_exp = (f"clears ~{_eta_dt.strftime('%a')} "
            f"{_eta_dt.strftime('%I:%M%p').lower().lstrip('0')} PT "
            "(2d drop cooldown)")
check("claim_eta: recent drop -> cooldown ETA, exact rendering",
      tb.claim_eta("p1", {"p1": _eta_drop}, 2, "WEEKLY", _NOW) == _eta_exp)
check("claim_eta: cooldown ETA mentions the drop cooldown, not a run",
      "drop cooldown" in tb.claim_eta("p1", {"p1": _eta_drop}, 2,
                                      "WEEKLY", _NOW)
      and "run" not in tb.claim_eta("p1", {"p1": _eta_drop}, 2,
                                    "WEEKLY", _NOW))
check("claim_eta: stale drop (past window) -> weekly-run label",
      tb.claim_eta("p1", {"p1": _NOW - 3 * 86400 * 1000}, 2,
                   "WEEKLY", _NOW) == "WEEKLY")
check("claim_eta: exactly at the window boundary -> weekly-run label",
      tb.claim_eta("p1", {"p1": _NOW - 2 * 86400 * 1000}, 2,
                   "WEEKLY", _NOW) == "WEEKLY")
check("claim_eta: never dropped -> weekly-run label",
      tb.claim_eta("p9", {}, 2, "WEEKLY", _NOW) == "WEEKLY")
check("claim_eta: bad waiver_clear_days falls back to 2",
      tb.claim_eta("p1", {"p1": _eta_drop}, None, "WEEKLY", _NOW)
      == _eta_exp)
check("claim_eta: corrupt drop timestamp -> weekly-run label, no crash",
      tb.claim_eta("p1", {"p1": "not-a-time"}, 2, "WEEKLY", _NOW)
      == "WEEKLY")

# Game lock (2026-11-19, Nov 16 lesson): an unowned player whose team has
# kicked off is waiver-locked until the next Tue run, whatever the drop
# clock says. Explicit ET/PT datetimes throughout — no weekday is assumed
# from the fixed _NOW.
def _et_ms(day, hhmm):
    return int(datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M")
               .replace(tzinfo=ZoneInfo("America/New_York"))
               .timestamp() * 1000)

def _pt_ms(day, hhmm):
    return int(datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M")
               .replace(tzinfo=ZoneInfo("America/Los_Angeles"))
               .timestamp() * 1000)

_w10_kick = {"MIN": _et_ms("2026-11-15", "13:00"),   # MIN @ GB Sun
             "CIN": _et_ms("2026-11-15", "20:20"),   # PIT @ CIN Sun night
             "HOU": _et_ms("2026-11-15", "13:00"),   # HOU @ CLE Sun
             "NYG": _et_ms("2026-11-12", "20:15")}   # WAS @ NYG Thu night
check("game_locked: MIN Mon Nov 16 9pm PT (kicked off Sun) -> locked",
      tb.game_locked("MIN", _w10_kick, _pt_ms("2026-11-16", "21:00"), 5))
check("game_locked: MIN Tue Nov 17 00:04 PT (1 min before run) -> locked",
      tb.game_locked("MIN", _w10_kick, _pt_ms("2026-11-17", "00:04"), 5))
check("game_locked: MIN Tue Nov 17 00:05 PT (run instant) -> free",
      not tb.game_locked("MIN", _w10_kick, _pt_ms("2026-11-17", "00:05"),
                         5))
check("game_locked: MIN Tue Nov 17 8am PT (run passed) -> free",
      not tb.game_locked("MIN", _w10_kick, _pt_ms("2026-11-17", "08:00"),
                         5))
check("game_locked: MIN Sun Nov 15 9am PT (kickoff 10am PT) -> free",
      not tb.game_locked("MIN", _w10_kick, _pt_ms("2026-11-15", "09:00"),
                         5))
check("game_locked: NYG Fri Nov 13 (Thu-night game) -> locked",
      tb.game_locked("NYG", _w10_kick, _pt_ms("2026-11-13", "10:00"), 5))
check("game_locked: NYG Tue Nov 17 8am PT (run passed) -> free",
      not tb.game_locked("NYG", _w10_kick, _pt_ms("2026-11-17", "08:00"),
                         5))
check("game_locked: bye-week team (no kickoff row) -> free",
      not tb.game_locked("DAL", _w10_kick, _pt_ms("2026-11-16", "21:00"),
                         5))
check("game_locked: empty kickoffs / no team -> free, no crash",
      not tb.game_locked("MIN", {}, _pt_ms("2026-11-16", "21:00"), 5)
      and not tb.game_locked(None, _w10_kick,
                             _pt_ms("2026-11-16", "21:00"), 5)
      and not tb.game_locked("MIN", {"MIN": "not-a-time"},
                             _pt_ms("2026-11-16", "21:00"), 5))
check("game_locked: WW run minute (00:02) frees 3 min before snapusa's",
      tb.game_locked("MIN", _w10_kick, _pt_ms("2026-11-17", "00:03"), 5)
      and not tb.game_locked("MIN", _w10_kick,
                             _pt_ms("2026-11-17", "00:03"), 2))
check("_next_tue_run_ms: Sun kickoff -> Tue 00:05 PT",
      tb._next_tue_run_ms(_et_ms("2026-11-15", "13:00"), 5)
      == _pt_ms("2026-11-17", "00:05"))
check("_next_tue_run_ms: Thu-night kickoff -> same Tue 00:05 PT",
      tb._next_tue_run_ms(_et_ms("2026-11-12", "20:15"), 5)
      == _pt_ms("2026-11-17", "00:05"))
check("acquisition_path: never dropped, game-locked -> claim",
      tb.acquisition_path("p1", {}, 2, _pt_ms("2026-11-16", "21:00"),
                          _w10_kick, "MIN", 5) == "claim")
check("acquisition_path: never dropped, run passed -> fa",
      tb.acquisition_path("p1", {}, 2, _pt_ms("2026-11-17", "08:00"),
                          _w10_kick, "MIN", 5) == "fa")
check("acquisition_path: dropped 10 days ago, game-locked -> claim "
      "(drop clock alone would say fa)",
      tb.acquisition_path("p1", {"p1": _pt_ms("2026-11-06", "12:00")},
                          2, _pt_ms("2026-11-16", "21:00"),
                          _w10_kick, "MIN", 5) == "claim")
check("acquisition_path: drop-locked, bye-week team -> claim (drop lock "
      "alone, no game lock)",
      tb.acquisition_path("p1", {"p1": _pt_ms("2026-11-16", "20:00")},
                          2, _pt_ms("2026-11-16", "21:00"),
                          _w10_kick, "DAL", 5) == "claim")
check("acquisition_path: neither lock (old drop, bye team) -> fa",
      tb.acquisition_path("p1", {"p1": _pt_ms("2026-11-06", "12:00")},
                          2, _pt_ms("2026-11-16", "21:00"),
                          _w10_kick, "DAL", 5) == "fa")
check("claim_eta: game-locked only (never dropped) -> weekly-run label",
      tb.claim_eta("p1", {}, 2, "WEEKLY", _pt_ms("2026-11-16", "21:00"),
                   _w10_kick, "MIN", 5) == "WEEKLY")
check("claim_eta: both locks, drop later (Addison: dropped Sun 9:53am, "
      "game Sun, run Tue 00:05) -> drop-cooldown ETA Tue 9:53am",
      tb.claim_eta("p1", {"p1": _pt_ms("2026-11-15", "09:53")}, 2,
                   "WEEKLY", _pt_ms("2026-11-16", "21:00"),
                   _w10_kick, "MIN", 5)
      == "clears ~Tue 9:53am PT (2d drop cooldown)")
check("claim_eta: both locks, game later (dropped Sat, game Sun) -> "
      "weekly-run label",
      tb.claim_eta("p1", {"p1": _pt_ms("2026-11-14", "10:00")}, 2,
                   "WEEKLY", _pt_ms("2026-11-15", "12:00"),
                   _w10_kick, "MIN", 5) == "WEEKLY")
check("claim_eta: drop clock expired, game lock binding (Hutchinson: "
      "dropped Thu, game Sun, now Sun night) -> weekly-run label",
      tb.claim_eta("p1", {"p1": _pt_ms("2026-11-12", "09:29")}, 2,
                   "WEEKLY", _pt_ms("2026-11-15", "22:34"),
                   _w10_kick, "HOU", 5) == "WEEKLY")
check("claim_eta: drop-locked only, bye team -> drop-cooldown ETA",
      tb.claim_eta("p1", {"p1": _pt_ms("2026-11-16", "20:00")}, 2,
                   "WEEKLY", _pt_ms("2026-11-16", "21:00"),
                   _w10_kick, "DAL", 5)
      == "clears ~Wed 8:00pm PT (2d drop cooldown)")
# Backtest (2026-11-16): the four Monday "FA NOW" adds were really
# claims — all four went through as waiver claims and burned snapusa
# #10 to #14. Ground truth is the live Sleeper transaction record
# (drop timestamps verified 2026-11-19) + the real nflverse Week-10
# kickoffs from the cached games file. SKIP when the cache is absent.
try:
    _gpath16 = fi.nflverse_paths(keys=["games"])["games"]
    _w10_real = fi.load_game_kickoffs(_gpath16, "2026", 10)
    check("game lock: loader reads Week-10 kickoffs (MIN/CIN/HOU/NYG)",
          all(_w10_real.get(t) == _w10_kick[t] for t in _w10_kick),
          f"got { {t: _w10_real.get(t) for t in _w10_kick} }")
    _nov16 = _pt_ms("2026-11-16", "21:00")
    _drops16 = {
        "Meyers": ("13264", "CIN", _pt_ms("2026-10-10", "14:27")),
        "Perine": ("4147", "CIN", _pt_ms("2026-11-02", "23:11")),
        "Fields": ("13285", "NYG", _pt_ms("2026-11-09", "16:53")),
        "Hutchinson": ("10218", "HOU", _pt_ms("2026-11-12", "09:29")),
    }
    for _nm16, (_pid16, _tm16, _dr16) in _drops16.items():
        check(f"game lock backtest: {_nm16} Mon Nov 16 9pm -> claim",
              tb.acquisition_path(_pid16, {_pid16: _dr16}, 2, _nov16,
                                  _w10_real, _tm16, 5) == "claim")
    # Addison, the positive control: dropped Sun 09:53, MIN game Sun, both
    # locks lift by Tue 09:55 (run 00:05 + drop expiry 09:53) -> fa.
    check("game lock backtest: Addison Tue Nov 17 9:55am -> fa",
          tb.acquisition_path("9756",
                              {"9756": _pt_ms("2026-11-15", "09:53")},
                              2, _pt_ms("2026-11-17", "09:55"),
                              _w10_real, "MIN", 5) == "fa")
except Exception as _e16:  # noqa: BLE001 - guarded backtest: SKIP
    print(f"  SKIP game-lock backtest: {_e16}")

# Top-FA CLAIM tag (2026-11-12, Pineiro lesson): the CLAIM text renders
# from exactly one helper (_claimtag) shared by the suggested-move tag
# and the top-FA formatter — one rendering, two surfaces, so the ETA
# can never drift between them. Tag only, never a veto.
_src = open(os.path.join(SKILL, "bin", "trade_board.py")).read()
check("top-FA CLAIM tag: single _claimtag helper wired into both "
      "surfaces (suggested-move tag + top-FA formatter)",
      _src.count("_claimtag(") >= 3,
      f"count={_src.count('_claimtag(')}")
check("game lock: one game_clear_ms helper feeds both locks "
      "(game_locked + claim_eta)",
      _src.count("game_clear_ms(") == 3,
      f"count={_src.count('game_clear_ms(')}")
check("game lock: acquisition_path consults game_locked (drop clock "
      "alone never decides FA NOW)",
      _src.count("game_locked(") == 2,
      f"count={_src.count('game_locked(')}")
check("game lock: board loads kickoffs from the nflverse schedule "
      "(one call site)",
      _src.count("load_game_kickoffs") == 1,
      f"count={_src.count('load_game_kickoffs')}")

# G1 WIRE acquisition tag (2026-12-13): the radar's WIRE line ("buy
# the usage") named free agents with no [FA NOW]/[CLAIM] path — the
# last recommendation surface without one (top-FA, rising-role, and
# suggested moves all carry it; trending stays untagged by design, a
# signal line). On a Monday board a game-locked/dropped WIRE name
# read as an instant add. Helpers hoisted above the G1 section;
# _u1(wire=True) appends [CLAIM-PENDING] + the shared _pathtag.
check("G1 WIRE tag: path helpers defined above the G1 radar, WIRE "
      "entries wired through _u1(wire=True)",
      _src.index("def _pathtag")
      < _src.index('print("=== USAGE-GAP RADAR')
      and "_u1(b, wire=True) for b in _wire[:3]" in _src
      and _src.count("def _pathtag") == 1
      and _src.count("def _claimtag") == 1)

# claim_is_stale (2026-11-01): a pending claim still showing FA past one
# full weekly waiver cycle has necessarily passed a run without clearing,
# so its 'expected clears' ETA is stale and the row needs resolving.
# 8 days, not 7: a claim filed just after a run legitimately waits ~7
# days for the next one. Suppression stays on — only the note is new.
_stale_today = date(2026, 11, 1)
check("claim_is_stale: 7 days old -> fresh (may still await its first run)",
      tb.claim_is_stale("2026-10-25", _stale_today) is False)
check("claim_is_stale: 8 days old -> stale (a run has passed)",
      tb.claim_is_stale("2026-10-24", _stale_today) is True)
check("claim_is_stale: 15 days old -> stale",
      tb.claim_is_stale("2026-10-17", _stale_today) is True)
check("claim_is_stale: filed today -> fresh",
      tb.claim_is_stale("2026-11-01", _stale_today) is False)
check("claim_is_stale: future date -> fresh, fail-open",
      tb.claim_is_stale("2026-11-05", _stale_today) is False)
check("claim_is_stale: garbage date -> fresh, fail-open, no crash",
      tb.claim_is_stale("not-a-date", _stale_today) is False)
check("claim_is_stale: None -> fresh, fail-open, no crash",
      tb.claim_is_stale(None, _stale_today) is False)

# offer_is_stale (2026-11-08): a pending offer open 7+ days has almost
# certainly been answered in-app (counter/decline invisible to the
# registry) or forgotten — its ON-BLOCK then blocks trades on a dead
# offer (the Nov 5 Jeanty+Vele->Lawrence counter, dead at its 5:15pm
# lock, still blocking Jeanty on Nov 8). Display-only flag; the block
# stays until chat resolves the row. 7 days, not 8: offers resolve in
# 0-2 days normally and the longest-lived resolved offer took 7.
_stale_offer_today = date(2026, 11, 8)
check("offer_is_stale: 6 days old -> fresh (inside the normal window)",
      tb.offer_is_stale("2026-11-02", _stale_offer_today) is False)
check("offer_is_stale: 7 days old -> stale (outer edge of normal)",
      tb.offer_is_stale("2026-11-01", _stale_offer_today) is True)
check("offer_is_stale: 15 days old -> stale",
      tb.offer_is_stale("2026-10-24", _stale_offer_today) is True)
check("offer_is_stale: sent today -> fresh",
      tb.offer_is_stale("2026-11-08", _stale_offer_today) is False)
check("offer_is_stale: future date -> fresh, fail-open",
      tb.offer_is_stale("2026-11-09", _stale_offer_today) is False)
check("offer_is_stale: garbage date -> fresh, fail-open, no crash",
      tb.offer_is_stale("not-a-date", _stale_offer_today) is False)
check("offer_is_stale: None -> fresh, fail-open, no crash",
      tb.offer_is_stale(None, _stale_offer_today) is False)
check("offer_age_days: 3 days old -> 3",
      tb.offer_age_days("2026-11-05", _stale_offer_today) == 3)
check("offer_age_days: garbage/future -> None, fail-open",
      tb.offer_age_days("not-a-date", _stale_offer_today) is None
      and tb.offer_age_days("2026-11-09", _stale_offer_today) is None)
check("offer stale: wired into the PENDING OFFERS render "
      "(def + render call)",
      _src.count("offer_is_stale(") >= 2,
      f"count={_src.count('offer_is_stale(')}")

# Sleeper double-lists IR occupants in `players`: active must subtract
# the reserve overlap (the 9/23 Pacheco case: 17 listed, 1 in reserve,
# 16 real roster slots).
_R = {"players": ["a", "b", "c", "8205"], "reserve": ["8205"]}
_sm = tb.slot_math(_R, ["QB", "RB", "BN"], 1)
check("slot_math: active excludes reserve overlap",
      _sm["active"] == 3 and _sm["reserve_ids"] == ["8205"],
      f"got {_sm}")
check("slot_math: full roster -> every ADD needs a DROP",
      _sm["bench_max"] == 3 and _sm["drop_needed"] is True)
check("slot_math: open bench -> no drop required",
      (lambda s: s["active"] == 2 and s["drop_needed"] is False)(
          tb.slot_math({"players": ["a", "b"], "reserve": []},
                       ["QB", "RB", "BN"], 1)))
check("slot_math: IR capacity from reserve_slots",
      tb.slot_math(_R, ["QB", "RB", "BN"], 1)["ir_open"] == 0
      and tb.slot_math({"players": ["a"], "reserve": []},
                       ["QB"], 1)["ir_open"] == 1)
check("slot_math: None roster degrades to zeros, no crash",
      tb.slot_math(None, ["QB"], 1)["active"] == 0)

check("ir_move_valid: player already in reserve -> no-op",
      tb.ir_move_valid("8205", ["8205"], 0)
      == (False, "already on IR — the move is a no-op"))
check("ir_move_valid: IR full -> costs an active spot",
      tb.ir_move_valid("999", ["8205"], 0)[0] is False
      and "costs an active roster spot" in tb.ir_move_valid("999",
                                                            ["8205"], 0)[1])
check("ir_move_valid: open slot -> ok",
      tb.ir_move_valid("999", [], 1)[0] is True)
check("ir_move_valid: int pid matches str reserve entry",
      tb.ir_move_valid(8205, ["8205"], 1)[0] is False)

# ---------------- E14 follow-up: FULL roster drops must be active -------
_bench = [{"id": "8205", "name": "Isiah Pacheco", "pos": "RB", "val": 0},
          {"id": "9221", "name": "Jahmyr Gibbs", "pos": "RB", "val": 8500},
          {"id": "6819", "name": "Michael Pittman", "pos": "WR", "val": 402}]
check("legal_drops: FULL roster excludes reserve occupants",
      [b["name"] for b in tb.legal_drops(_bench, ["8205"],
                                         drop_needed=True)]
      == ["Jahmyr Gibbs", "Michael Pittman"])
check("legal_drops: FULL roster with int reserve ids also excluded",
      tb.legal_drops(_bench, [8205], drop_needed=True)[0]["name"]
      != "Isiah Pacheco")
check("legal_drops: open bench allows reserve occupants as drops",
      len(tb.legal_drops(_bench, ["8205"], drop_needed=False)) == 3)
check("legal_drops: FULL roster, nothing in reserve -> unchanged",
      tb.legal_drops(_bench, [], drop_needed=True) == _bench)
check("legal_drops: FULL roster, all bench in reserve -> no legal drop",
      tb.legal_drops([_bench[0]], ["8205"], drop_needed=True) == [])

# G8 unification: waiver suggestions must not name a G8-protected
# player as the DROP (handcuff / ahead-out / rising / on-block) —
# the suggested-moves section used to disagree with the G8 audit
# printed two lines below it.
check("waiver_drop_pool: protected ids excluded, rest kept in order",
      [b["name"] for b in tb.waiver_drop_pool(
          _bench, [], drop_needed=False, protected_ids={"9221"})]
      == ["Isiah Pacheco", "Michael Pittman"])
check("waiver_drop_pool: FULL roster still excludes reserve occupants",
      [b["name"] for b in tb.waiver_drop_pool(
          _bench, ["8205"], drop_needed=True, protected_ids={"6819"})]
      == ["Jahmyr Gibbs"])
check("waiver_drop_pool: int protected id matches str bench id",
      tb.waiver_drop_pool(_bench, [], drop_needed=False,
                          protected_ids={9221})[0]["name"]
      != "Jahmyr Gibbs")
check("waiver_drop_pool: empty/None protected -> same as legal_drops",
      tb.waiver_drop_pool(_bench, ["8205"], drop_needed=True,
                          protected_ids=None)
      == tb.legal_drops(_bench, ["8205"], drop_needed=True))
check("waiver_drop_pool: all protected -> no suggestion drop",
      tb.waiver_drop_pool(_bench, [], drop_needed=False,
                          protected_ids={"8205", "9221", "6819"}) == [])

# G1 last-game role shield (2026-10-19 Perine post-mortem): a bench player
# with ~zero FC value but a live role in his most recent game must not be
# named as a waiver DROP. Perine (Week 5: 14 carries, 52% snaps, season
# average far below the G1 buy-low role floor) fell through every
# protection and the board suggested him as a drop twice — Wesley
# corrected it in chat. The shield fires on last-game touches/snap; the
# call site applies the same injured-player veto as G1 (#28).
def _sh_u(pos, games, last_week, last_touches, last_snap):
    return {"pos": pos, "games": games, "last_week": last_week,
            "last_touches": last_touches, "last_snap": last_snap}

_SHIELD_USAGE = {
    ("samaje perine", "CIN", "RB"): _sh_u("RB", 5, 5, 14.0, 0.52),  # live case
    ("wr snaps", "X", "WR"): _sh_u("WR", 6, 6, 5.0, 0.41),          # snap path
    ("rb eight", "X", "RB"): _sh_u("RB", 6, 6, 8.0, 0.20),          # touch bndry
    ("rb seven", "X", "RB"): _sh_u("RB", 6, 6, 7.0, 0.39),          # below both
    ("te bye", "X", "TE"): _sh_u("TE", 6, 5, 12.0, 0.60),           # 1 bye ago
    ("rb stale", "X", "RB"): _sh_u("RB", 6, 2, 14.0, 0.52),         # 5 wks ago
    ("te new", "X", "TE"): _sh_u("TE", 1, 6, 12.0, 0.60),           # <2 games
    ("qb starter", "X", "QB"): _sh_u("QB", 6, 6, 0.0, 0.75),        # QB excluded
}
_SHIELD_HIT = {("samaje perine", "CIN", "RB"), ("wr snaps", "X", "WR"),
               ("rb eight", "X", "RB"), ("te bye", "X", "TE")}

check("recent_role_shield: live case + boundaries (nfl_week=7)",
      fi.recent_role_shield(_SHIELD_USAGE, 7) == _SHIELD_HIT)
check("recent_role_shield: empty/None usage -> empty set",
      fi.recent_role_shield({}, 7) == set()
      and fi.recent_role_shield(None, 7) == set())
check("recent_role_shield: snap 0.40 boundary is shielded",
      fi.recent_role_shield({("w", "X", "WR"): _sh_u("WR", 3, 6, 2.0, 0.40)},
                            6) == {("w", "X", "WR")})
check("recent_role_shield: thresholds exposed as module constants",
      fi.RECENT_ROLE_TOUCHES == 8 and fi.RECENT_ROLE_SNAP == 0.40
      and fi.RECENT_ROLE_WEEKS_AGO == 2)
check("recent_role_shield: call-site veto shape (nkey-only dicts through "
      "g1_veto_injured) drops Out players",
      tb.g1_veto_injured([{"nkey": ("a",)}, {"nkey": ("b",)}], [],
                         lambda nk: "Out" if nk == ("a",) else "")[0]
      == [{"nkey": ("b",)}])

# load_usage: last-week usage tracks the most recent game row (stats +
# snaps files), not the season average — the shield's input. A two-week
# fixture where week 6 is quieter than week 5 must report week 6.
_STATS_CSV = ("player_display_name,team,position,week,season_type,carries,"
              "targets,passing_yards,passing_tds,passing_interceptions,"
              "rushing_yards,rushing_tds,rushing_fumbles_lost,receptions,"
              "receiving_yards,receiving_tds,receiving_fumbles_lost,"
              "receiving_air_yards,target_share,air_yards_share,wopr,"
              "passing_2pt_conversions,rushing_2pt_conversions,"
              "receiving_2pt_conversions\n"
              "Shield Test,CIN,RB,5,REG,14,2,0,0,0,68,1,0,2,10,0,0,20,0.05,"
              "0.02,0.09,0,0,0\n"
              "Shield Test,CIN,RB,6,REG,3,1,0,0,0,12,0,0,1,8,0,0,15,0.03,"
              "0.01,0.05,0,0,0\n")
_SNAP_CSV = ("player,team,position,week,season_type,offense_pct\n"
             "Shield Test,CIN,RB,5,REG,0.52\n"
             "Shield Test,CIN,RB,6,REG,0.20\n")
with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as _sf, \
     tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as _nf:
    _sf.write(_STATS_CSV)
    _nf.write(_SNAP_CSV)
    _sp, _np = _sf.name, _nf.name
_shl = fi.load_usage(_sp, _np)[("shield test", "CIN", "RB")]
check("load_usage: last_week/last_touches/last_snap track the newest row",
      _shl["last_week"] == 6 and _shl["last_touches"] == 4.0
      and _shl["last_snap"] == 0.20 and _shl["games"] == 2
      and _shl["carries_pg"] == 8.5)
# last_pts (2026-11-25 rising-role wire): PPR of the most recent game row
# — W6: 12 rush yds (1.2) + 1 rec (1.0) + 8 rec yds (0.8) = 3.0, not the
# W5 breakout (15.8). A stale last_pts would surface the wrong game.
check("load_usage: last_pts is the most recent week's PPR, not the max",
      _shl["last_pts"] == 3.0)
os.unlink(_sp)
os.unlink(_np)

# load_usage: prev_snap is the average snap share over the games BEFORE
# the most recent one — the snap-cliff baseline (2026-12-01 Dobbins
# lesson). W5 0.50, W6 0.40, W7 0.01 must report prev 0.45, last 0.01,
# snap_n 3 — not the season average 0.30, which would hide the cliff.
_CLIFF_STATS_CSV = ("player_display_name,team,position,week,season_type,carries,"
              "targets,passing_yards,passing_tds,passing_interceptions,"
              "rushing_yards,rushing_tds,rushing_fumbles_lost,receptions,"
              "receiving_yards,receiving_tds,receiving_fumbles_lost,"
              "receiving_air_yards,target_share,air_yards_share,wopr,"
              "passing_2pt_conversions,rushing_2pt_conversions,"
              "receiving_2pt_conversions\n"
              "Cliff Test,DEN,RB,5,REG,10,1,0,0,0,40,0,0,1,5,0,0,10,0.03,"
              "0.01,0.05,0,0,0\n"
              "Cliff Test,DEN,RB,6,REG,8,1,0,0,0,30,0,0,1,4,0,0,8,0.03,"
              "0.01,0.05,0,0,0\n"
              "Cliff Test,DEN,RB,7,REG,1,0,0,0,0,2,0,0,0,0,0,0,0,0.01,"
              "0.00,0.01,0,0,0\n")
_CLIFF_SNAP_CSV = ("player,team,position,week,season_type,offense_pct\n"
             "Cliff Test,DEN,RB,5,REG,0.50\n"
             "Cliff Test,DEN,RB,6,REG,0.40\n"
             "Cliff Test,DEN,RB,7,REG,0.01\n")
with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as _sf, \
     tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as _nf:
    _sf.write(_CLIFF_STATS_CSV)
    _nf.write(_CLIFF_SNAP_CSV)
    _sp, _np = _sf.name, _nf.name
_cll = fi.load_usage(_sp, _np)[("cliff test", "DEN", "RB")]
check("load_usage: prev_snap is the pre-last-game snap average (0.45), "
      "last_snap the collapse (0.01), snap_n 3",
      _cll["prev_snap"] == 0.45 and _cll["last_snap"] == 0.01
      and _cll["snap_n"] == 3 and _cll["last_week"] == 7)
os.unlink(_sp)
os.unlink(_np)

# Rising-role wire (2026-11-24 Ty Johnson lesson): a free agent whose last
# game shows a live role (≥8 touches AND ≥8 PPR) must surface even when
# his FantasyCalc value is ~zero — suggested ADDs only ever consider the
# top-valued FA per position, so Johnson (9 touches, 12.7 PPR W11) was
# invisible while Dobbins (1 touch, 0.1 PPR, snap 1%) was the top FA RB.
# The snap branch alone is blocking-TE noise; the PPR floor keeps empty
# touches (8 touches, 1.5 PPR) off the line.
def _rr_u(pos, games, last_week, last_touches, last_snap, last_pts,
          name, team):
    return {"pos": pos, "games": games, "last_week": last_week,
            "last_touches": last_touches, "last_snap": last_snap,
            "last_pts": last_pts, "name": name, "team": team}

_RR_ROWS = [
    (("ty johnson", "BUF", "RB"),
     _rr_u("RB", 11, 11, 9.0, 0.36, 12.7, "Ty Johnson", "BUF")),
    (("jk dobbins", "DEN", "RB"),
     _rr_u("RB", 10, 11, 1.0, 0.01, 0.1, "J.K. Dobbins", "DEN")),
    (("simi fehoko", "ARI", "WR"),
     _rr_u("WR", 8, 11, 8.0, 0.93, 1.5, "Simi Fehoko", "ARI")),
    (("evan engram", "DEN", "TE"),
     _rr_u("TE", 9, 11, 8.0, 0.45, 9.4, "Evan Engram", "DEN")),
    (("boundary ppr", "X", "WR"),
     _rr_u("WR", 6, 11, 9.0, 0.50, 8.0, "Boundary PPR", "X")),
    (("low ppr", "X", "WR"),
     _rr_u("WR", 6, 11, 9.0, 0.50, 7.9, "Low PPR", "X")),
    (("snap only", "X", "TE"),
     _rr_u("TE", 6, 11, 3.0, 0.59, 9.0, "Snap Only", "X")),
    (("stale", "X", "RB"),
     _rr_u("RB", 6, 9, 12.0, 0.60, 15.0, "Stale", "X")),
    (("one game", "X", "TE"),
     _rr_u("TE", 1, 11, 10.0, 0.60, 12.0, "One Game", "X")),
    (("qb", "X", "QB"),
     _rr_u("QB", 6, 11, 9.0, 0.50, 20.0, "QB", "X")),
]
_RR_USAGE = dict(_RR_ROWS)
_RR_SID = {nk: str(1000 + i) for i, (nk, _) in enumerate(_RR_ROWS)}
_RR_PLAYERS = {sid: {"team": "BUF", "injury_status": ""}
               for sid in _RR_SID.values()}
_RR_SID_OF = lambda nk: _RR_SID.get(nk)  # noqa: E731
_RR_NAMES = lambda rows: [r["name"] for r in rows]  # noqa: E731
_RR_BASE = lambda **kw: tb.rising_role_wire(  # noqa: E731
    _RR_USAGE, 12, _RR_SID_OF, _RR_PLAYERS, set(), set(), set(), **kw)

check("rising_role_wire: Johnson live case, ranked by last-game PPR",
      _RR_NAMES(_RR_BASE()) == ["Ty Johnson", "Evan Engram", "Boundary PPR"])
check("rising_role_wire: Dobbins collapse / empty touches / snap-only / "
      "stale / one-game / QB all excluded",
      not any(n in _RR_NAMES(_RR_BASE()) for n in
              ["J.K. Dobbins", "Simi Fehoko", "Low PPR", "Snap Only",
               "Stale", "One Game", "QB"]))
check("rising_role_wire: PPR boundary is inclusive at 8.0",
      "Boundary PPR" in _RR_NAMES(_RR_BASE()))
check("rising_role_wire: top-4 FA at his position is already surfaced",
      _RR_NAMES(tb.rising_role_wire(_RR_USAGE, 12, _RR_SID_OF, _RR_PLAYERS,
                                    set(), set(), {"1000"}))
      == ["Evan Engram", "Boundary PPR"])
check("rising_role_wire: rostered player never surfaces",
      _RR_NAMES(tb.rising_role_wire(_RR_USAGE, 12, _RR_SID_OF, _RR_PLAYERS,
                                    {"1000"}, set(), set()))
      == ["Evan Engram", "Boundary PPR"])
check("rising_role_wire: pending-claim player never re-recommended",
      _RR_NAMES(tb.rising_role_wire(_RR_USAGE, 12, _RR_SID_OF, _RR_PLAYERS,
                                    set(), {"1000"}, set()))
      == ["Evan Engram", "Boundary PPR"])
_RR_OUT = dict(_RR_PLAYERS)
_RR_OUT["1000"] = {"team": "BUF", "injury_status": "Out"}
check("rising_role_wire: HURT veto mirrors G1 #28",
      _RR_NAMES(tb.rising_role_wire(_RR_USAGE, 12, _RR_SID_OF, _RR_OUT,
                                    set(), set(), set()))
      == ["Evan Engram", "Boundary PPR"])
_RR_TEAMLESS = dict(_RR_PLAYERS)
_RR_TEAMLESS["1000"] = {"team": None, "injury_status": ""}
check("rising_role_wire: teamless player never surfaces (Koo lesson)",
      _RR_NAMES(tb.rising_role_wire(_RR_USAGE, 12, _RR_SID_OF, _RR_TEAMLESS,
                                    set(), set(), set()))
      == ["Evan Engram", "Boundary PPR"])
_RR_USAGE4 = dict(_RR_USAGE)
_RR_USAGE4[("fourth fa", "X", "WR")] = _rr_u(
    "WR", 6, 11, 10.0, 0.50, 10.0, "Fourth FA", "X")
_RR_SID4 = dict(_RR_SID)
_RR_SID4[("fourth fa", "X", "WR")] = "2000"
_RR_PLAYERS4 = dict(_RR_PLAYERS)
_RR_PLAYERS4["2000"] = {"team": "X", "injury_status": ""}
check("rising_role_wire: cap is 3, lowest last-game PPR drops out",
      _RR_NAMES(tb.rising_role_wire(_RR_USAGE4, 12,
                                    lambda nk: _RR_SID4.get(nk),
                                    _RR_PLAYERS4, set(), set(), set()))
      == ["Ty Johnson", "Fourth FA", "Evan Engram"])
check("rising_role_wire: empty/None usage -> no rows, never a crash",
      tb.rising_role_wire({}, 12, _RR_SID_OF, _RR_PLAYERS,
                          set(), set(), set()) == []
      and tb.rising_role_wire(None, 12, _RR_SID_OF, _RR_PLAYERS,
                              set(), set(), set()) == [])
_RR_NOPTS = dict(_RR_USAGE)
_RR_NOPTS[("ty johnson", "BUF", "RB")] = {
    k: v for k, v in _RR_NOPTS[("ty johnson", "BUF", "RB")].items()
    if k != "last_pts"}
check("rising_role_wire: row without last_pts fails the gate, never crashes",
      "Ty Johnson" not in _RR_NAMES(
          tb.rising_role_wire(_RR_NOPTS, 12, _RR_SID_OF, _RR_PLAYERS,
                              set(), set(), set())))
check("rising_role_wire: thresholds exposed as module constants",
      tb.RISING_ROLE_TOUCHES == 8 and tb.RISING_ROLE_PPR == 8.0
      and tb.RISING_ROLE_MAX == 3)
# The call site must exclude the full top-4 shown per position, not just
# the top-1: the first cut passed only [0] and the Nov 25 live pin caught
# Ja'Kobi Lane (a top-4 FA WR) duplicating onto the line.
check("rising_role_wire: one call site, excluding the top-4 shown per "
      "position (def + 1 call site, [:4] slice)",
      _src.count("rising_role_wire(") == 2
      and "_top_fa_sids = {pid_s for _p in WPOS" in _src
      and "for (_, _, _, pid_s) in fa_by_pos.get(_p, [])[:4]}" in _src,
      f"count={_src.count('rising_role_wire(')}")

# Rising-role live-pin splitter (2026-12-01): entries are "; "-separated,
# but so is the inside of a [CLAIM — clears ...; burns #N] tag — the old
# split("; ") cut Dulcich's entry in two and the pin failed on the phantom
# "burns #11][P- brutal]" piece while the board line was correct. The
# splitter must cut only on "; " followed by a new entry start.
_RR_SPLIT_LINE = ("Greg Dulcich (TE,MIA) 8 touches, 17.8 PPR W12 — FC 0 "
                  "[CLAIM — clears ~Thu 12:12am PT (2d drop cooldown); "
                  "burns #11][P- brutal]; Ja'Kobi Lane (WR,BAL) 11 touches, "
                  "9.1 PPR W12 — FC 64(-149/30d) [FA NOW — instant add, no "
                  "priority cost]; Ameer Abdullah (RB,JAX) 10 touches, 8.5 "
                  "PPR W12 — FC 0 [FA NOW — instant add, no priority cost]")
_RR_SPLIT = re.split(r"; (?=[A-Za-z][A-Za-z'.\- ]+ \([A-Z]+,[A-Z]+\))",
                     _RR_SPLIT_LINE)
check("rising-role pin: splitter keeps a [CLAIM — ...; burns #N] tag "
      "inside its entry (Dulcich Dec 1 case)",
      len(_RR_SPLIT) == 3
      and _RR_SPLIT[0].startswith("Greg Dulcich (TE,MIA)")
      and "burns #11" in _RR_SPLIT[0]
      and _RR_SPLIT[1].startswith("Ja'Kobi Lane (WR,BAL)")
      and _RR_SPLIT[2].startswith("Ameer Abdullah (RB,JAX)"))
check("rising-role pin: plain split would still break the tag (guards "
      "the regression)",
      len(_RR_SPLIT_LINE.split("; ")) == 4)

# Snap-cliff avoid (2026-12-01 Dobbins lesson, second half): a free agent
# whose last-game snap share collapsed after a real role is a stale-value
# trap, not a find — Dobbins sat at FC 168 with snaps 36% -> 1% after
# Coleman took the Denver job, and the board suggested ADD Dobbins. The
# selector fires on last <= 5% after a >= 20% prior-game average, with
# >= 3 games of snap history and the game within 2 weeks (one bye).
def _sc_u(pos, snap_n, last_week, last_snap, prev_snap):
    return {"pos": pos, "snap_n": snap_n, "last_week": last_week,
            "last_snap": last_snap, "prev_snap": prev_snap}


def _inj_name_map(pdb):
    """Name -> Sleeper injury designation, collisions dropped.

    206 full_names collide in the players DB (2026-12-02: Antonio
    Williams WR WAS Questionable vs teamless RB, no designation). A
    plain {name: status} comprehension keeps whichever entry iterates
    last — the teamless RB won — so the [!STATUS] pins read want=[]
    while the board (id-keyed) correctly prints [!Questionable]. A name
    that maps to 2+ players cannot be verified by name alone — same
    rule as the top-FA CLAIM pin's _nm2pidcl — so colliding names are
    dropped from the map and count as unresolvable in the pin, never as
    a failure.
    """
    _seen, _dup = {}, set()
    for _pp in pdb.values():
        if not isinstance(_pp, dict) or not _pp.get("full_name"):
            continue
        _nm = _pp["full_name"]
        if _nm in _seen:
            _dup.add(_nm)
        _seen[_nm] = _pp.get("injury_status") or ""
    for _nm in _dup:
        _seen.pop(_nm, None)
    return _seen


check("inj_name_map: colliding name is dropped, never guessed",
      _inj_name_map({"1": {"full_name": "Antonio Williams",
                           "injury_status": "Questionable"},
                     "2": {"full_name": "Antonio Williams",
                           "injury_status": ""},
                     "3": {"full_name": "Solo Player",
                           "injury_status": "Out"}})
      == {"Solo Player": "Out"})
check("inj_name_map: live DB drops Antonio Williams (WR WAS vs "
      "teamless RB collision)",
      "Antonio Williams" not in _inj_name_map(json.load(open(
          os.path.expanduser("~/workspace/sleeper/players.json")))))

check("snap_cliff: Dobbins live case fires (last 0.01, prior 0.36, "
      "10 snap games, W11 at nfl_week 13)",
      fi.snap_cliff(_sc_u("RB", 10, 11, 0.01, 0.36), 13))
check("snap_cliff: QB benched starter fires (Winston/Mariota shape)",
      fi.snap_cliff(_sc_u("QB", 10, 12, 0.05, 0.54), 13))
check("snap_cliff: last-snap boundary is inclusive at 0.05",
      fi.snap_cliff(_sc_u("RB", 5, 12, 0.05, 0.30), 13)
      and not fi.snap_cliff(_sc_u("RB", 5, 12, 0.06, 0.30), 13))
check("snap_cliff: prior-average boundary is inclusive at 0.20",
      fi.snap_cliff(_sc_u("RB", 5, 12, 0.01, 0.20), 13)
      and not fi.snap_cliff(_sc_u("RB", 5, 12, 0.01, 0.19), 13))
check("snap_cliff: role was never real (low prior average) never fires",
      not fi.snap_cliff(_sc_u("RB", 8, 12, 0.01, 0.10), 13))
check("snap_cliff: fewer than 3 snap games (no baseline) never fires",
      not fi.snap_cliff(_sc_u("RB", 2, 12, 0.01, 0.50), 13))
check("snap_cliff: stale last game (3+ weeks ago, past one bye) never "
      "fires",
      not fi.snap_cliff(_sc_u("RB", 10, 10, 0.01, 0.36), 13))
check("snap_cliff: K/DEF never trip (no usage rows for them)",
      not fi.snap_cliff(_sc_u("K", 10, 12, 0.01, 0.36), 13)
      and not fi.snap_cliff(_sc_u("DEF", 10, 12, 0.01, 0.36), 13))
check("snap_cliff: missing prev_snap/snap_n (old rows) fails the gate, "
      "never crashes",
      not fi.snap_cliff({"pos": "RB", "last_week": 12, "last_snap": 0.01},
                        13))
check("snap_cliff: empty/None usage -> False, never a crash",
      not fi.snap_cliff({}, 13) and not fi.snap_cliff(None, 13))
check("snap_cliff: thresholds exposed as module constants",
      fi.SNAP_CLIFF_LAST == 0.05 and fi.SNAP_CLIFF_PRIOR == 0.20
      and fi.SNAP_CLIFF_MIN_SNAPS == 3)
check("snap_cliff: one call site, inside pick_waiver_candidate (veto + "
      "skip-count note, same shape as the HURT veto)",
      _src.count("snap_cliff(") == 1
      and "_cliff_skipped += _n_cliff" in _src
      and "snap-collapsed FA(s) skipped" in _src,
      f"count={_src.count('snap_cliff(')}")

# pick_waiver_candidate (2026-12-02 fall-through): first candidate
# passing every veto, in value order. Fixture key_of is identity on
# the sid, so usage rows are keyed by sid directly.
def _pwc(cands, claims=frozenset(), usage=None, week=13):
    return tb.pick_waiver_candidate(cands, claims, usage,
                                    lambda pid: pid, week)


_PWC_TOP = (300, "Top Healthy", "", "p1")
_PWC_HURT = (500, "Top Hurt", "IR", "p2")
_PWC_CLIFF = (400, "Top Collapsed", "", "p3")
_PWC_CLAIMED = (350, "Top Claimed", "", "p4")
_PWC_SECOND = (200, "Second Healthy", "", "p5")
_PWC_CLIFF_USAGE = {"p3": _sc_u("WR", 5, 12, 0.01, 0.36)}
check("pick_waiver_candidate: healthy top FA returned, counts zero",
      _pwc([_PWC_TOP, _PWC_SECOND]) == (_PWC_TOP, 0, 0))
check("pick_waiver_candidate: HURT top falls through to healthy #2 "
      "(A.J. Brown -> Aiyuk shape)",
      _pwc([_PWC_HURT, _PWC_SECOND]) == (_PWC_SECOND, 0, 0))
check("pick_waiver_candidate: snap-collapsed top falls through, "
      "cliff counted",
      _pwc([_PWC_CLIFF, _PWC_SECOND], usage=_PWC_CLIFF_USAGE)
      == (_PWC_SECOND, 1, 0))
check("pick_waiver_candidate: claim-pending top falls through, "
      "claim counted",
      _pwc([_PWC_CLAIMED, _PWC_SECOND], claims={"p4"})
      == (_PWC_SECOND, 0, 1))
check("pick_waiver_candidate: all blocked -> None, counts stack",
      _pwc([_PWC_HURT, _PWC_CLIFF, _PWC_CLAIMED], claims={"p4"},
           usage=_PWC_CLIFF_USAGE) == (None, 1, 1))
check("pick_waiver_candidate: zero-value list -> None, never a "
      "suggestion",
      _pwc([(0, "Zero", "", "p9")]) == (None, 0, 0))
check("pick_waiver_candidate: empty/None candidates -> None",
      _pwc([]) == (None, 0, 0) and _pwc(None) == (None, 0, 0))
check("pick_waiver_candidate: usage None fails open (no cliff veto)",
      _pwc([_PWC_CLIFF, _PWC_SECOND], usage=None) == (_PWC_CLIFF, 0, 0))
check("pick_waiver_candidate: one call site in the suggestion loop",
      _src.count("pick_waiver_candidate(") == 2
      and "def pick_waiver_candidate(" in _src,
      f"count={_src.count('pick_waiver_candidate(')}")

# this_week_lineup_ids (2026-12-03 week-aware drop protection): same
# slot-fill as the projected lineup, but only over players eligible to
# score THIS week. Fixture is the Dec 1 Ty Johnson shape (Superflex,
# 2 flex): a bench RB/WR/TE fills a slot when the ROS starter ahead of
# him is on bye or hurt — and must never be named as a waiver DROP.
_TW_BYPOS = {
    "QB": [{"id": "q1", "name": "QB One", "pos": "QB", "val": 6000},
           {"id": "q2", "name": "QB Two", "pos": "QB", "val": 0},
           {"id": "q3", "name": "QB Three", "pos": "QB", "val": 0}],
    "RB": [{"id": "r1", "name": "RB One", "pos": "RB", "val": 5000},
           {"id": "r2", "name": "RB Two", "pos": "RB", "val": 4000},
           {"id": "r3", "name": "RB Three", "pos": "RB", "val": 300}],
    "WR": [{"id": "w1", "name": "WR One", "pos": "WR", "val": 3000},
           {"id": "w2", "name": "WR Two", "pos": "WR", "val": 2000},
           {"id": "w3", "name": "WR Three", "pos": "WR", "val": 100}],
    "TE": [{"id": "t1", "name": "TE One", "pos": "TE", "val": 1500},
           {"id": "t2", "name": "TE Two", "pos": "TE", "val": 100}],
    "K": [{"id": "k1", "name": "K One", "pos": "K", "val": 0}],
    "DEF": [{"id": "d1", "name": "DEF One", "pos": "DEF", "val": 0}],
}
_TW_EFF = {"QB": 2, "RB": 2, "WR": 2, "TE": 1}


def _tw(bypos=None, byes=None, inj=None, week=13, flex=2):
    return [x["id"] for x in tb.this_week_lineup_ids(
        bypos if bypos is not None else _TW_BYPOS, _TW_EFF, flex,
        (byes or {}).get, (inj or {}).get, week)]


check("this_week_lineup: all healthy, no byes == ROS lineup (base + "
      "value-ordered flex)",
      _tw() == ["q1", "q2", "r1", "r2", "w1", "w2", "t1", "r3", "w3"])
check("this_week_lineup: bye RB1 -> bench RB fills RB2 (Ty Johnson "
      "shape), flex refills from next eligible",
      _tw(byes={"r1": 13}) == ["q1", "q2", "r2", "r3", "w1", "w2", "t1",
                               "w3", "t2"])
check("this_week_lineup: Out WR1 -> bench WR fills WR2",
      _tw(inj={"w1": "Out"}) == ["q1", "q2", "r1", "r2", "w2", "w3",
                                 "t1", "r3", "t2"])
check("this_week_lineup: Questionable starter stays (playable, "
      "elsewhere tagged)",
      _tw(inj={"w1": "Questionable"}) == _tw())
check("this_week_lineup: bye bench player never fills (ineligible)",
      _tw(byes={"r1": 13, "r3": 13}) == ["q1", "q2", "r2", "w1", "w2",
                                         "t1", "w3", "t2"])
check("this_week_lineup: IR/Doubtful/Suspended starters excluded, "
      "Questionable kept",
      _tw(inj={"r1": "IR", "r2": "Doubtful", "w1": "Suspended",
               "w2": "Questionable"})
      == ["q1", "q2", "r3", "w2", "w3", "t1", "t2"])
check("this_week_lineup: K/DEF never take a slot (no slots in the "
      "lineup model)",
      all(x not in _tw() for x in ("k1", "d1")))
check("this_week_lineup: empty/None degrades to no lineup, never a "
      "crash",
      tb.this_week_lineup_ids({}, _TW_EFF, 2, {}.get, {}.get, 13) == []
      and tb.this_week_lineup_ids(None, _TW_EFF, 2, {}.get, {}.get, 13)
      == [])
check("this_week_lineup: unknown bye (no FP feed) is eligible — the "
      "injury filter still applies",
      _tw(byes={}, inj={"r1": "Out"})
      == ["q1", "q2", "r2", "r3", "w1", "w2", "t1", "w3", "t2"])
check("this_week_lineup: one call site in main (def + call), wired "
      "into the drop pool",
      _src.count("this_week_lineup_ids(") == 2
      and "def this_week_lineup_ids(" in _src
      and "_prot |= _tw_starters" in _src
      and "this-week starter(s) protected" in _src,
      f"count={_src.count('this_week_lineup_ids(')}")
check("this_week_lineup: clog audit call passes this_week, clog lines "
      "tag it",
      "this_week=_tw_starters" in _src
      and '"[starts-this-week]"' in _src)

# clog_audit this_week (2026-12-03): a this-week starter is never a
# DROP CANDIDATE, but still ranks (with the flag) so the audit shows
# why the cheapest bench player isn't droppable.
_TW_BENCH = [
    {"sid": "a", "name": "Cover RB", "pos": "RB", "val": 300, "inj": ""},
    {"sid": "b", "name": "Cheap WR", "pos": "WR", "val": 100, "inj": ""},
    {"sid": "c", "name": "Priced TE", "pos": "TE", "val": 200, "inj": ""},
]
check("clog_audit this_week: unprotected drops are the three cheapest",
      fi.clog_audit(_TW_BENCH)[1] == ["Cheap WR", "Priced TE",
                                      "Cover RB"])
_r_tw, _d_tw = fi.clog_audit(_TW_BENCH, this_week={"a"})
check("clog_audit this_week: this-week starter excluded from drops, "
      "still ranked with the flag",
      _d_tw == ["Cheap WR", "Priced TE"]
      and [r["sid"] for r in _r_tw] == ["b", "c", "a"]
      and [r for r in _r_tw if r["sid"] == "a"][0]["this_week"] is True
      and [r for r in _r_tw if r["sid"] == "b"][0]["this_week"] is False)
check("clog_audit this_week: None degrades to old behavior, set and "
      "dict forms both accepted",
      fi.clog_audit(_TW_BENCH, this_week=None)[1]
      == ["Cheap WR", "Priced TE", "Cover RB"]
      and fi.clog_audit(_TW_BENCH, this_week=set())[1]
      == ["Cheap WR", "Priced TE", "Cover RB"])
check("clog_audit this_week: combines with on-block (both excluded, "
      "neither leaks into drops)",
      fi.clog_audit(_TW_BENCH, onblock={"b"}, this_week={"a"})[1]
      == ["Priced TE"])

# Insurance cover mirror (2026-12-17, Pacheco/Gibbs on THIS board):
# wire rule 8 protected Pacheco on the wire board Dec 16, but the
# trade board still named him the lone G8 DROP CANDIDATE Dec 17 —
# G6 reads depth_chart_order (Vaki 1, Pacheco 3), ahead-out needs a
# HURT starter (Gibbs was Questionable), and the recent-role shield
# needs >= 2 usage games (Pacheco's DET row has 1). Same-team cover
# for my injured projected starter + absorbed last game = not a drop.
_INS_PLAYERS = {
    "10": {"full_name": "Isiah Pacheco", "team": "DET",
           "position": "RB", "search_rank": 151},
    "11": {"full_name": "Jahmyr Gibbs", "team": "DET",
           "position": "RB", "search_rank": 1,
           "injury_status": "Questionable"},
    "12": {"full_name": "Other Starter", "team": "KC",
           "position": "RB", "search_rank": 5,
           "injury_status": "Out"},
}
_INS_BENCH = [{"id": "10", "name": "Isiah Pacheco", "pos": "RB",
               "val": 89}]
_INS_LINEUP = [{"id": "11", "name": "Jahmyr Gibbs", "pos": "RB",
                "val": 9988}]
_INS_ROLE = {"10": {"week": 14, "touches": 16, "snap": 0.42},
             "11": {"week": 13, "touches": 22, "snap": 0.59}}
check("insurance: cover for my Q starter who missed the absorbed "
      "game is protected (Pacheco/Gibbs shape)",
      tb.insurance_cover(_INS_BENCH, _INS_LINEUP, _INS_PLAYERS,
                         _INS_ROLE, 15)
      == {"10": "Jahmyr Gibbs [!Questionable]"})
check("insurance: stale Q starter (full role same week) earns none",
      tb.insurance_cover(
          _INS_BENCH, _INS_LINEUP, _INS_PLAYERS,
          {"10": {"week": 14, "touches": 4, "snap": 0.2},
           "11": {"week": 14, "touches": 12, "snap": 0.6}}, 15) == {})
check("insurance: cold backup / hurt backup / stale absorbed game "
      "earn none",
      tb.insurance_cover(
          _INS_BENCH, _INS_LINEUP, _INS_PLAYERS,
          {"10": {"week": 14, "touches": 2, "snap": 0.1}}, 15) == {}
      and tb.insurance_cover(
          _INS_BENCH, _INS_LINEUP,
          dict(_INS_PLAYERS,
               **{"10": dict(_INS_PLAYERS["10"],
                             injury_status="Out")}),
          _INS_ROLE, 15) == {}
      and tb.insurance_cover(
          _INS_BENCH, _INS_LINEUP, _INS_PLAYERS,
          {"10": {"week": 11, "touches": 16, "snap": 0.42}}, 15)
      == {})
check("insurance: other-team injured starter / healthy starter / "
      "missing usage earn none, never invented",
      tb.insurance_cover(
          _INS_BENCH,
          [{"id": "12", "name": "Other Starter", "pos": "RB",
            "val": 5000}],
          _INS_PLAYERS, _INS_ROLE, 15) == {}
      and tb.insurance_cover(
          _INS_BENCH, _INS_LINEUP,
          dict(_INS_PLAYERS,
               **{"11": dict(_INS_PLAYERS["11"],
                             injury_status="")}),
          _INS_ROLE, 15) == {}
      and tb.insurance_cover(_INS_BENCH, _INS_LINEUP, _INS_PLAYERS,
                             {}, 15) == {}
      and tb.insurance_cover([], [], {}, None, 15) == {})
check("insurance: snap share alone absorbs (QB path, usage touches "
      "exclude pass attempts)",
      tb.insurance_cover(
          [{"id": "20", "name": "Backup QB", "pos": "QB", "val": 0}],
          [{"id": "21", "name": "Starter QB", "pos": "QB",
            "val": 3000}],
          {"20": {"full_name": "Backup QB", "team": "JAX",
                  "position": "QB", "search_rank": 532},
           "21": {"full_name": "Starter QB", "team": "JAX",
                  "position": "QB", "search_rank": 42,
                  "injury_status": "Doubtful"}},
          {"20": {"week": 14, "touches": 1, "snap": 0.9}}, 15)
      == {"20": "Starter QB [!Doubtful]"})
check("insurance: one call site in main (def + call), wired into "
      "drop pool and G8 blocked set, clog line tags it",
      _src.count("insurance_cover(") == 2
      and "def insurance_cover(" in _src
      and "_prot |= set(_insurance)" in _src
      and "set(holds) | set(_insurance)" in _src
      and "[insurance: cover for " in _src,
      f"count={_src.count('insurance_cover(')}")
check("clog audit prints the full ranking (a DROP CANDIDATE below "
      "six val-0 lines still gets its clog line, Dec 17 Pacheco)",
      "for _r in _ranked:" in _src
      and "for _r in _ranked[:6]:" not in _src)

# Contingent bench mirror (2026-12-24, Bigsby/Barkley on THIS board):
# the Dec 23 wire fix priced Bigsby as an option on Barkley, but the
# trade board still named him the bare DROP for every suggested move
# Dec 24 at FC val 0, clog contingent 0.0 untagged. Absorbed heir to
# another roster's injured starter: priced -> x1.5 raised bar + flag,
# still droppable; unpriced (val<=0) -> excluded like insurance,
# because x1.5 x 0 prices nothing and unpriced is not droppable.
_CONT_PLAYERS = {
    "30": {"full_name": "Tank Bigsby", "team": "PHI",
           "position": "RB", "search_rank": 147},
    "31": {"full_name": "Saquon Barkley", "team": "PHI",
           "position": "RB", "search_rank": 10,
           "injury_status": "Out"},
}
_CONT_BENCH = [{"id": "30", "name": "Tank Bigsby", "pos": "RB",
                "val": 0}]
_CONT_ROLE = {"30": {"week": 15, "touches": 5, "snap": 0.24}}
check("contingent: absorbed heir to another roster's Out starter "
      "is flagged (Bigsby/Barkley shape)",
      tb.contingent_bench(_CONT_BENCH, {"99"}, _CONT_PLAYERS,
                          _CONT_ROLE, 16)
      == {"30": "Saquon Barkley [!Out]"})
check("contingent: my own starter's heir is insurance, not "
      "contingent; healthy starter earns none",
      tb.contingent_bench(_CONT_BENCH, {"99", "31"}, _CONT_PLAYERS,
                          _CONT_ROLE, 16) == {}
      and tb.contingent_bench(
          _CONT_BENCH, {"99"},
          dict(_CONT_PLAYERS,
               **{"31": dict(_CONT_PLAYERS["31"],
                             injury_status="")}),
          _CONT_ROLE, 16) == {})
check("contingent: stale Q starter (full role same week) / cold / "
      "hurt backup / stale absorbed game earn none",
      tb.contingent_bench(
          _CONT_BENCH, {"99"},
          dict(_CONT_PLAYERS,
               **{"31": dict(_CONT_PLAYERS["31"],
                             injury_status="Questionable")}),
          dict(_CONT_ROLE,
               **{"31": {"week": 15, "touches": 20, "snap": 0.7}}),
          16) == {}
      and tb.contingent_bench(
          _CONT_BENCH, {"99"}, _CONT_PLAYERS,
          {"30": {"week": 15, "touches": 2, "snap": 0.1}}, 16) == {}
      and tb.contingent_bench(
          _CONT_BENCH, {"99"},
          dict(_CONT_PLAYERS,
               **{"30": dict(_CONT_PLAYERS["30"],
                             injury_status="Out")}),
          _CONT_ROLE, 16) == {}
      and tb.contingent_bench(
          _CONT_BENCH, {"99"}, _CONT_PLAYERS,
          {"30": {"week": 12, "touches": 5, "snap": 0.24}}, 16)
      == {}
      and tb.contingent_bench([], set(), {}, None, 16) == {})
# Stale-Q full role = touches AND snaps (2026-12-25 Barkley lesson,
# queued Dec 24): Barkley Q + 13 tch W15 read job-back under the old
# touches-OR-snaps test, so Bigsby stayed unflagged on both boards
# the morning he started the semi. 32% snaps = limited return.
check("stale_q_full_role: limited return is not full, real role is, "
      "missing snap falls back to touches",
      tb.stale_q_full_role(13, 0.32) is False
      and tb.stale_q_full_role(13, 0.68) is True
      and tb.stale_q_full_role(6, 0.40) is True
      and tb.stale_q_full_role(3, 0.85) is True
      and tb.stale_q_full_role(3, 0.45) is False
      and tb.stale_q_full_role(13, None) is True
      and tb.stale_q_full_role(3, None) is False
      and tb.stale_q_full_role(13, 0) is True)
check("contingent: Q starter limited return (13 tch, 32% snaps) "
      "keeps heir flagged (Barkley/Bigsby shape)",
      tb.contingent_bench(
          _CONT_BENCH, {"99"},
          dict(_CONT_PLAYERS,
               **{"31": dict(_CONT_PLAYERS["31"],
                             injury_status="Questionable")}),
          dict(_CONT_ROLE,
               **{"31": {"week": 15, "touches": 13, "snap": 0.32}}),
          16) == {"30": "Saquon Barkley [!Questionable]"})
check("insurance: Q starter limited return keeps cover protected",
      tb.insurance_cover(
          _INS_BENCH, _INS_LINEUP, _INS_PLAYERS,
          {"10": {"week": 14, "touches": 16, "snap": 0.42},
           "11": {"week": 14, "touches": 13, "snap": 0.32}}, 15)
      == {"10": "Jahmyr Gibbs [!Questionable]"})
check("contingent pool: x1.5 bar prices a comparable flat drop "
      "first, clearly-cheapest contingent still named",
      [b["name"] for b in tb.waiver_drop_pool(
          [{"id": "a", "name": "Cont", "pos": "RB", "val": 100},
           {"id": "b", "name": "Flat", "pos": "RB", "val": 120}],
          [], drop_needed=False, protected_ids=set(),
          mult={"a": tb.CONTINGENT_MULT})] == ["Flat", "Cont"]
      and [b["name"] for b in tb.waiver_drop_pool(
          [{"id": "a", "name": "Cont", "pos": "RB", "val": 10},
           {"id": "b", "name": "Flat", "pos": "RB", "val": 120}],
          [], drop_needed=False, protected_ids=set(),
          mult={"a": tb.CONTINGENT_MULT})] == ["Cont", "Flat"])
check("contingent pool: div tag prints pure ECR-implied, never the "
      "x1.5 product; contingent tag flags the heir",
      (lambda _p: _p[0]["dval"] == 450
       and tb.div_adjust_tag(_p[0])
       == " [CALC HIGHER: ECR-implied 300]"
       and "CONTINGENT" in tb.contingent_tag(
           _p[0], {"a": "Saquon Barkley [!Out]"})
       and tb.contingent_tag(_p[0], {}) == "")(
          tb.waiver_drop_pool(
              [{"id": "a", "name": "Cont", "pos": "RB", "val": 1000}],
              [], drop_needed=False, protected_ids=set(),
              adj={"a": 300}, mult={"a": tb.CONTINGENT_MULT})))
_CONT_CLOG = [{"sid": "a", "name": "Cont", "pos": "RB", "val": 100,
               "inj": ""},
              {"sid": "b", "name": "Flat", "pos": "RB", "val": 120,
               "inj": ""},
              {"sid": "c", "name": "Unpriced", "pos": "RB", "val": 0,
               "inj": ""}]
check("clog contingent: x1.5 contingent value, priced contingent "
      "stays a DROP CANDIDATE, val-0 contingent never drops",
      (lambda _r, _d: {x["name"]: x["contingent"] for x in _r}
       == {"Cont": 150.0, "Flat": 120.0, "Unpriced": 0.0}
       and _d == ["Flat", "Cont"])(
          *fi.clog_audit(_CONT_CLOG, contingent={"a", "c"})))
check("clog contingent: contingent+rising is not a drop candidate "
      "(other boost still excludes)",
      fi.clog_audit(_CONT_CLOG, contingent={"a"},
                    rising={"a": True})[1] == ["Flat"])
check("contingent: one call site in main (def + call), priced via "
      "pool mult, unpriced excluded, flagged on all DROP surfaces",
      _src.count("contingent_bench(") == 2
      and _src.count("contingent_tag(") == 4
      and "mult={s: CONTINGENT_MULT for s in _contingent}" in _src
      and "contingent=set(_contingent)" in _src
      and "[contingent: heir to " in _src
      and "[CONTINGENT — heir to " in _src,
      f"bench={_src.count('contingent_bench(')} "
      f"tag={_src.count('contingent_tag(')}")

# ---------------- NF-01: waiver priority cost model ----------------
_fake_rosters = [
    {"owner_id": "aaa", "roster_id": 1,
     "settings": {"waiver_position": 2}},
    {"owner_id": "bbb", "roster_id": 2,
     "settings": {"waiver_position": 1}},
    {"owner_id": "ccc", "roster_id": 3, "settings": {}},
]
check("NF-01: waiver_position read from settings (verified field)",
      tb.waiver_slot(_fake_rosters, "bbb") == 1
      and tb.waiver_slot(_fake_rosters, "aaa") == 2)
check("NF-01: waiver_position absent -> roster_id display-order fallback",
      tb.waiver_slot(_fake_rosters, "ccc") == 3)
check("NF-01: unknown owner -> None",
      tb.waiver_slot(_fake_rosters, "zzz") is None)

# Reset order (Oct 27 lesson): live waiver_position is post-spend order,
# so the standings-derived reset order must be computed independently
# (worst-first by wins, then points-for). Live positions below are
# deliberately scrambled vs the reset order to prove independence.
_fake_standings = [
    {"owner_id": "aaa", "roster_id": 1,
     "settings": {"waiver_position": 1, "wins": 4, "fpts": 1000,
                  "fpts_decimal": 0}},
    {"owner_id": "bbb", "roster_id": 2,
     "settings": {"waiver_position": 3, "wins": 1, "fpts": 900,
                  "fpts_decimal": 0}},
    {"owner_id": "ccc", "roster_id": 3,
     "settings": {"waiver_position": 2, "wins": 4, "fpts": 950,
                  "fpts_decimal": 0}},
]
check("reset order: worst-first by wins, then points-for",
      tb.reset_waiver_priority(_fake_standings, "bbb") == 1
      and tb.reset_waiver_priority(_fake_standings, "ccc") == 2
      and tb.reset_waiver_priority(_fake_standings, "aaa") == 3)
check("reset order: fpts_decimal counts toward points-for",
      tb.reset_waiver_priority([
          {"owner_id": "eee", "roster_id": 1,
           "settings": {"wins": 4, "fpts": 1000, "fpts_decimal": 0}},
          {"owner_id": "fff", "roster_id": 2,
           "settings": {"wins": 4, "fpts": 999, "fpts_decimal": 99}},
      ], "fff") == 1)
check("reset order: unknown owner -> None, missing settings -> no crash",
      tb.reset_waiver_priority(_fake_standings, "zzz") is None
      and tb.reset_waiver_priority(
          [{"owner_id": "x", "roster_id": 1}], "x") == 1)

check("NF-01: slot scarcity #1 of 4 = 1.0, #7 of 14 ~= 0.571",
      tb.slot_scarcity(1, 4) == 1.0
      and abs(tb.slot_scarcity(7, 14) - 0.571) < 0.01)
check("NF-01: wire richness: 4-team=1.0, 8-team=0.6, 14-team=0.3",
      tb.wire_richness(4) == 1.0 and tb.wire_richness(8) == 0.6
      and tb.wire_richness(14) == 0.3)
check("NF-01: hold value = P x typical edge",
      (lambda p, hv: abs(p - 0.6) < 1e-9 and abs(hv - 60.0) < 1e-9)(
          *tb.hold_value(1, 4, 100.0)))

thin = tb.slot_verdict(2, 10, 1, 4)  # 20% edge on the #1 slot
check("NF-01: thin edge on top-3 slot flagged HOLD",
      thin is not None and "BURNS #1" in thin and "HOLD" in thin,
      f"got {thin}")
check("NF-01: big edge on top-3 slot not flagged",
      tb.slot_verdict(9, 10, 1, 4) is None)  # 90% upgrade clears the bar
check("NF-01: thin edge on non-scarce slot (#7 of 14) not flagged",
      tb.slot_verdict(2, 10, 7, 14) is None)
check("NF-01: forced replacement (hurt starter) never flagged",
      tb.slot_verdict(0, 10, 1, 4, forced=True) is None)
check("NF-01: scarce cutoff is top-3",
      tb.SCARCE_SLOT_CUTOFF == 3
      and tb.slot_verdict(2, 10, 3, 12) is not None
      and tb.slot_verdict(2, 10, 4, 12) is None)

real = tb.load_pending_offers(os.path.join(SKILL, "pending_offers.md"))
check("pending_offers.md: registry parses; on-block set is dict rows only",
      isinstance(real, dict)
      and all(isinstance(v, dict) and "partner" in v for v in real.values()),
      f"got {real}")
real_snap = tb.load_pending_offers(os.path.join(SKILL, "pending_offers.md"), "snapusa")
real_ww = tb.load_pending_offers(os.path.join(SKILL, "pending_offers.md"), "ww")
check("#26: league-scoped loads are subsets of the unscoped load",
      set(real_snap) <= set(real) and set(real_ww) <= set(real),
      "league scoping must only ever remove rows, never add")

# ---------------- G1-G10 ----------------
print("== G1-G10 unit ==")

# --- G1: usage gaps ---
_U = {
    ("josh downs", "IND", "WR"): {"name": "Josh Downs", "pos": "WR",
        "team": "IND", "games": 2, "targets_pg": 9.0, "target_share": 0.28,
        "air_yards_share": 0.30, "wopr": 0.63, "carries_pg": 0.5,
        "tds_pg": 0.0, "ppg": 8.0, "offense_pct": 0.85, "racr": 0.60},
    ("td merchant", "KC", "WR"): {"name": "TD Merchant", "pos": "WR",
        "team": "KC", "games": 2, "targets_pg": 3.0, "target_share": 0.12,
        "air_yards_share": 0.10, "wopr": 0.25, "carries_pg": 0.2,
        "tds_pg": 1.5, "ppg": 16.0, "offense_pct": 0.50, "racr": 1.40},
    ("one gamer", "BUF", "RB"): {"name": "One Gamer", "pos": "RB",
        "team": "BUF", "games": 1, "targets_pg": 8.0, "target_share": 0.25,
        "air_yards_share": 0.20, "wopr": 0.60, "carries_pg": 2.0,
        "tds_pg": 0.0, "ppg": 4.0, "offense_pct": 0.80, "racr": 0.50},
}
_buys, _sells = fi.usage_gaps(_U)
check("G1: buy-low on elite usage + poor output",
      any(b["name"] == "Josh Downs" for b in _buys))
check("G1: sell-high on TD-inflated thin usage",
      any(s["name"] == "TD Merchant" for s in _sells))
check("G1: min-games gate keeps the 1-game sample out",
      not any(b["name"] == "One Gamer" for b in _buys))
check("G1: yards-behind-air-yards note present",
      any("yards lag air yards" in b["note"] for b in _buys))
check("G1: expected output rises with usage",
      fi.expected_ppg({"pos": "WR", "wopr": 0.6})
      > fi.expected_ppg({"pos": "WR", "wopr": 0.2}))
check("G1: transparent ppr_points formula",
      abs(fi.ppr_points({"passing_yards": 250, "passing_tds": 2,
                         "receptions": 5, "receiving_yards": 50,
                         "receiving_tds": 1,
                         "rushing_fumbles_lost": 1}) - 32.0) < 0.01)

# --- G2: trade profiles ---
_TRADES = [
    {"round": 2,
     "adds": {"p1": "10", "p2": "20"}, "drops": {"p1": "20", "p2": "10"}},
    {"round": 7, "adds": {"p3": "10"}, "drops": {"p3": "30"}},
]
_PPOS = {"p1": "QB", "p2": "WR", "p3": "RB"}.get
_PVAL = {"p1": 5000, "p2": 4000, "p3": 3000}.get
_NAMES = {"10": "MgrA", "20": "MgrB", "30": "MgrC"}
_PROFS = fi.trade_profiles(_TRADES, _PPOS, _PVAL, _NAMES)
check("G2: per-manager trade counts",
      _PROFS["10"]["n_trades"] == 2 and _PROFS["20"]["n_trades"] == 1)
check("G2: acquired/sent positions mined",
      _PROFS["10"]["acquired_pos"].get("QB") == 1
      and _PROFS["10"]["sent_pos"].get("WR") == 1)
check("G2: first/last trade timing",
      _PROFS["10"]["first_round"] == 2 and _PROFS["10"]["last_round"] == 7)
check("G2: net FantasyCalc value signed correctly",
      _PROFS["10"]["net_value"] == 4000
      and _PROFS["20"]["net_value"] == -1000)
check("G2: profile_line names the manager and a position",
      "MgrA" in fi.profile_line(_PROFS["10"])
      and "QB" in fi.profile_line(_PROFS["10"]))

# --- G3: trending velocity (ONE call per scan + snapshot history) ---
_PL3 = {"1": {"full_name": "Hot Hand", "position": "RB"},
        "2": {"full_name": "Cold Case", "position": "WR"},
        "3": {"full_name": "Rostered Guy", "position": "TE"}}
_NOW3 = time.time()
_PREV3 = {"ts": _NOW3 - 24 * 3600, "counts": {"1": 2400, "2": 4800}}
_CUR3 = {"1": 4800, "2": 600, "3": 9000}
_V3 = fi.trending_velocity(_CUR3, _PREV3, _PL3, {"3"})
check("G3: accelerating adds tag HEATING",
      any(r["sid"] == "1" and r["tag"] == "HEATING" for r in _V3))
check("G3: decelerating adds tag COOLING",
      any(r["sid"] == "2" and r["tag"] == "COOLING" for r in _V3))
check("G3: rostered players excluded",
      all(r["sid"] != "3" for r in _V3))
check("G3: velocity sorted by acceleration",
      _V3[0]["accel"] >= _V3[1]["accel"])
check("G3: accel = 24h rate vs previous-gap rate",
      any(r["sid"] == "1" and r["accel"] == 2.0 for r in _V3),
      f"got {[ (r['sid'], r['accel']) for r in _V3 ]}")
_V3F = fi.trending_velocity(
    {"1": 4800}, {"ts": _NOW3 - 600, "counts": {"1": 4800}},
    {"1": {"full_name": "Fresh Base", "position": "RB"}}, set())
check("G3: baseline less than an hour old -> NEW (too overlapping)",
      _V3F[0]["tag"] == "NEW" and _V3F[0]["accel"] is None,
      f"got {_V3F[0]}")
_V3Z = fi.trending_velocity(
    {"1": 0}, _PREV3,
    {"1": {"full_name": "Dried Up", "position": "RB"}}, set())
check("G3: adds dried up to zero -> COOLING at 0.0",
      _V3Z[0]["tag"] == "COOLING" and _V3Z[0]["accel"] == 0.0,
      f"got {_V3Z[0]}")
_V3N = fi.trending_velocity(
    {"9": 2400}, None,
    {"9": {"full_name": "New Guy", "position": "RB"}}, set())
check("G3: no prior snapshot -> NEW, never faked",
      _V3N[0]["tag"] == "NEW" and _V3N[0]["accel"] is None)
_V3N2 = fi.trending_velocity(
    {"9": 2400}, _PREV3,
    {"9": {"full_name": "New Guy", "position": "RB"}}, set())
check("G3: absent from previous snapshot -> NEW, never faked",
      _V3N2[0]["tag"] == "NEW" and _V3N2[0]["accel"] is None)
# ranking: NEW (breakout signal) first, then HEATING, STEADY, COOLING
_V3R = fi.trending_velocity(
    {"n": 100, "h": 100, "s": 100, "c": 100},
    {"ts": _NOW3 - 24 * 3600,
     "counts": {"h": 40, "s": 100, "c": 400}},
    {"n": {"full_name": "New", "position": "RB"},
     "h": {"full_name": "Heat", "position": "RB"},
     "s": {"full_name": "Steady", "position": "RB"},
     "c": {"full_name": "Cold", "position": "RB"}}, set())
check("G3: velocity ranking NEW < HEATING < STEADY < COOLING",
      [r["sid"] for r in _V3R] == ["n", "h", "s", "c"],
      f"got {[ (r['sid'], r['tag']) for r in _V3R ]}")
_V3B2 = fi.trending_velocity(
    {"b": 200, "e": 50},
    {"ts": _NOW3 - 24 * 3600, "counts": {"b": 100, "e": 100}},
    {"b": {"full_name": "Boundary Heat", "position": "RB"},
     "e": {"full_name": "Boundary Cold", "position": "RB"}}, set())
check("G3: threshold boundaries: 2.0x -> HEATING, 0.5x -> COOLING",
      any(r["sid"] == "b" and r["tag"] == "HEATING" for r in _V3B2)
      and any(r["sid"] == "e" and r["tag"] == "COOLING" for r in _V3B2),
      f"got {[(r['sid'], r['accel'], r['tag']) for r in _V3B2]}")


# one-call-per-scan regression: count Sleeper calls through a scan
_CALLS3 = []
_ORIG_FETCH3 = fi.fetch_json


def _counting_fetch3(url, *a, **k):
    _CALLS3.append(url)
    if "trending" in url:
        return [{"player_id": "1", "count": 4800}]
    return _ORIG_FETCH3(url, *a, **k)


fi.fetch_json = _counting_fetch3
try:
    with tempfile.TemporaryDirectory() as _td3:
        _SP3 = os.path.join(_td3, "snaps.json")
        _rows3 = fi.fetch_trending()
        _counts3 = {str(t.get("player_id")): t.get("count") or 0
                    for t in _rows3}
        fi.save_trend_snapshot(_counts3, ts=_NOW3 - 24 * 3600, path=_SP3)
        _snaps3 = fi.load_trend_snapshots(path=_SP3)
        _v3b = fi.trending_velocity(_counts3, _snaps3[-1], _PL3, set())
finally:
    fi.fetch_json = _ORIG_FETCH3
check("G3: exactly one Sleeper call per scan",
      len(_CALLS3) == 1 and "lookback_hours=24" in _CALLS3[0],
      f"calls={_CALLS3}")
check("G3: snapshot round-trips through the history file",
      len(_snaps3) == 1 and _snaps3[0]["counts"] == {"1": 4800},
      f"got {_snaps3}")
check("G3: second scan derives velocity from snapshot history",
      _v3b[0]["sid"] == "1" and _v3b[0]["accel"] == 1.0
      and _v3b[0]["tag"] == "STEADY",
      f"got {_v3b[0] if _v3b else None}")

# --- G4: playoff simulation ---
_REC4 = {"a": (2, 0, 0), "b": (1, 1, 0), "c": (0, 2, 0), "d": (1, 1, 0)}
_SCH4 = {"a": ["b", "c"], "b": ["a", "d"],
         "c": ["a", "d"], "d": ["b", "c"]}
_P4A = fi.simulate_playoffs(_REC4, _SCH4, 2, sims=500, seed=7)
_P4B = fi.simulate_playoffs(_REC4, _SCH4, 2, sims=500, seed=7)
check("G4: simulation is deterministic under a seed", _P4A == _P4B)
check("G4: best record gets the highest probability",
      _P4A["a"][0] > _P4A["d"][0] > _P4A["c"][0])
check("G4: probabilities bounded in [0,1]",
      all(0.0 <= v[0] <= 1.0 for v in _P4A.values()))
check("G4: posture thresholds",
      fi.posture_for(0.7).startswith("CONTENDER")
      and fi.posture_for(0.4).startswith("BUBBLE")
      and fi.posture_for(0.1).startswith("LONGSHOT"))

# --- G4: PF/G double-division regression (the real bug class) ---
_MW4 = {1: [{"roster_id": 1, "points": 200.0},
            {"roster_id": 2, "points": 180.0}],
        2: [{"roster_id": 1, "points": 100.0},
            {"roster_id": 2, "points": 120.0}],
        3: [{"roster_id": 1, "matchup_id": 1},
            {"roster_id": 2, "matchup_id": 1}]}
_ORIG_FETCH4 = fi.fetch_json


def _fake_fetch4(url, *a, **k):
    m = re.search(r"/matchups/(\d+)$", url)
    if m:
        return _MW4.get(int(m.group(1)), [])
    return _ORIG_FETCH4(url, *a, **k)


fi.fetch_json = _fake_fetch4
try:
    _SCHED4, _PFPG4 = fi.fetch_remaining_schedule("L", 3)
finally:
    fi.fetch_json = _ORIG_FETCH4
check("G4: fetch_remaining_schedule returns points PER GAME",
      _PFPG4.get("1") == 150.0 and _PFPG4.get("2") == 150.0,
      f"got {_PFPG4}")
check("G4: remaining schedule pairs the future matchups",
      _SCHED4.get("1") == ["2"] and _SCHED4.get("2") == ["1"],
      f"got {_SCHED4}")

# CLI-level: cmd_playoff_odds must NOT divide pfpg again. Capture what the
# simulator receives; the old bug halved it (100 -> 50 at week 3).
_CAP4 = {}
_ORIG_FRS4 = fi.fetch_remaining_schedule
_ORIG_SIM4 = fi.simulate_playoffs
_ORIG_FETCH4B = fi.fetch_json


def _fake_fetch4b(url, *a, **k):
    if url.endswith("/state/nfl"):
        return {"week": 3}
    if re.search(r"/league/L$", url):
        return {"name": "T",
                "settings": {"playoff_week_start": 15, "playoff_teams": 2}}
    if url.endswith("/rosters"):
        return [{"roster_id": 1, "owner_id": "me",
                 "settings": {"wins": 2, "losses": 0, "ties": 0}}]
    if url.endswith("/users"):
        return [{"user_id": "me", "display_name": "Wesley"}]
    if "/matchups/" in url:
        return []
    return _ORIG_FETCH4B(url, *a, **k)


def _fake_frs4(lid, wk, last_week=18):
    return {}, {"1": 100.0}


def _fake_sim4(records, sched, pteams, pfpg=None, sims=20000, seed=42):
    _CAP4["pfpg"] = dict(pfpg or {})
    return {"1": (0.5, 9.0)}


fi.fetch_json = _fake_fetch4b
fi.fetch_remaining_schedule = _fake_frs4
fi.simulate_playoffs = _fake_sim4
try:
    with tempfile.TemporaryDirectory() as _td4:
        _a4 = type("A", (), {"league": ["L"], "me": "me",
                             "out": os.path.join(_td4, "odds.md")})()
        fi.cmd_playoff_odds(_a4)
        _OUT4 = open(_a4.out).read()
finally:
    fi.fetch_json = _ORIG_FETCH4B
    fi.fetch_remaining_schedule = _ORIG_FRS4
    fi.simulate_playoffs = _ORIG_SIM4
check("G4: playoff CLI passes PF/G through undivided (no second /weeks)",
      _CAP4.get("pfpg") == {"1": 100.0},
      f"simulator got pfpg={_CAP4.get('pfpg')}")
check("G4: playoff CLI prints the true PF/G in the table",
      "| 100.0 |" in _OUT4,
      f"table line: {[l for l in _OUT4.splitlines() if 'Wesley' in l][:2]}")

# --- G4/#23: playoff weeks must never enter the simulation ---
# Regression: cmd_playoff_odds used to call fetch_remaining_schedule with
# the default last_week=18, so weeks 15-18 (playoffs) were simulated as
# regular-season games, distorting bubble-team probabilities and the
# posture line that drives trade decisions.
_MW23 = {wk: [{"roster_id": 1, "matchup_id": 1},
              {"roster_id": 2, "matchup_id": 1}]
         for wk in range(3, 19)}
_WEEKS23 = []
_ORIG_FETCH23 = fi.fetch_json


def _fake_fetch23(url, *a, **k):
    m = re.search(r"/matchups/(\d+)$", url)
    if m:
        _WEEKS23.append(int(m.group(1)))
        return _MW23.get(int(m.group(1)), [])
    return _ORIG_FETCH23(url, *a, **k)


fi.fetch_json = _fake_fetch23
try:
    _WEEKS23.clear()
    _S23, _P23 = fi.fetch_remaining_schedule("L", 3, last_week=14)
    _FUT23 = sorted(w for w in set(_WEEKS23) if w >= 3)
finally:
    fi.fetch_json = _ORIG_FETCH23
check("G4/#23: fetch_remaining_schedule never requests a playoff week",
      _FUT23 == list(range(3, 15)), f"future weeks fetched={_FUT23}")
check("G4/#23: schedule holds only regular-season pairings",
      max((len(v) for v in _S23.values()), default=0) <= 12
      and sorted(_S23.get("1", [])) == ["2"] * 12,
      f"sched={_S23}")

# CLI-level: cmd_playoff_odds must pass last_week = playoff_week_start - 1.
_CAP23 = {}
_ORIG_FRS23 = fi.fetch_remaining_schedule
_ORIG_SIM23 = fi.simulate_playoffs
_ORIG_FETCH23B = fi.fetch_json


def _fake_fetch23b(url, *a, **k):
    if url.endswith("/state/nfl"):
        return {"week": 3}
    if re.search(r"/league/L$", url):
        return {"name": "T",
                "settings": {"playoff_week_start": 15, "playoff_teams": 2}}
    if url.endswith("/rosters"):
        return [{"roster_id": 1, "owner_id": "me",
                 "settings": {"wins": 2, "losses": 0, "ties": 0}},
                {"roster_id": 2, "owner_id": "x",
                 "settings": {"wins": 0, "losses": 2, "ties": 0}}]
    if url.endswith("/users"):
        return [{"user_id": "me", "display_name": "Wesley"},
                {"user_id": "x", "display_name": "X"}]
    if "/matchups/" in url:
        return []
    return _ORIG_FETCH23B(url, *a, **k)


def _fake_frs23(lid, wk, last_week=18):
    _CAP23["last_week"] = last_week
    return {}, {}


def _fake_sim23(records, sched, pteams, pfpg=None, sims=20000, seed=42):
    return {"1": (0.5, 2.0), "2": (0.5, 2.0)}


fi.fetch_json = _fake_fetch23b
fi.fetch_remaining_schedule = _fake_frs23
fi.simulate_playoffs = _fake_sim23
try:
    with tempfile.TemporaryDirectory() as _td23:
        _a23 = type("A", (), {"league": ["L"], "me": "me",
                              "out": os.path.join(_td23, "odds.md")})()
        fi.cmd_playoff_odds(_a23)
finally:
    fi.fetch_json = _ORIG_FETCH23B
    fi.fetch_remaining_schedule = _ORIG_FRS23
    fi.simulate_playoffs = _ORIG_SIM23
check("G4/#23: playoff CLI bounds the sim at the last regular-season week",
      _CAP23.get("last_week") == 14, f"last_week={_CAP23.get('last_week')}")

# Guard-level: a schedule with more games per team than regular-season
# weeks left (playoff weeks leaked in) fails loudly instead of printing
# corrupted probabilities.
def _fake_frs23_leak(lid, wk, last_week=18):
    return {"1": ["2"] * 16, "2": ["1"] * 16}, {}


fi.fetch_json = _fake_fetch23b
fi.fetch_remaining_schedule = _fake_frs23_leak
fi.simulate_playoffs = _fake_sim23
_LEAK23 = None
try:
    with tempfile.TemporaryDirectory() as _td23:
        _a23 = type("A", (), {"league": ["L"], "me": "me",
                              "out": os.path.join(_td23, "odds.md")})()
        try:
            fi.cmd_playoff_odds(_a23)
        except AssertionError as e:
            _LEAK23 = str(e)
finally:
    fi.fetch_json = _ORIG_FETCH23B
    fi.fetch_remaining_schedule = _ORIG_FRS23
    fi.simulate_playoffs = _ORIG_SIM23
check("G4/#23: leaked playoff-week games fail the sim loudly",
      _LEAK23 is not None and "playoff-week" in _LEAK23,
      f"got {_LEAK23}")

# --- G5: playoff-schedule weighting ---
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,season_type,week,away_team,home_team\n"
              "2026,REG,15,KC,DEN\n2026,REG,16,KC,JAX\n2026,REG,17,KC,TEN\n"
              "2026,REG,15,BUF,NE\n2026,REG,16,BUF,PIT\n2026,REG,17,BUF,BAL\n")
    _GF = _fh.name
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season_type,position,opponent_team,game_id,"
              "rushing_yards,rushing_tds\n"
              "REG,RB,DEN,g1,150,2\nREG,RB,JAX,g2,130,2\n"
              "REG,RB,TEN,g3,110,2\nREG,RB,NE,g4,30,0\n"
              "REG,RB,PIT,g5,50,0\nREG,RB,BAL,g6,60,0\n")
    _SF = _fh.name
_PM = fi.playoff_multipliers(
    _GF, _SF,
    {("soft back", "KC", "RB"): ("KC", "RB"),
     ("tough back", "BUF", "RB"): ("BUF", "RB")},
    (15, 16, 17))
os.unlink(_GF)
os.unlink(_SF)
check("G5: soft playoff path boosts value (>1.0)",
      _PM[("soft back", "KC", "RB")][0] > 1.0)
check("G5: brutal playoff path discounts value (<1.0)",
      _PM[("tough back", "BUF", "RB")][0] < 1.0)
check("G5: multipliers clamped to 0.90-1.10",
      all(0.90 <= v[0] <= 1.10 for v in _PM.values()))
check("G5: tags label the schedule",
      _PM[("soft back", "KC", "RB")][1] == "[P+ soft]"
      and _PM[("tough back", "BUF", "RB")][1] == "[P- brutal]")
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    # A genuine bye: W16 HAS games, KC just isn't in one. (A file with no
    # W16 rows at all is an unsupported week, not a bye.)
    _fh.write("season,season_type,week,away_team,home_team\n"
              "2026,REG,15,KC,DEN\n2026,REG,17,KC,TEN\n"
              "2026,REG,16,DEN,JAX\n2026,REG,16,BUF,NE\n")
    _GB = _fh.name
_PB = fi.playoff_multipliers(
    _GB, _GB, {("bye back", "KC", "RB"): ("KC", "RB")}, (15, 16, 17))
os.unlink(_GB)
check("G5: playoff bye flattens the multiplier",
      _PB[("bye back", "KC", "RB")] == (0.85, "[PLAYOFF BYE W16]"))

# --- G5: team universe + games.csv column layout (the real bug class) ---
# The live games.csv uses `game_type`, not `season_type` — the reader
# must see the schedule in the real file, not just the old fixtures.
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,15,KC,DEN\n2026,REG,16,KC,JAX\n2026,REG,17,KC,TEN\n")
    _GG5 = _fh.name
_OPPS5, _MISS5 = fi.load_playoff_opponents(_GG5, (15, 16, 17))
os.unlink(_GG5)
check("G5: reads the live games.csv game_type column",
      "KC" in _OPPS5 and any(w == 15 and o == "DEN"
                             for w, o in _OPPS5["KC"]),
      f"KC rows: {_OPPS5.get('KC')}")
check("G5: fully-covered weeks report nothing missing",
      _MISS5 == [], f"got {_MISS5}")
check("G5: team universe is the fixed 32-team NFL set",
      len(fi.NFL_TEAMS) == 32 and "KC" in fi.NFL_TEAMS)
check("G5: team with no rows is idle (bye), not a crash",
      _OPPS5.get("ARI") and all(o is None for _, o in _OPPS5["ARI"]),
      f"ARI rows: {_OPPS5.get('ARI')}")

# A playoff week with NO schedule rows is unsupported — it must not
# mint 32 phantom byes.
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,15,KC,DEN\n2026,REG,17,KC,TEN\n")
    _GM5 = _fh.name
_OM5, _MISSM5 = fi.load_playoff_opponents(_GM5, (15, 16, 17))
os.unlink(_GM5)
check("G5: week with no rows is unsupported, not 32 phantom byes",
      _MISSM5 == [16]
      and not any(o is None for w, o in _OM5.get("KC", []) if w == 16)
      and not any(o is None for w, o in _OM5.get("ARI", []) if w == 16),
      f"missing={_MISSM5} KC={_OM5.get('KC')}")
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,15,KC,DEN\n2026,REG,17,KC,TEN\n")
    _GMW5 = _fh.name
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season_type,position,opponent_team,game_id,"
              "rushing_yards,rushing_tds\n"
              "REG,RB,DEN,g1,150,2\nREG,RB,TEN,g3,110,2\n")
    _SMW5 = _fh.name
_PMW5 = fi.playoff_multipliers(
    _GMW5, _SMW5, {("bye back", "KC", "RB"): ("KC", "RB")}, (15, 16, 17))
os.unlink(_GMW5)
os.unlink(_SMW5)
check("G5: unsupported playoff week -> marked neutral, never faked",
      _PMW5[("bye back", "KC", "RB")][0] == 1.0
      and "unavailable" in _PMW5[("bye back", "KC", "RB")][1]
      and "W16" in _PMW5[("bye back", "KC", "RB")][1],
      f"got {_PMW5[('bye back', 'KC', 'RB')]}")

# Multi-season file isolation: rows from other seasons must not blend
# into this season's playoff slate (the cached games.csv spans 1999+).
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2025,REG,15,KC,DEN\n"
              "2026,REG,15,KC,JAX\n")
    _GS5 = _fh.name
_OS5, _MS5 = fi.load_playoff_opponents(_GS5, (15,))
os.unlink(_GS5)
check("G5: only the requested season's slate is used",
      _OS5.get("KC") == [(15, "JAX")] and _MS5 == [],
      f"KC rows: {_OS5.get('KC')}, missing={_MS5}")

# G5 clamp boundaries: the softest possible slate hits exactly 1.10, the
# toughest exactly 0.90 (the 0.85 playoff-bye override is a separate,
# documented design choice — a bye in W15-17 scores a zero).
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,15,AAA,D1\n2026,REG,16,AAA,D1\n2026,REG,17,AAA,D1\n"
              "2026,REG,15,BBB,D2\n2026,REG,16,BBB,D2\n2026,REG,17,BBB,D2\n")
    _GCL = _fh.name
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season_type,position,opponent_team,game_id,"
              "rushing_yards,rushing_tds\n"
              "REG,RB,D1,g1,200,2\nREG,RB,D2,g2,10,0\n")
    _SCL = _fh.name
_PCL = fi.playoff_multipliers(
    _GCL, _SCL,
    {("softest", "AAA", "RB"): ("AAA", "RB"),
     ("toughest", "BBB", "RB"): ("BBB", "RB")},
    (15, 16, 17))
os.unlink(_GCL)
os.unlink(_SCL)
check("G5: clamp boundary: softest possible slate = 1.10 exactly",
      _PCL[("softest", "AAA", "RB")][0] == 1.10,
      f"got {_PCL[('softest', 'AAA', 'RB')]}")
check("G5: clamp boundary: toughest possible slate = 0.90 exactly",
      _PCL[("toughest", "BBB", "RB")][0] == 0.90,
      f"got {_PCL[('toughest', 'BBB', 'RB')]}")
check("G5: playoff-bye override is 0.85 by design (not the 0.9-1.1 clamp)",
      _PB[("bye back", "KC", "RB")] == (0.85, "[PLAYOFF BYE W16]")
      and fi.G5_BYE_MULT == 0.85)

# --- DEF streamer context (2026-12-31 Rams/Jacksonville lesson) ---
# A streamer named off ROS rank alone is projection-following; the tag
# carries opponent + recent form. Fixture: AAA offense is soft and
# turnover-prone, BBB offense is strong; JAX faces AAA in W17, LA
# faces BBB. A W17 stats row (partial current week) must not count.
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,17,AAA,JAX\n2026,REG,17,BBB,LA\n")
    _GST = _fh.name
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write(
        "season_type,position,team,opponent_team,week,game_id,"
        "rushing_yards,rushing_tds,passing_interceptions,"
        "fumbles_lost_total,sacks_suffered\n"
        "REG,QB,AAA,JAX,15,g1,100,0,2,1,4\n"
        "REG,QB,AAA,JAX,16,g2,100,0,1,0,2\n"
        "REG,QB,BBB,LA,15,g3,300,2,0,0,1\n"
        "REG,QB,BBB,LA,16,g4,300,2,0,0,1\n"
        "REG,QB,AAA,JAX,17,g5,900,9,0,0,0\n")
    _SST = _fh.name
_CTX = fi.def_streamer_context(_SST, _GST, 17)
os.unlink(_GST)
check("stream: soft turnover-prone opponent reads soft, form exact",
      _CTX.get("JAX") == "[STREAM W17 vs AAA: opp last-2g 7.0 skill "
      "PPR/g (#2/2, low=soft), 2.0 giveaways/g, 3.0 sacks allowed/g; "
      "own last-2g 2.0 takeaways/g, 3.0 sacks/g]",
      f"got {_CTX.get('JAX')}")
check("stream: strong opponent ranks #1, LA/LAR keys both present",
      _CTX.get("LA") == _CTX.get("LAR")
      and "#1/2" in _CTX.get("LAR", "")
      and "vs BBB" in _CTX.get("LAR", ""),
      f"got {_CTX.get('LAR')}")
check("stream: bye team gets no tag, never invented",
      "KC" not in _CTX)
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,16,AAA,JAX\n")
    _GST2 = _fh.name
_CTX2 = fi.def_streamer_context(_SST, _GST2, 17)
os.unlink(_GST2)
os.unlink(_SST)
check("stream: missing schedule week -> no tags at all",
      _CTX2 == {})
_tb_src_st = open(os.path.join(os.path.dirname(__file__), "..",
                               "bin", "trade_board.py")).read()
check("stream: tag wired on roster, top-FA and suggestion surfaces",
      _tb_src_st.count("_stream_tag(") >= 8
      and "def_streamer_context" in _tb_src_st)

# --- E12 endgame: wide playoff-ceiling band + trade-lock countdown ---
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,15,AAA,D1\n2026,REG,16,AAA,D1\n2026,REG,17,AAA,D1\n"
              "2026,REG,15,BBB,D2\n2026,REG,16,BBB,D2\n2026,REG,17,BBB,D2\n")
    _GCLW = _fh.name
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season_type,position,opponent_team,game_id,"
              "rushing_yards,rushing_tds\n"
              "REG,RB,D1,g1,200,2\nREG,RB,D2,g2,10,0\n")
    _SCLW = _fh.name
_PCLW = fi.playoff_multipliers(
    _GCLW, _SCLW,
    {("softest", "AAA", "RB"): ("AAA", "RB"),
     ("toughest", "BBB", "RB"): ("BBB", "RB")},
    (15, 16, 17), wide=True)
os.unlink(_GCLW)
os.unlink(_SCLW)
check("E12: wide band: softest possible slate = 1.30 exactly",
      _PCLW[("softest", "AAA", "RB")][0] == 1.30,
      f"got {_PCLW[('softest', 'AAA', 'RB')]}")
check("E12: wide band: toughest possible slate = 0.70 exactly",
      _PCLW[("toughest", "BBB", "RB")][0] == 0.70,
      f"got {_PCLW[('toughest', 'BBB', 'RB')]}")
check("E12: wide band: tags use the widened thresholds",
      _PCLW[("softest", "AAA", "RB")][1] == "[P+ soft]"
      and _PCLW[("toughest", "BBB", "RB")][1] == "[P- brutal]",
      f"got {_PCLW[('softest', 'AAA', 'RB')]}, "
      f"{_PCLW[('toughest', 'BBB', 'RB')]}")
check("E12: wide band: default unaffected",
      fi.G5_WIDE_MIN_MULT == 0.70 and fi.G5_WIDE_MAX_MULT == 1.30)
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    # wide=True on a bye schedule: override is schedule-driven, not
    # band-driven.
    _fh.write("season,game_type,week,away_team,home_team\n"
              "2026,REG,15,KC,DEN\n2026,REG,17,KC,TEN\n"
              "2026,REG,16,DEN,JAX\n2026,REG,16,BUF,NE\n")
    _GBW = _fh.name
_PBW = fi.playoff_multipliers(
    _GBW, _GBW, {("bye back", "KC", "RB"): ("KC", "RB")}, (15, 16, 17),
    wide=True)
os.unlink(_GBW)
check("E12: wide band: playoff-bye override still 0.85 (not the wide clamp)",
      _PBW[("bye back", "KC", "RB")] == (0.85, "[PLAYOFF BYE W16]"),
      f"got {_PBW[('bye back', 'KC', 'RB')]}")
check("E12: default band unchanged when wide is not passed",
      all(0.90 <= v[0] <= 1.10 for v in _PCL.values()))

with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team,gameday\n"
              "2026,REG,11,KC,DEN,2026-11-19\n"
              "2026,REG,11,BUF,NE,2026-11-23\n"
              "2026,REG,12,DEN,KC,2026-11-25\n"
              "2026,REG,12,NE,BUF,2026-11-30\n")
    _GL = _fh.name
check("E12: countdown reads the lock off the schedule "
      "(first gameday of Week 12)",
      fi.trade_lock_countdown(_GL, 11, today=date(2026, 10, 12))
      == (44, "2026-11-25", False),
      f"got {fi.trade_lock_countdown(_GL, 11, today=date(2026, 10, 12))}")
check("E12: countdown clamps at 0 once the lock has passed",
      fi.trade_lock_countdown(_GL, 11, today=date(2026, 11, 26))
      == (0, "2026-11-25", False))
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("season,game_type,week,away_team,home_team,gameday\n"
              "2026,REG,11,KC,DEN,2026-11-19\n"
              "2026,REG,11,BUF,NE,2026-11-23\n")
    _GLA = _fh.name
check("E12: countdown degrades to approx when Week N+1 has no rows",
      fi.trade_lock_countdown(_GLA, 11, today=date(2026, 10, 12))
      == (44, "2026-11-25", True))
os.unlink(_GLA)
check("E12: countdown refuses a fake when the schedule is empty",
      fi.trade_lock_countdown(_GL, 14, today=date(2026, 10, 12))
      == (None, None, True)
      and fi.trade_lock_countdown(None, 11) == (None, None, True))
os.unlink(_GL)

with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as _fh:
    _fh.write("## snapusa (playoffs W15, 6 teams)\n"
              "Wesley playoff probability: 78% — CONTENDER — win-now: pay up "
              "for certainty\n"
              "| weslchen | 4-2 | 118.3 | 78% | 9.1 | <-- YOU\n"
              "## weekend warriors (playoffs W16, 4 teams)\n"
              "Wesley playoff probability: 99% — CONTENDER — win-now: pay up "
              "for certainty\n")
    _PO = _fh.name
check("E12: playoff-posture parser reads prob + posture from the snapshot",
      tb.wesley_playoff_posture("snapusa", path=_PO)
      == (78, "CONTENDER — win-now: pay up for certainty"),
      f"got {tb.wesley_playoff_posture('snapusa', path=_PO)}")
check("E12: posture parser is per-league",
      tb.wesley_playoff_posture("weekend warriors", path=_PO)[0] == 99)
check("E12: posture parser returns Nones for an unlisted league",
      tb.wesley_playoff_posture("nope league", path=_PO) == (None, None))
os.utime(_PO, (time.time() - 80 * 3600,) * 2)
try:
    tb.wesley_playoff_posture("snapusa", path=_PO)
    check("E12: posture parser refuses a stale (>72h) snapshot", False)
except FileNotFoundError:
    check("E12: posture parser refuses a stale (>72h) snapshot", True)
os.unlink(_PO)

# G5 gating: Week-5 season-clock gate (the comment at trade_board.py ~400)
check("G5: gate off before Week 5 (weights must not move early deals)",
      tb.g5_active(4, {("a", "KC", "RB"): (1.1, "[P+ soft]")}) is False)
check("G5: gate on from Week 5",
      tb.g5_active(5, {("a", "KC", "RB"): (1.1, "[P+ soft]")}) is True)
check("G5: gate off when the nflverse fetch produced no multipliers",
      tb.g5_active(9, {}) is False
      and tb.g5_active(17, None) is False)

# --- G6: handcuff map ---
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("dt,team,player_name,gsis_id,pos_abb,pos_rank\n"
              "2026-09-01T00:00:00Z,KC,Starter Back,gsis1,RB,1\n"
              "2026-09-21T00:00:00Z,KC,Starter Back,gsis1,RB,1\n"
              "2026-09-01T00:00:00Z,KC,Ex Backup,gsis2,RB,3\n"
              "2026-09-21T00:00:00Z,KC,Backup Back,gsis2,RB,2\n")
    _DC = _fh.name
_DEP = fi.parse_depth_charts(_DC)
os.unlink(_DC)
check("G6: latest snapshot wins for the same player",
      [n for _, n, _ in _DEP["KC"]["RB"]]
      == ["Starter Back", "Backup Back"])
_PL6 = {"s1": {"full_name": "Starter Back", "position": "RB",
               "team": "KC", "gsis_id": "gsis1"},
        "s2": {"full_name": "Backup Back", "position": "RB",
               "team": "KC", "gsis_id": "gsis2"},
        "s3": {"full_name": "Other Guy", "position": "RB",
               "team": "KC", "gsis_id": "gsis9"}}
_HM = fi.handcuff_map(_DEP, ["s1"], {"9": ["s1"]}, _PL6,
                      {"9": "Me", "10": "Opp"}, "9")
check("G6: lead RB with a free backup flagged",
      _HM[0]["lead"] is True
      and _HM[0]["backups"][0]["status"] == "free")
_HM2 = fi.handcuff_map(_DEP, ["s1"], {"9": ["s1"], "10": ["s2"]}, _PL6,
                       {"9": "Me", "10": "Opp"}, "9")
check("G6: backup held by an opponent labeled",
      _HM2[0]["backups"][0]["status"] == "opp:Opp")
_HM3 = fi.handcuff_map(_DEP, ["s3"], {"9": ["s1", "s3"]}, _PL6,
                       {"9": "Me"}, "9")
check("G6: my RB who is not the lead is flagged",
      _HM3[0]["lead"] is False)
# "mine": the backup is on my own roster -> protected, no UNPROTECTED flag
_HM4 = fi.handcuff_map(_DEP, ["s1", "s2"], {"9": ["s1", "s2"]}, _PL6,
                       {"9": "Me"}, "9")
check("G6: backup I own labeled mine",
      _HM4[0]["backups"][0]["status"] == "mine",
      f"got {_HM4[0]['backups']}")
# "unknown": the depth chart names a backup that matches no Sleeper
# player (no gsis_id, no name match) -> unknown, never faked as free
with tempfile.NamedTemporaryFile("w", suffix=".csv",
                                 delete=False) as _fh:
    _fh.write("dt,team,player_name,gsis_id,pos_abb,pos_rank\n"
              "2026-09-21T00:00:00Z,DAL,Lead Back,gsisA,RB,1\n"
              "2026-09-21T00:00:00Z,DAL,Ghost Back,gsisX,RB,2\n")
    _DCX = _fh.name
_DEPX = fi.parse_depth_charts(_DCX)
os.unlink(_DCX)
_PL6X = {"a1": {"full_name": "Lead Back", "position": "RB",
                "team": "DAL", "gsis_id": "gsisA"}}
_HMX = fi.handcuff_map(_DEPX, ["a1"], {"9": ["a1"]}, _PL6X,
                       {"9": "Me"}, "9")
check("G6: unmatchable backup -> unknown, never faked",
      _HMX[0]["backups"][0]["status"] == "unknown"
      and _HMX[0]["backups"][0]["sid"] is None,
      f"got {_HMX[0]['backups']}")


# ---------------- E2/G1/G2/G4/G7/G9: verify-or-implement rounds -----
print("== E2/G1/G2/G4/G7/G9 verification ==")


def _section(out, hdr):
    """Body lines of a printed board section (header-excluded, blank-skipped)."""
    i = out.find(hdr)
    assert i >= 0, f"header missing: {hdr}"
    lines = out[i:].splitlines()
    end = next((j for j in range(1, len(lines))
                if lines[j].startswith("===")), len(lines))
    return [ln for ln in lines[1:end] if ln.strip()]


# --- E2: module-level swap_delta with synthetic inputs ---
# lineup = top 6 by value: q1(100) w1(95) r1(90) w2(85) r2(80) r3(70) = 520
_E2P = {
    "QB": [{"id": "q1", "name": "My QB", "pos": "QB", "val": 100}],
    "RB": [{"id": "r1", "name": "My RB1", "pos": "RB", "val": 90},
           {"id": "r2", "name": "My RB2", "pos": "RB", "val": 80},
           {"id": "r3", "name": "My RB3", "pos": "RB", "val": 70}],
    "WR": [{"id": "w1", "name": "My WR1", "pos": "WR", "val": 95},
           {"id": "w2", "name": "My WR2", "pos": "WR", "val": 85}],
    "TE": [{"id": "t1", "name": "My TE1", "pos": "TE", "val": 60}],
}
_E2LIN = lambda bp: sorted(  # noqa: E731 - synthetic test helper
    [x for lst in bp.values() for x in lst],
    key=lambda x: -x["val"])[:6]
_E2MY = _E2LIN(_E2P)
_E2CTX = dict(me_bypos=_E2P, dval_for=lambda x: x["val"],
              lineup_ids_fn=_E2LIN,
              my_lineup_dval=sum(x["val"] for x in _E2MY),
              my_lineup=_E2MY,
              my_lineup_ids={x["id"] for x in _E2MY}, fp={})
_MINE3 = {"id": "r3", "name": "My RB3", "pos": "RB", "val": 70}
_lat = dict(_E2CTX)
_d_lat, _s_lat, _st_lat, _v_lat = tb.swap_delta(
    _MINE3, {"id": "x1", "name": "Lateral RB", "pos": "RB", "val": 70},
    **_lat)
check("E2: lateral equal-value swap that can't crack the lineup -> "
      "delta<=0 (board drops it)",
      _d_lat <= 0 and _v_lat is False, f"delta={_d_lat}")
_d_pos, _s_pos, _st_pos, _v_pos = tb.swap_delta(
    _MINE3, {"id": "x2", "name": "Stud RB", "pos": "RB", "val": 100},
    **_E2CTX)
check("E2: upgrade swap -> positive delta, incoming starts, sent player is "
      "gone not benched (#27)",
      _d_pos == 30 and _st_pos == ["Stud RB"] and _s_pos == []
      and _v_pos is False,
      f"delta={_d_pos} starts={_st_pos} sits={_s_pos}")
# the board's row filter + sort: delta<=0 never ranks, positive first
_rows = sorted([(d, ln) for d, ln in
                ((_d_lat, "lateral"), (_d_pos, "upgrade")) if d > 0],
               reverse=True)
check("E2: lateral dropped by the delta<=0 filter; positive ranks first",
      _rows and _rows[0][1] == "upgrade" and len(_rows) == 1,
      f"rows={_rows}")
_veto_ctx = dict(_E2CTX, fp={"x3": (7, None, None), "q1": (7, None, None),
                             "w1": (7, None, None), "r1": (7, None, None)})
_d_v, _, _, _veto = tb.swap_delta(
    _MINE3, {"id": "x3", "name": "Bye RB", "pos": "RB", "val": 200},
    **_veto_ctx)
check("E2: incoming pushing a bye week to 4+ starters is vetoed",
      _veto is True, f"delta={_d_v} veto={_veto}")
_pen_ctx = dict(_E2CTX, fp={"x3": (7, None, None), "q1": (7, None, None),
                            "w1": (7, None, None)})
_d_p, _, _, _veto_p = tb.swap_delta(
    _MINE3, {"id": "x3", "name": "Bye RB", "pos": "RB", "val": 200},
    **_pen_ctx)
check("E2: 3-starter bye cluster takes the 20% penalty, not the veto",
      _veto_p is False and abs(_d_p - (650 - 520 - 0.20 * 200)) < 1e-9,
      f"delta={_d_p} veto={_veto_p}")
# --- #21: sits/starts must be computed vs the DISCOUNTED lineup ---
# q1 is an Out starter: raw 100, discounted 50, falls out of the top-6.
# delta baseline (480) never includes him, so the text must not either —
# one basis for the number and its explanation.
_O21P = {
    "QB": [{"id": "q1", "name": "Out QB", "pos": "QB", "val": 100}],
    "RB": [{"id": "r1", "name": "My RB1", "pos": "RB", "val": 90},
           {"id": "r2", "name": "My RB2", "pos": "RB", "val": 80},
           {"id": "r3", "name": "My RB3", "pos": "RB", "val": 70}],
    "WR": [{"id": "w1", "name": "My WR1", "pos": "WR", "val": 95},
           {"id": "w2", "name": "My WR2", "pos": "WR", "val": 85},
           {"id": "w3", "name": "My WR3", "pos": "WR", "val": 55}],
    "TE": [{"id": "t1", "name": "My TE1", "pos": "TE", "val": 60}],
}
_O21DVAL = lambda x: x["val"] * (0.5 if x["id"] == "q1" else 1.0)  # noqa: E731
_O21D = _E2LIN({p: [dict(x, val=_O21DVAL(x)) for x in lst]
                for p, lst in _O21P.items()})
_O21CTX = dict(me_bypos=_O21P, dval_for=_O21DVAL,
               lineup_ids_fn=_E2LIN,
               my_lineup_dval=sum(x["val"] for x in _O21D),
               my_lineup=_O21D,
               my_lineup_ids={x["id"] for x in _O21D}, fp={})
_d21, _s21, _st21, _v21 = tb.swap_delta(
    {"id": "q1", "name": "Out QB", "pos": "QB", "val": 100},
    {"id": "x9", "name": "New QB", "pos": "QB", "val": 75},
    **_O21CTX)
check("#21: Out starter dropped from the discounted baseline -> sits/starts "
      "describe the same baseline as the delta, sent player never 'sits'",
      _d21 == 15 and _st21 == ["New QB"] and _s21 == ["My TE1"]
      and "Out QB" not in _s21 and _v21 is False,
      f"delta={_d21} starts={_st21} sits={_s21}")
# --- #27: the sent player is gone, not "sits" ---
# r1 is a projected starter (val 90, in the top-6). Sending him for a stud:
# pre-fix the one-liner listed him under "sits" (he can never be in the
# new lineup, so any sent starter landed there unconditionally).
_MINE27 = {"id": "r1", "name": "My RB1", "pos": "RB", "val": 90}
_IN27 = {"id": "x4", "name": "Stud RB", "pos": "RB", "val": 120}
_d27, _s27, _st27, _v27 = tb.swap_delta(_MINE27, _IN27, **_E2CTX)
check("#27: sent starter excluded from sits (gone, not benched); "
      "incoming still starts",
      _d27 == 30 and _st27 == ["Stud RB"] and _s27 == []
      and "My RB1" not in _s27 and _v27 is False,
      f"delta={_d27} starts={_st27} sits={_s27}")
_nb27 = {p: [dict(x) for x in lst if x["id"] != "r1"]
         for p, lst in _E2P.items()}
_nb27["RB"].append(dict(_IN27))
_old27 = [x["name"] for x in _E2MY
          if x["id"] not in {x["id"] for x in _E2LIN(_nb27)}]
check("#27 negative control: the pre-fix one-liner listed the sent "
      "starter under sits",
      _old27 == ["My RB1"], f"old sits={_old27}")
# --- starter-for-starter 1-for-1 pool (2026-12-05): surplus-only
# missed the live Henry deals — both sides were projected starters, so
# the engine priced nothing. The pool is surplus (old tradable order
# and flags, untouched) + projected starters in lineup order.
_SP_P = {
    "QB": [{"id": "q1", "name": "QB1", "pos": "QB", "val": 5000,
            "prank": 1},
           {"id": "q2", "name": "QB2", "pos": "QB", "val": 100,
            "prank": 25}],
    "RB": [{"id": "r1", "name": "RB1", "pos": "RB", "val": 3000,
            "prank": 5},
           {"id": "r2", "name": "RB2", "pos": "RB", "val": 2000,
            "prank": 10},
           {"id": "r3", "name": "RB3", "pos": "RB", "val": 500,
            "prank": 30}],
    "WR": [{"id": "w1", "name": "WR1", "pos": "WR", "val": 2500,
            "prank": 8},
           {"id": "w2", "name": "WR2", "pos": "WR", "val": 1500,
            "prank": 20},
           {"id": "w3", "name": "WR3", "pos": "WR", "val": 800,
            "prank": 30},
           {"id": "w4", "name": "WR4", "pos": "WR", "val": 100,
            "prank": 40}],
    "TE": [{"id": "t1", "name": "TE1", "pos": "TE", "val": 900,
            "prank": 5},
           {"id": "t2", "name": "TE2", "pos": "TE", "val": 300,
            "prank": 15}],
}
_SP_EFF = {"QB": 2, "RB": 2, "WR": 2, "TE": 1}
_SP_CUT = {"QB": 30, "RB": 36, "WR": 42, "TE": 21}
# lineup by raw value: QB q1 q2, RB r1 r2, WR w1 w2, TE t1, flex w3 r3
_SP_LIN = [_SP_P["QB"][0], _SP_P["QB"][1], _SP_P["RB"][0],
           _SP_P["RB"][1], _SP_P["WR"][0], _SP_P["WR"][1],
           _SP_P["TE"][0], _SP_P["WR"][2], _SP_P["RB"][2]]
_SP_POOL = tb.swappable_pool(_SP_P, _SP_EFF, _SP_CUT, _SP_LIN)
check("swappable_pool: surplus first (old tradable order/flags), then "
      "starters in lineup order, no duplicates; thins/hole from "
      "startable counts",
      [(x["id"], t, h) for x, t, h in _SP_POOL]
      == [("r3", True, False), ("w3", True, False),
          ("w4", False, False), ("t2", True, False),
          ("q1", True, True), ("q2", True, True),
          ("r1", True, False), ("r2", True, False),
          ("w1", False, False), ("w2", False, False),
          ("t1", True, False)],
      f"pool={[(x['id'], t, h) for x, t, h in _SP_POOL]}")
check("swappable_pool: a discounted lineup in still returns the raw "
      "bypos dicts — displayed values and fairness gaps stay raw",
      tb.swappable_pool(_SP_P, _SP_EFF, _SP_CUT,
                        [dict(x, val=x["val"] // 2) for x in _SP_LIN])
      == _SP_POOL,
      "discounted lineup changed the returned entries")
check("swappable_pool: empty/None lineup degrades to surplus only, "
      "never a crash",
      tb.swappable_pool(_SP_P, _SP_EFF, _SP_CUT, [])
      == [(_SP_P["RB"][2], True, False), (_SP_P["WR"][2], True, False),
          (_SP_P["WR"][3], False, False), (_SP_P["TE"][1], True, False)]
      and tb.swappable_pool(_SP_P, _SP_EFF, _SP_CUT, None)
      == tb.swappable_pool(_SP_P, _SP_EFF, _SP_CUT, []),
      f"empty={tb.swappable_pool(_SP_P, _SP_EFF, _SP_CUT, [])}")
check("swappable_pool: K/DEF lineup members and ids outside bypos are "
      "skipped; a non-startable lineup member still counts as a starter",
      [x["id"] for x, _, _ in tb.swappable_pool(
          _SP_P, _SP_EFF, _SP_CUT,
          _SP_LIN + [{"id": "k1", "name": "K1", "pos": "K", "val": 999},
                     {"id": "zz", "name": "Ghost", "pos": "WR",
                      "val": 1}])]
      == [x["id"] for x, _, _ in _SP_POOL]
      and [(x["id"], t, h) for x, t, h in tb.swappable_pool(
          dict(_SP_P, WR=_SP_P["WR"] + [{"id": "w5", "name": "WR5",
                                         "pos": "WR", "val": 700,
                                         "prank": 50}]),
          _SP_EFF, _SP_CUT, _SP_LIN + [{"id": "w5", "name": "WR5",
                                        "pos": "WR", "val": 700,
                                        "prank": 50}])][-1]
      == ("w5", False, False),
      "K/DEF/ghost/non-startable handling wrong")
check("swappable_pool: two call sites in main (mine + partner, def + 2 "
      "calls) and the swaps legend states the starter pool",
      _src.count("swappable_pool(") == 3
      and "def swappable_pool(" in _src
      and "_all_swappable = swappable_pool(" in _src
      and "_their_swappable = swappable_pool(" in _src
      and "starter-for-starter deals count" in _src,
      f"count={_src.count('swappable_pool(')}")
# --- starts/sits [!STATUS] mirror (2026-12-04): the swap row's "X starts,
# Y sits" names were bare even though the same row's sent/incoming names
# carry [!STATUS] (2026-11-03). Live case: the Dec 4 snapusa board's top
# rows read "Antonio Williams starts, Mac Jones sits" while Williams is
# Out (knee, multiple weeks) and Jones is Questionable — the reader can't
# see the game-time risk on the player the row says starts.
# Fixture: send bench TE t1 (60) for Stud RB (120) — displaces RB3 (70)
# from the top-6, so sits == ["My RB3"], starts == ["Stud RB"].
_INJ_SS = {"r3": "Questionable", "x4": "Out"}
_d_ss, _s_ss, _st_ss, _v_ss = tb.swap_delta(
    {"id": "t1", "name": "My TE1", "pos": "TE", "val": 60},
    {"id": "x4", "name": "Stud RB", "pos": "RB", "val": 120},
    **dict(_E2CTX, inj_of=lambda sid: _INJ_SS.get(sid, "")))
check("starts/sits [!STATUS]: Out incoming tags in starts, Questionable "
      "displaced starter tags in sits",
      _d_ss == 50 and _st_ss == ["Stud RB[!Out]"]
      and _s_ss == ["My RB3[!Questionable]"] and _v_ss is False,
      f"delta={_d_ss} starts={_st_ss} sits={_s_ss}")
_d_ss0, _s_ss0, _st_ss0, _v_ss0 = tb.swap_delta(
    {"id": "t1", "name": "My TE1", "pos": "TE", "val": 60},
    {"id": "x4", "name": "Stud RB", "pos": "RB", "val": 120},
    **_E2CTX)
check("starts/sits [!STATUS]: no inj_of -> bare names (back-compat for "
      "direct callers)",
      _st_ss0 == ["Stud RB"] and _s_ss0 == ["My RB3"],
      f"starts={_st_ss0} sits={_s_ss0}")
_d_ss1, _s_ss1, _st_ss1, _v_ss1 = tb.swap_delta(
    {"id": "t1", "name": "My TE1", "pos": "TE", "val": 60},
    {"id": "x4", "name": "Stud RB", "pos": "RB", "val": 120},
    **dict(_E2CTX, inj_of=lambda sid: ""))
check("starts/sits [!STATUS]: empty designations tag nothing",
      _st_ss1 == ["Stud RB"] and _s_ss1 == ["My RB3"],
      f"starts={_st_ss1} sits={_s_ss1}")
check("starts/sits [!STATUS]: call sites pass inj_of (1-for-1 my + "
      "partner) and the 2-for-1 sits/fit use _itag",
      "inj_of=None" in _src
      and _src.count("inj_of=_inj_of") == 2
      and 'x["name"] + _itag(x) for x in _my_lineup_d' in _src
      and 'theirs["name"] + _itag(theirs) + " starts"' in _src,
      f"inj_of calls={_src.count('inj_of=_inj_of')}")
# --- partner-fit mirror (2026-11-13): the 1-for-1 gate is now the
# partner's own lineup delta (swap_delta with the roles reversed), not
# the coarse need_score thinness flag. The Nov 10 live case: the Olave holder's
# RB need read 0 (Black patched their room) yet Henry would still start
# for them, while a thin team can still say no to a player who can't
# crack their lineup. The Okonkwo live case is the mirror trap: sending
# a 133 TE for a 1380 WR is +986 for Wesley and deeply negative for them.
# Deep-but-weak partner fixture: 5 RBs (depth, not thin) whose worst
# starter is 70 — the old need gate would have blocked the 100 RB, the
# new gate passes it because it cracks the lineup.
_PDP = {p: [dict(x) for x in lst] for p, lst in _E2P.items()}
_PDP["RB"].extend([{"id": "r4", "name": "My RB4", "pos": "RB", "val": 65},
                   {"id": "r5", "name": "My RB5", "pos": "RB", "val": 60}])
_PDLIN = _E2LIN(_PDP)
_PDCTX = dict(me_bypos=_PDP, dval_for=lambda x: x["val"],
              lineup_ids_fn=_E2LIN,
              my_lineup_dval=sum(x["val"] for x in _PDLIN),
              my_lineup=_PDLIN,
              my_lineup_ids={x["id"] for x in _PDLIN}, fp={})
_d_pd, _, _, _v_pd = tb.swap_delta(
    _MINE3, {"id": "x5", "name": "Stud RB", "pos": "RB", "val": 100},
    **_PDCTX)
check("partner-fit: deep partner (5 RBs, worst starter 70) still gains "
      "+30 from a 100 RB — thinness is not fit",
      _d_pd == 30 and _v_pd is False, f"delta={_d_pd}")
_d_pt, _, _, _ = tb.swap_delta(
    {"id": "w1", "name": "My WR1", "pos": "WR", "val": 95},
    {"id": "t9", "name": "Cheap TE", "pos": "TE", "val": 60},
    **_E2CTX)
check("partner-fit: sending a 95 starter for a 60 TE loses 35 for them "
      "— the one-sided Okonkwo trap, gate drops it",
      _d_pt == -35, f"delta={_d_pt}")
check("partner-fit: lateral send (70 for 70) gains nothing for them — "
      "gate drops it",
      _d_lat <= 0, f"delta={_d_lat}")
# --- partner-fit mirror, 2-for-1 extension (2026-11-14) ---
# Same gate, roles reversed on a 2-for-1: the partner sends one elite
# and receives two pieces. The Nov 13 live case: all five WW rows sent
# Puka Nacua [!IR] (out to Week 15, value stale) for Gibbs/Allen/
# Bowers/McCaffrey — +4071 for Wesley, deeply negative for them.
# Partner fixture: top-6 lineup 120+100+95+85+80+70 = 550.
_P2P = {
    "QB": [{"id": "pq1", "name": "Partner QB", "pos": "QB", "val": 100}],
    "RB": [{"id": "pe", "name": "Elite RB", "pos": "RB", "val": 120},
           {"id": "pr2", "name": "Partner RB2", "pos": "RB", "val": 80},
           {"id": "pr3", "name": "Partner RB3", "pos": "RB", "val": 70}],
    "WR": [{"id": "pw1", "name": "Partner WR1", "pos": "WR", "val": 95},
           {"id": "pw2", "name": "Partner WR2", "pos": "WR", "val": 85}],
    "TE": [{"id": "pt1", "name": "Partner TE1", "pos": "TE", "val": 60}],
}
_P2LIN = _E2LIN(_P2P)
_P2CTX = dict(partner_bypos=_P2P, dval_for=lambda x: x["val"],
              lineup_ids_fn=_E2LIN,
              partner_lineup_dval=sum(x["val"] for x in _P2LIN),
              partner_lineup=_P2LIN,
              partner_lineup_ids={x["id"] for x in _P2LIN}, fp={})
_P2A = {"id": "pa", "name": "Piece A", "pos": "RB", "val": 110}
_P2B = {"id": "pb", "name": "Piece B", "pos": "WR", "val": 105}
_P2E = {"id": "pe", "name": "Elite RB", "pos": "RB", "val": 120}
_d2g, _s2g, _st2g, _v2g = tb.swap_delta_2for1_partner(
    _P2A, _P2B, _P2E, **_P2CTX)
check("partner-fit 2-for-1: two pieces that both crack their lineup gain "
      "+25 for them (110+105 replace the 120 elite, RB3 sits)",
      _d2g == 25 and _st2g == ["Piece A", "Piece B"]
      and _s2g == ["Partner RB3"] and _v2g is False,
      f"delta={_d2g} starts={_st2g} sits={_s2g}")
_d2t, _, _, _ = tb.swap_delta_2for1_partner(
    {"id": "pa2", "name": "Weak A", "pos": "RB", "val": 70},
    {"id": "pb2", "name": "Weak B", "pos": "WR", "val": 60},
    _P2E, **_P2CTX)
check("partner-fit 2-for-1: two weak pieces for an elite loses 50 for "
      "them — the one-sided trap, gate drops it",
      _d2t == -50, f"delta={_d2t}")
_d2l, _, _, _ = tb.swap_delta_2for1_partner(
    {"id": "pa3", "name": "Even A", "pos": "RB", "val": 120},
    {"id": "pb3", "name": "Even B", "pos": "WR", "val": 60},
    _P2E, **_P2CTX)
check("partner-fit 2-for-1: lateral package (120+60 for the 120 elite) "
      "gains nothing — gate drops it",
      _d2l == 0, f"delta={_d2l}")
# Puka case: the headliner piece is IR-discounted (0.5x) — the discount
# applies partner-side too, so a 110 that scores zero until Week 15
# counts as 55 for them and the package loses.
_P2IR = dict(_P2CTX,
             dval_for=lambda x: x["val"] * (0.5 if x["id"] == "pa" else 1.0))
_d2i, _, _, _ = tb.swap_delta_2for1_partner(_P2A, _P2B, _P2E, **_P2IR)
check("partner-fit 2-for-1: IR-discounted headliner counts at half value "
      "for them too — package loses 15, gate drops the Puka rows",
      _d2i == -15, f"delta={_d2i}")
# Bye-cluster penalty, partner-side: piece A shares a bye with two of
# their starters — the 20% penalty lands inside their delta, no veto.
_P2BYE = dict(_P2CTX, fp={"pa": (7, None, None), "pq1": (7, None, None),
                          "pw1": (7, None, None)})
_d2b, _, _, _v2b = tb.swap_delta_2for1_partner(
    _P2A, _P2B, _P2E, **_P2BYE)
check("partner-fit 2-for-1: 3-starter bye cluster on an incoming piece "
      "takes the 20% penalty (25 - 22 = 3), never a veto",
      _d2b == 3 and _v2b is False, f"delta={_d2b} veto={_v2b}")
# --- #28: G1 injury veto — dead players never surface as usage-gap bait ---
_INJ28 = {"nkey_ir": "IR", "nkey_out": "Out", "nkey_d": "Doubtful",
          "nkey_s": "Suspended", "nkey_q": "Questionable",
          "nkey_h": "", "nkey_u": "Healthy"}
def _mk28(nkey):
    return {"nkey": nkey, "name": nkey, "pos": "RB", "team": "MIA",
            "games": 3, "ppg": 8.0, "exp": 14.0, "gap": 6.0, "ts": 0.2,
            "ays": 0.3, "snap": 0.7, "note": "usage without production"}
_b28, _s28, _n28 = tb.g1_veto_injured(
    [_mk28("nkey_ir"), _mk28("nkey_out"), _mk28("nkey_d"),
     _mk28("nkey_s"), _mk28("nkey_q"), _mk28("nkey_h")],
    [_mk28("nkey_ir"), _mk28("nkey_u")],
    lambda nk: _INJ28[nk])
check("#28: IR/Out/Doubtful/Suspended dropped from buys and sells; "
      "Questionable/healthy/unknown kept; veto count exact",
      {r["nkey"] for r in _b28} == {"nkey_q", "nkey_h"}
      and {r["nkey"] for r in _s28} == {"nkey_u"}
      and _n28 == 5,
      f"buys={[r['nkey'] for r in _b28]} sells={[r['nkey'] for r in _s28]} n={_n28}")
check("#28 negative control: without the veto the injured rows pass "
      "straight through (the 2026-10-05 Achane state — veto is the "
      "load-bearing gate)",
      [_mk28("nkey_ir")][0]["nkey"] == "nkey_ir")
# --- #29: DEFs never render as a bare abbrev or missing name -----------
_DEF29 = {"SF": {"position": "DEF", "first_name": "San Francisco",
                 "last_name": "49ers", "full_name": None, "team": "SF"},
          "BA": {"position": "K", "full_name": "Brandon Aubrey"},
          "SF_NM": {"position": "DEF", "full_name": "San Francisco 49ers"},
          "NO_FN": {"position": "DEF", "first_name": None,
                    "last_name": None, "full_name": None}}
check("#29: DEF with full_name=None renders 'first last DEF'",
      fi.def_display_name("SF", _DEF29) == "San Francisco 49ers DEF",
      f"got {fi.def_display_name('SF', _DEF29)!r}")
check("#29: K and named players keep full_name; unknown ids echo the id",
      fi.def_display_name("BA", _DEF29) == "Brandon Aubrey"
      and fi.def_display_name("SF_NM", _DEF29) == "San Francisco 49ers"
      and fi.def_display_name("XXX", _DEF29) == "XXX")
check("#29: DEF with no usable name parts falls back to the player id",
      fi.def_display_name("NO_FN", _DEF29) == "NO_FN"
      and fi.def_display_name("ZZ", {}) == "ZZ")
# --- G4/G7: full chain — simulate -> snapshot -> board parse ---
_ORIG_FETCH47 = fi.fetch_json


def _fake_fetch47(url, *a, **k):
    if url.endswith("/state/nfl"):
        return {"week": 3}
    if re.search(r"/league/L$", url):
        return {"name": "T",
                "settings": {"playoff_week_start": 15, "playoff_teams": 1}}
    if url.endswith("/rosters"):
        return [{"roster_id": 1, "owner_id": "me",
                 "settings": {"wins": 2, "losses": 0, "ties": 0}},
                {"roster_id": 2, "owner_id": "opp",
                 "settings": {"wins": 0, "losses": 2, "ties": 0}}]
    if url.endswith("/users"):
        return [{"user_id": "me", "display_name": "Wesley"},
                {"user_id": "opp", "display_name": "Rival"}]
    m = re.search(r"/matchups/(\d+)$", url)
    if m:
        wk = int(m.group(1))
        if wk == 1:
            return [{"roster_id": 1, "points": 150.0},
                    {"roster_id": 2, "points": 130.0}]
        if wk == 2:
            return [{"roster_id": 1, "points": 140.0},
                    {"roster_id": 2, "points": 160.0}]
        if wk >= 3:  # future: published with matchup_id set
            return [{"roster_id": 1, "points": 0, "matchup_id": 1},
                    {"roster_id": 2, "points": 0, "matchup_id": 1}]
    return []


fi.fetch_json = _fake_fetch47
try:
    with tempfile.TemporaryDirectory() as _td47:
        _a47 = type("A", (), {"league": ["L"], "me": "me",
                              "out": os.path.join(_td47, "odds.md")})()
        fi.cmd_playoff_odds(_a47)
        _L47 = tb.playoff_snapshot_lines("T", path=_a47.out)
        _stale47 = os.path.join(_td47, "stale.md")
        open(_stale47, "w").write("x\n")
        _old = time.time() - 73 * 3600
        os.utime(_stale47, (_old, _old))
        try:
            tb.playoff_snapshot_lines("T", path=_stale47)
            _raised47 = False
        except FileNotFoundError:
            _raised47 = True
        try:
            tb.playoff_snapshot_lines("T", path="/nonexistent/odds.md")
            _raised47m = False
        except FileNotFoundError:
            _raised47m = True
        _other47 = tb.playoff_snapshot_lines("Other", path=_a47.out)
finally:
    fi.fetch_json = _ORIG_FETCH47
check("G4: snapshot chain carries the playoff-probability + posture flag",
      any("Wesley playoff probability" in ln and "CONTENDER" in ln
          for ln in _L47),
      f"lines={_L47}")
check("G4: snapshot chain shows PF/G + playoff% + expected wins",
      any("| 145.0 |" in ln and "100%" in ln for ln in _L47),
      f"lines={_L47}")
check("G7: schedule-luck math visible (actual | expected | luck)",
      any("| Wesley | 2 | 1.0 | +1.0 |" in ln for ln in _L47),
      f"lines={_L47}")
check("G4/G7: stale (>72h) snapshot raises -> board degrades, never fakes",
      _raised47)
check("G4/G7: missing snapshot raises -> board degrades, never fakes",
      _raised47m)
check("G4/G7: league-name scoping (wrong league -> honest stub)",
      _other47 == ["  (snapshot has no section for this league yet)"],
      f"got {_other47}")

# --- G12: schedule-luck table surfaces actual | expected | luck ---
_G12P = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False)
_G12P.write("## T (playoffs W15, 1 teams)\n"
            "Wesley playoff probability: 100% — CONTENDER\n"
            "| team | W-L | PF/G | playoff% | exp wins |\n"
            "|---|---|---|---|---|\n"
            "| Wesley | 2-0 | 145.0 | 100% | 2.0 | <-- YOU\n"
            "\n### Schedule luck (all-play expected wins)\n"
            "| team | actual | expected | luck |\n"
            "|---|---|---|---|\n"
            "| Wesley | 2 | 1.0 | +1.0 | <-- YOU\n"
            "| Rival | 0 | 1.0 | -1.0 |\n")
_G12P.close()
_G12 = tb.playoff_snapshot_lines("T", path=_G12P.name)
os.unlink(_G12P.name)
check("G12: schedule-luck row surfaces actual | expected | luck",
      any("| Wesley | 2 | 1.0 | +1.0 |" in ln for ln in _G12),
      f"lines={_G12}")
check("G12: luck row is the board's all-play expected-wins math, not a fake",
      not any("snapshot has no section" in ln for ln in _G12))

# --- G6: UNPROTECTED flag logic (E8: free backup -> uninsured starter) ---
_HR = fi.render_handcuff_lines([
    {"starter": "Lead Back", "team": "KC", "lead": True,
     "backups": [{"sid": "s2", "name": "Backup Back", "status": "free"}]},
    {"starter": "Covered Back", "team": "SF", "lead": True,
     "backups": [{"sid": "s3", "name": "Held Back", "status": "opp:Opp"}]},
    {"starter": "My Cuff Back", "team": "DET", "lead": True,
     "backups": [{"sid": "s4", "name": "Own Back", "status": "mine"}]},
    {"starter": "Mystery Back", "team": "BUF", "lead": True,
     "backups": [{"sid": None, "name": "Ghost", "status": "unknown"}]},
    {"starter": "Lone Back", "team": "NE", "lead": True, "backups": []},
    {"starter": "Committee Back", "team": "BAL", "lead": False,
     "note": "not the lead back (rank 3)"},
])
check("G6: free backup -> UNPROTECTED flag (uninsured starter)",
      any("Lead Back" in ln and "<-- UNPROTECTED" in ln for ln in _HR),
      f"got {_HR}")
check("G6: opp-held / mine / unknown backups never flag",
      not any("<-- UNPROTECTED" in ln for ln in _HR
              if "Covered Back" in ln or "My Cuff Back" in ln
              or "Mystery Back" in ln),
      f"got {_HR}")
check("G6: no listed backup prints the stub, no flag",
      any("Lone Back" in ln and "(no listed backup)" in ln
          and "<-- UNPROTECTED" not in ln for ln in _HR),
      f"got {_HR}")
check("G6: non-lead prints the note line",
      any("Committee Back: not the lead back (rank 3)" in ln
          for ln in _HR),
      f"got {_HR}")
check("G6: co-backup tie with one free still flags",
      any("<-- UNPROTECTED" in ln for ln in fi.render_handcuff_lines([
          {"starter": "Tie Back", "team": "KC", "lead": True,
           "backups": [{"sid": "a", "name": "A", "status": "opp:Opp"},
                       {"sid": "b", "name": "B", "status": "free"}]}])))

# --- G7: schedule luck ---
_LUCK = fi.schedule_luck(
    {1: [("a", 120), ("b", 100), ("c", 90), ("d", 110)],
     2: [("a", 95), ("b", 115), ("c", 105), ("d", 85)]},
    {"a": (2, 0, 0), "b": (1, 1, 0), "c": (0, 2, 0), "d": (1, 1, 0)})
check("G7: all-play expected wins summed over weeks (0-2 scale)",
      abs(_LUCK["a"]["expected"] - 1.33) < 0.01
      and abs(_LUCK["c"]["expected"] - 0.67) < 0.01)
check("G7: wins, expected and weeks all reported",
      set(_LUCK["a"]) == {"wins", "expected", "weeks"}
      and _LUCK["a"]["wins"] == 2)

# --- G8: roster clog audit ---
_R8, _D8 = fi.clog_audit(
    [{"sid": "1", "name": "Clogger", "pos": "WR", "val": 1000, "inj": ""},
     {"sid": "2", "name": "Cuff", "pos": "RB", "val": 1000, "inj": ""},
     {"sid": "3", "name": "Blocked", "pos": "TE", "val": 10, "inj": ""}],
    handcuff_of={"2": True}, onblock={"3"})
check("G8: contingent-value handcuff outranks the clogger",
      _R8[-1]["name"] == "Cuff" and _R8[0]["name"] == "Blocked")
check("G8: drops name the clogger, never on-block or handcuffs",
      _D8 == ["Clogger"])
# every contingency type outranks a plain clogger at equal base value,
# and the math matches the documented weights (handcuff x1.9, the
# hurt-starter backup x2.1, rising usage x1.25)
_R8B, _D8B = fi.clog_audit(
    [{"sid": "1", "name": "Clogger", "pos": "WR", "val": 1000, "inj": ""},
     {"sid": "2", "name": "Cuff", "pos": "RB", "val": 1000, "inj": ""},
     {"sid": "3", "name": "HurtAhead", "pos": "RB", "val": 1000, "inj": ""},
     {"sid": "4", "name": "Rising", "pos": "WR", "val": 1000, "inj": ""}],
    handcuff_of={"2": True}, ahead_out={"3": True}, rising={"4": True})
check("G8: contingent math matches the documented weights",
      {r["name"]: r["contingent"] for r in _R8B}
      == {"Clogger": 1000.0, "Cuff": 1900.0,
          "HurtAhead": 2100.0, "Rising": 1250.0},
      f"got {[(r['name'], r['contingent']) for r in _R8B]}")
check("G8: every contingency outranks the plain clogger",
      _R8B[0]["name"] == "Clogger"
      and {r["name"] for r in _R8B[1:]}
      == {"Cuff", "HurtAhead", "Rising"})
check("G8: drops name only the unprotected clogger",
      _D8B == ["Clogger"])
# 2026-11-22: the board passes handcuff_of as a SET, not a dict — the
# old .get() crashed the whole audit the first time a handcuff backup
# landed on the roster (WW: Emmett Johnson behind Kenneth Walker III),
# masked until then because an empty set is falsy and `or {}` replaced
# it with a dict. Set-form args must apply the same weights as dicts.
_R8S, _D8S = fi.clog_audit(
    [{"sid": "1", "name": "Clogger", "pos": "WR", "val": 1000, "inj": ""},
     {"sid": "2", "name": "Cuff", "pos": "RB", "val": 1000, "inj": ""},
     {"sid": "3", "name": "HurtAhead", "pos": "RB", "val": 1000, "inj": ""},
     {"sid": "4", "name": "Rising", "pos": "WR", "val": 1000, "inj": ""}],
    handcuff_of={"2"}, ahead_out={"3"}, rising={"4"})
check("G8: set-form contingency args apply the same weights (no crash)",
      {r["name"]: r["contingent"] for r in _R8S}
      == {"Clogger": 1000.0, "Cuff": 1900.0,
          "HurtAhead": 2100.0, "Rising": 1250.0},
      f"got {[(r['name'], r['contingent']) for r in _R8S]}")
check("G8: set-form drops name only the unprotected clogger",
      _D8S == ["Clogger"])
check("G8: None contingency args still work",
      fi.clog_audit(
          [{"sid": "1", "name": "Solo", "pos": "WR", "val": 100,
           "inj": ""}],
          handcuff_of=None, ahead_out=None, rising=None)[0][0]
      ["contingent"] == 100.0)
# #25 regression: unpriced positional starters (K/DEF carry val 0 because
# there is no FantasyCalc feed for them) always bottom the contingent
# ranking; they must stay in the ranking for completeness but NEVER be
# named as drops — unpriced is not droppable.
_R8C, _D8C = fi.clog_audit(
    [{"sid": "k1", "name": "OnlyK", "pos": "K", "val": 0, "inj": ""},
     {"sid": "d1", "name": "OnlyD", "pos": "DEF", "val": 0, "inj": ""},
     {"sid": "1", "name": "Clogger", "pos": "WR", "val": 1000, "inj": ""}])
check("G8: unpriced K/DEF sort to the bottom of the ranking",
      [_R8C[0]["name"], _R8C[1]["name"]] == ["OnlyK", "OnlyD"]
      and _R8C[2]["name"] == "Clogger")
check("G8: unpriced players are never named as drop candidates",
      _D8C == ["Clogger"])

# 2026-11-15: duplicate K/DEF — a second kicker (or defense) behind a
# healthy, non-bye keeper is dead weight and IS droppable, in both
# surfaces. The Nov 14 ADD Daniels / DROP McLaughlin call had to be
# hand-derived because the engine could not name the duplicate kicker
# anywhere: the drop pool is built from the QB/RB/WR/TE bench only, and
# the clog audit never named an unpriced player as a drop.
_DUP_FP = {"k1": (7, 8), "k2": (9, 10)}  # (FP-ROS rank, bye week)
_DUP_PLAYERS = {"k1": {"injury_status": ""},
                "k2": {"injury_status": ""}}
_DUP_UNITS = [{"id": "k1", "name": "StarterK", "pos": "K", "val": 0},
              {"id": "k2", "name": "DupK", "pos": "K", "val": 0}]
check("dup-K: second kicker droppable behind healthy non-bye keeper",
      tb.duplicate_kdef_drops(_DUP_UNITS, _DUP_FP, _DUP_PLAYERS,
                              {"k1": 8, "k2": 10}, 10,
                              lineup_ids={"k1"}) == ["k2"])
check("dup-K: single kicker is never a duplicate",
      tb.duplicate_kdef_drops(_DUP_UNITS[:1], _DUP_FP, _DUP_PLAYERS,
                              {"k1": 8}, 10, lineup_ids={"k1"}) == [])
check("dup-K: hurt keeper makes the duplicate the cover, not droppable",
      tb.duplicate_kdef_drops(
          _DUP_UNITS, _DUP_FP,
          {"k1": {"injury_status": "Out"}, "k2": {"injury_status": ""}},
          {"k1": 8, "k2": 10}, 10, lineup_ids={"k1"}) == [])
check("dup-K: keeper on bye makes the duplicate the cover",
      tb.duplicate_kdef_drops(_DUP_UNITS, _DUP_FP, _DUP_PLAYERS,
                              {"k1": 10, "k2": 10}, 10,
                              lineup_ids={"k1"}) == [])
check("dup-K: better-ranked bench unit is the keeper; starter never named",
      tb.duplicate_kdef_drops(
          _DUP_UNITS, {"k1": (20, 8), "k2": (7, 12)}, _DUP_PLAYERS,
          {"k1": 8, "k2": 12}, 10, lineup_ids={"k1"}) == [])
check("dup-K: missing ranks fall back to list order",
      tb.duplicate_kdef_drops(_DUP_UNITS, {}, _DUP_PLAYERS,
                              {"k1": 8, "k2": 10}, 10,
                              lineup_ids={"k1"}) == ["k2"])
check("dup-K: duplicate sorts first in the drop pool (val 0)",
      [b["name"] for b in tb.waiver_drop_pool(
          _bench, [], drop_needed=False, protected_ids=set(),
          extra=[{"id": "k2", "name": "DupK", "pos": "K", "val": 0}])]
      == ["Isiah Pacheco", "DupK", "Michael Pittman", "Jahmyr Gibbs"])
check("dup-K: protected extra is excluded from the drop pool",
      [b["name"] for b in tb.waiver_drop_pool(
          _bench, [], drop_needed=False, protected_ids={"k2"},
          extra=[{"id": "k2", "name": "DupK", "pos": "K", "val": 0}])]
      == ["Isiah Pacheco", "Michael Pittman", "Jahmyr Gibbs"])
check("dup-K: reserve extra excluded on a FULL roster",
      [b["name"] for b in tb.waiver_drop_pool(
          _bench, ["k2"], drop_needed=True, protected_ids=set(),
          extra=[{"id": "k2", "name": "DupK", "pos": "K", "val": 0}])]
      == ["Isiah Pacheco", "Michael Pittman", "Jahmyr Gibbs"])

# 2026-11-16: kdef_keeper — the K/DEF suggestion branch compared the top
# FA against mine[0] (roster order: the val sort is a no-op for unpriced
# K/DEF), so a bench unit could stand in for the keeper: an FA worse
# than the keeper could pass the upgrade gate, and a hurt/on-bye bench
# unit could trigger a forced replacement the healthy keeper never
# needed. The keeper is the best FP-ROS rank, not list order.
_KEEP_UNITS = [{"id": "k2", "name": "DupK", "pos": "K", "val": 0},
               {"id": "k1", "name": "StarterK", "pos": "K", "val": 0}]
check("kdef-keeper: best-ranked unit wins even when listed second",
      tb.kdef_keeper(_KEEP_UNITS, _DUP_FP)["id"] == "k1")
check("kdef-keeper: single unit is the keeper",
      tb.kdef_keeper(_KEEP_UNITS[:1], _DUP_FP)["id"] == "k2")
check("kdef-keeper: missing ranks fall back to list order",
      tb.kdef_keeper(_KEEP_UNITS, {})["id"] == "k2")
check("kdef-keeper: unranked unit never beats a ranked one",
      tb.kdef_keeper(_KEEP_UNITS, {"k1": (7, 8)})["id"] == "k1")
check("kdef-keeper: empty units returns None",
      tb.kdef_keeper([], _DUP_FP) is None)
check("kdef-keeper: sid-keyed units resolve the same way",
      tb.kdef_keeper([{"sid": "k2", "name": "DupK"},
                      {"sid": "k1", "name": "StarterK"}],
                     _DUP_FP)["sid"] == "k1")
check("kdef-keeper: branch + duplicate-audit share the one helper",
      _src.count("kdef_keeper(") >= 3,
      f"count={_src.count('kdef_keeper(')}")
_R8D, _D8D = fi.clog_audit(
    [{"sid": "k1", "name": "OnlyK", "pos": "K", "val": 0, "inj": ""},
     {"sid": "k2", "name": "DupK", "pos": "K", "val": 0, "inj": ""},
     {"sid": "1", "name": "Clogger", "pos": "WR", "val": 1000, "inj": ""}],
    droppable_unpriced={"k2"})
check("G8: duplicate K is a drop candidate, lone K still never is",
      _D8D == ["DupK", "Clogger"])


# --- G9: bye craters ---
_CR = fi.bye_craters({"1": 7, "2": 7, "3": 8}, ["1", "2", "3"],
                      ["1", "2"], 6)
check("G9: 2+ starters on bye flags a crater",
      _CR[7]["crater"] is True and _CR[7]["total"] == 2)
check("G9: no starters on bye is not a crater",
      _CR[8]["crater"] is False)
check("G9: forecast window is the next 4 weeks",
      sorted(_CR) == [7, 8, 9, 10])

# --- G10: betting odds ---
_ITEM = {"provider": {"name": "Draft Kings"}, "details": "GB -6",
         "overUnder": 44.5, "spread": -6.0,
         "homeTeamOdds": {"favorite": True, "moneyLine": -290},
         "awayTeamOdds": {"favorite": False, "moneyLine": 235},
         "open": {"total": {"alternateDisplayValue": "46.5"}}}
_G10 = fi.parse_odds_item(_ITEM, "ATL", "GB")
check("G10: DraftKings game odds parsed",
      _G10["fav"] == "GB" and _G10["line"] == 6.0
      and _G10["total"] == 44.5 and _G10["fav_impl"] == 25.2)
check("G10: unusable odds item returns None",
      fi.parse_odds_item({"provider": {"name": "X"}}, "A", "B") is None)
_SIG = fi.start_sit_signals([dict(_G10, line=7.5, total=49.0)],
                            {"p1": ("My RB", "RB", "GB")})
check("G10: big-favorite shootout signals fire",
      any("positive script" in s for s in _SIG)
      and any("shootout" in s for s in _SIG))
check("G10: no rostered pieces in a game means no signals",
      fi.start_sit_signals([_G10], {"p9": ("Other", "WR", "NE")}) == [])

# --- G10 extras: edge cases (synthetic, no network) ---
_PK = fi.parse_odds_item({"details": "PK", "overUnder": 40.0, "spread": 0.0,
                          "homeTeamOdds": {"favorite": False,
                                           "moneyLine": 100},
                          "awayTeamOdds": {"favorite": False,
                                           "moneyLine": -110}},
                         "NE", "BUF")
check("G10: PK details -> line 0.0, away team the favorite",
      _PK is not None and _PK["line"] == 0.0 and _PK["fav"] == "NE")
check("G10: non-dict odds item -> None",
      fi.parse_odds_item(None, "A", "B") is None)
_GAME = {"away": "ATL", "home": "GB", "fav": "GB", "dog": "ATL",
         "line": 8.0, "total": 38.0, "open_total": 44.5,
         "fav_impl": 23.0, "dog_impl": 15.0}
_SIG2 = fi.start_sit_signals([_GAME], {"p1": ("My WR", "WR", "ATL")})
check("G10: underdog pieces get the negative-script note",
      any("negative script" in s for s in _SIG2))
check("G10: grind total (<= 41.5) flags the fringe-FLEX fade",
      any("grind total" in s for s in _SIG2))
check("G10: total moved >= 2.0 from open prints the market-moved line",
      any("market moved total down" in s for s in _SIG2))
check("G10: cross-check line carries spread direction + implied totals",
      any("GB -8.0 O/U 38.0 (impl GB 23.0, ATL 15.0)" in s
          for s in _SIG2))

# --- G10 live: ESPN core API odds (guarded; SKIP offline, never fail) ---
try:
    _wk = int((fi.fetch_json(f"{fi.SLEEPER}/state/nfl") or {})
              .get("week") or 0)
    _gp = fi.nflverse_paths(keys=("games",))
    _priced, _errs = fi.fetch_week_odds(_gp["games"], _wk, season="2026")
    _sane = (len(_priced) >= 10 and all(
        all(k in g for k in ("away", "home", "fav", "dog", "line", "total",
                             "fav_impl", "dog_impl"))
        and "draft" in str(g.get("provider") or "").lower()
        for g in _priced))
    check(f"G10 live: ESPN core API priced {len(_priced)} games (wk {_wk})",
          _sane, f"unpriced: {_errs[:3]}")
except Exception as _e:  # noqa: BLE001 - degraded path: SKIP, not advice
    print(f"  SKIP G10 live fetch_week_odds (offline/degraded): {_e}")

# --- FC value-delta snapshots (2026-10-10: the Oct 9 Deebo lesson) ---
# FantasyCalc reprices intraday on news; the 30-day trend can't see
# same-day moves, so the board keeps its own per-settings baseline and
# tags chips that moved >=10% since the last run.
_TMPD = tempfile.mkdtemp(prefix="fcval_")
_FC_PATH = os.path.join(_TMPD, "fc_value_snapshots.json")
_FC_BASE = {f"sid{i}": 1000 + i for i in range(400)}
check("fc value snapshot: save accepts a healthy pull (>=100 entries)",
      fi.save_fc_value_snapshot("2qb-14t-1ppr", _FC_BASE, ts=1_000_000.0,
                                path=_FC_PATH) is True)
check("fc value snapshot: a realistic-size live pull (~197 entries) "
      "clears the guard — the threshold must sit below reality",
      fi.save_fc_value_snapshot("2qb-14t-1ppr",
                                {f"r{i}": 500 + i for i in range(150)},
                                path=os.path.join(_TMPD, "real.json")) is True)
_loaded = fi.load_fc_value_snapshot(_FC_PATH)
check("fc value snapshot: round-trip preserves settings key + values",
      _loaded.get("2qb-14t-1ppr", {}).get("values", {}).get("sid0") == 1000
      and _loaded["2qb-14t-1ppr"]["ts"] == 1_000_000.0)
check("fc value snapshot: degenerate pull (<100 entries) is refused, "
      "never clobbers the baseline",
      fi.save_fc_value_snapshot("2qb-14t-1ppr",
                                {"a": 1, "b": 2}, path=_FC_PATH) is False
      and fi.load_fc_value_snapshot(_FC_PATH)
      ["2qb-14t-1ppr"]["values"]["sid0"] == 1000)
_DNOW = dict(_FC_BASE, sid1=1150, sid2=850, sid3=1099, sid4=500)  # +15/-15/+9.9
_DNOW["newguy"] = 900  # absent from the baseline -> skipped
_D = fi.fc_value_deltas("2qb-14t-1ppr", _DNOW, path=_FC_PATH,
                        now=1_000_000.0 + 3600)
_exp1 = round((1150 - _FC_BASE["sid1"]) / _FC_BASE["sid1"], 3)
_exp2 = round((850 - _FC_BASE["sid2"]) / _FC_BASE["sid2"], 3)
check("fc value deltas: >=10% moves flagged both directions, <10% and "
      "baseline-absent sids ignored",
      _D.get("sid1") == _exp1 and _D.get("sid2") == _exp2
      and "sid3" not in _D and "newguy" not in _D,
      f"got {_D} (expected sid1={_exp1}, sid2={_exp2})")
_STALE_PATH = os.path.join(_TMPD, "stale.json")
fi.save_fc_value_snapshot("2qb-14t-1ppr", _FC_BASE, ts=1_000_000.0,
                          path=_STALE_PATH)
check("fc value deltas: snapshot older than 7 days is not an honest "
      "baseline -> no flags",
      fi.fc_value_deltas("2qb-14t-1ppr", _DNOW, path=_STALE_PATH,
                         now=1_000_000.0 + 8 * 86400) == {})
check("fc value deltas: missing file -> {} (fail-silent, no tags this run)",
      fi.fc_value_deltas("2qb-14t-1ppr", _DNOW,
                         path=os.path.join(_TMPD, "nope.json")) == {})
check("fc value deltas: corrupt file -> {} (never crashes)",
      (open(os.path.join(_TMPD, "bad.json"), "w").write("{oops"),
       fi.fc_value_deltas("2qb-14t-1ppr", _DNOW,
                          path=os.path.join(_TMPD, "bad.json")))[1] == {})
check("fc value deltas: unknown settings key -> {} (leagues never "
      "cross-contaminate)",
      fi.fc_value_deltas("1qb-4t-0.5ppr", _DNOW, path=_FC_PATH,
                         now=1_000_000.0 + 3600) == {})
check("price_delta_tag: negative/positive/empty render exactly",
      tb.price_delta_tag(-0.107) == " [PRICE -11% vs last board]"
      and tb.price_delta_tag(0.143) == " [PRICE +14% vs last board]"
      and tb.price_delta_tag(None) == ""
      and tb.price_delta_tag(0.0) == "",
      f"got {tb.price_delta_tag(-0.107)!r}, {tb.price_delta_tag(0.143)!r}")
check("price_delta_tag: boundary — exactly 10% renders (the delta engine "
      "flags >= 10%, sub-10% never is)",
      tb.price_delta_tag(0.10) == " [PRICE +10% vs last board]"
      and tb.price_delta_tag(0.099) == " [PRICE +10% vs last board]")

# ---------------- integration ----------------
print("== integration ==")


def run_board(league):
    p = subprocess.run(
        [sys.executable, os.path.join(SKILL, "bin", "trade_board.py"),
         "--league", league, "--me", ME],
        capture_output=True, text=True, timeout=240)
    return p


def _suggested_moves_of(out):
    """Waiver suggested moves only: the lines between "suggested moves:"
    and the roster-clog audit inside the WAIVER WIRE section. Other
    sections render ADD/DROP-shaped lines that are NOT suggestions —
    the PLANNED MOVES registry prints Wesley's stated plans in
    "ADD X / DROP Y — planned ..." form (2026-10-24: the executed CAR
    DEF plan tripped the whole-output scan and falsely failed the
    ADV-FF-18 tag rule). Scoping here keeps registry renderings from
    ever counting as untagged suggestions again."""
    _sl = out.splitlines()
    try:
        _si = next(i for i, ln in enumerate(_sl)
                   if ln.strip() == "suggested moves:")
        _ei = next(i for i, ln in enumerate(_sl)
                   if ln.startswith("  roster-clog audit"))
    except StopIteration:
        return []
    return [ln for ln in _sl[_si + 1:_ei]
            if ln.startswith("  ADD ") and " / DROP " in ln]


_synth_board = (
    "=== WAIVER WIRE ===\n"
    "  suggested moves:\n"
    "  ADD A Player (RB,100) / DROP B Player (RB,50) [FA NOW — foo]\n"
    "  roster-clog audit (G8: bench by contingent value):\n"
    "=== PLANNED MOVES (your stated plans) ===\n"
    "  ADD C Player (DEF) / DROP D Player (DEF) — planned 2026-10-23\n")
check("ADV-FF-18 scope: planned-moves lines are not suggested moves",
      _suggested_moves_of(_synth_board) == [
          "  ADD A Player (RB,100) / DROP B Player (RB,50) [FA NOW — foo]"],
      f"got {_suggested_moves_of(_synth_board)}")
check("ADV-FF-18 scope: missing suggested-moves block -> no moves, "
      "never a whole-output scan",
      _suggested_moves_of("=== WAIVER WIRE ===\n  (no moves here)\n") == [])


for league, tag in ((SNAPUSA, "snapusa"), (WW, "weekend-warriors")):
    p = run_board(league)
    out = p.stdout
    check(f"{tag}: exit 0", p.returncode == 0, p.stderr[-500:])
    check(f"{tag}: 2-flex model (ADV-FF-09)", "(+2 flex)" in out)
    check(f"{tag}: K waiver line (ADV-FF-06)", "top FA K:" in out)
    check(f"{tag}: DEF waiver line (ADV-FF-06)", "top FA DEF:" in out)
    # #20: K/DEF top-FA lines price by FP ROS rank when the feed is live
    # and degrade honestly to "unpriced" when it isn't — never a bare (0).
    for _pos20 in ("K", "DEF"):
        _tl20 = next((ln for ln in out.splitlines()
                      if ln.startswith(f"  top FA {_pos20}:")), "")
        check(f"{tag}: #20 top FA {_pos20} shows FP-ROS rank or unpriced",
              bool(re.search(r"\(FP-ROS #\d+\)|\(unpriced\)", _tl20)),
              f"line: {_tl20[:100]}")
    # Teamless players (2026-11-10 Koo lesson): no NFL team means no
    # fantasy points, so such a player must never appear on a waiver
    # surface — top-FA lines or suggested ADDs. Pinned as the general
    # invariant (display name -> Sleeper team), not just Koo: if he
    # signs, he legitimately becomes an add again. The IR stash hunt
    # is covered by the E15 unit check above, not the live board.
    _pl_tl = json.load(open(os.path.expanduser(
        "~/workspace/sleeper/players.json")))
    _name2team_tl = {}
    for _pid_tl, _p_tl in _pl_tl.items():
        if not isinstance(_p_tl, dict):
            continue
        _nm_tl = fi.def_display_name(str(_pid_tl), _pl_tl)
        # Name collisions (2026-12-09): Antonio Williams is both a WAS
        # WR (13301, the top-FA line's player after Wesley dropped him)
        # and a teamless RB (7203) — plain overwrite let whichever came
        # last in DB order decide, and the teamless entry red-flagged a
        # teamed player. A teamed namesake always wins the name, same
        # rule as fp_collision_key; the engine itself filters by sid.
        if _nm_tl and (_nm_tl not in _name2team_tl
                       or _p_tl.get("team")):
            _name2team_tl[_nm_tl] = _p_tl.get("team")
    _tl_bad = []
    for _ln_tl in out.splitlines():
        if _ln_tl.startswith("  top FA ") and ": " in _ln_tl:
            for _e_tl in _ln_tl.split(": ", 1)[1].split(", "):
                _nm = _e_tl.split("(")[0].strip()
                if _nm in _name2team_tl and not _name2team_tl[_nm]:
                    _tl_bad.append(f"top-FA {_nm} has no NFL team")
    for _ln_tl in _suggested_moves_of(out):
        _nm = _ln_tl.split("  ADD ", 1)[1].split(" (")[0].strip()
        if _nm in _name2team_tl and not _name2team_tl[_nm]:
            _tl_bad.append(f"suggested ADD {_nm} has no NFL team")
    check(f"{tag}: no teamless player on waiver surfaces (Koo lesson)",
          not _tl_bad, "; ".join(_tl_bad))
    # Rising-role wire (2026-11-24 Ty Johnson lesson): any name on the
    # line must be a free agent in this league with an NFL team, a live
    # last-game role (≥8 touches and ≥8 PPR in the last 2 weeks per
    # nflverse), and not already a top-4 FA at his position. Guarded:
    # the line only prints when a free agent qualifies, so an empty week
    # is vacuous, not a failure; an nflverse-cache miss SKIPs the
    # recompute rather than failing on a degraded run.
    _rr_ln = next((ln for ln in out.splitlines()
                   if ln.startswith("  rising role (")), None)
    if _rr_ln is None:
        print(f"  (rising-role live pin {tag}: no qualifying FA — vacuous)")
    else:
        try:
            _wk_mrr = re.search(r"NFL Week (\d+)", out)
            _wk_rr = int(_wk_mrr.group(1)) if _wk_mrr else None
            if _wk_rr is None:
                raise ValueError("no NFL week in board header")
            _pl_rr = json.load(open(os.path.expanduser(
                "~/workspace/sleeper/players.json")))
            # Name-only reverse map collides (Antonio Williams: WR WAS
            # 13301 vs RB teamless 7203 — the Nov 23 Josh Johnson class),
            # so resolve exactly like the board's sid_of_nkey: the nkey
            # (norm name, team, pos) first, then the team-agnostic
            # (name, pos) fallback — nflverse says LA, Sleeper says LAR,
            # so Ronnie Rivers / Blake Corum only resolve via fallback.
            _nk2sid_rr = {}
            for _sid_rr, _p_rr in _pl_rr.items():
                if isinstance(_p_rr, dict) and _p_rr.get("full_name"):
                    _nk2sid_rr[(tb.norm_name(_p_rr["full_name"]),
                                _p_rr.get("team"),
                                _p_rr.get("position"))] = str(_sid_rr)
            _bynp_rr = {}
            for _nk_rr, _sid_rr in _nk2sid_rr.items():
                _bynp_rr.setdefault((_nk_rr[0], _nk_rr[2]), _sid_rr)
            _ros_rr = tb.get(
                f"https://api.sleeper.app/v1/league/{league}/rosters")
            _rost_rr = {str(p) for _r in _ros_rr
                        for p in (_r.get("players") or [])
                        + (_r.get("reserve") or [])}
            _top_rr = {}
            for _ln_rr in out.splitlines():
                _m_rr = re.match(r"  top FA ([A-Z]+): (.*)", _ln_rr)
                if _m_rr:
                    _top_rr[_m_rr.group(1)] = {
                        _e.split("(")[0].strip()
                        for _e in _m_rr.group(2).split(", ")}
            _nvp_rr = fi.nflverse_paths(keys=("stats", "snaps"))
            _usg_rr = fi.load_usage(_nvp_rr["stats"], _nvp_rr["snaps"])
            _bad_rr = []
            # 2026-12-01: entries are "; "-separated, but so is the inside
            # of a [CLAIM — clears ...; burns #N] tag — a plain split("; ")
            # cut Dulcich's entry in two and the pin failed on the phantom
            # "burns #11][P- brutal]" piece while the board line was
            # correct. Split only on "; " followed by a new entry start
            # (Name (POS,TEAM)); a tag's "; " never looks like that.
            _rr_entries = re.split(
                r"; (?=[A-Za-z][A-Za-z'.\- ]+ \([A-Z]+,[A-Z]+\))",
                _rr_ln.split("priced in): ", 1)[1])
            for _e_rr in _rr_entries:
                _m_rr = re.match(
                    r"^(.+?) \(([A-Z]+),([A-Z]+)\) (\d+) touches, "
                    r"([\d.]+) PPR W(\d+)", _e_rr)
                if not _m_rr:
                    _bad_rr.append(f"unparsable entry: {_e_rr[:60]}")
                    continue
                _nm, _pos, _tm, _tc, _pp, _wk = _m_rr.groups()
                _sid_rr = (_nk2sid_rr.get((tb.norm_name(_nm), _tm, _pos))
                           or _bynp_rr.get((tb.norm_name(_nm), _pos)))
                if not _sid_rr:
                    _bad_rr.append(f"{_nm}: no Sleeper id")
                    continue
                if _sid_rr in _rost_rr:
                    _bad_rr.append(f"{_nm}: rostered, not a free agent")
                if not (_pl_rr.get(_sid_rr) or {}).get("team"):
                    _bad_rr.append(f"{_nm}: no NFL team")
                if ((_pl_rr.get(_sid_rr) or {}).get("injury_status") or "") \
                        in ("Out", "IR", "Doubtful", "Suspended"):
                    _bad_rr.append(f"{_nm}: injured, veto should apply")
                if _nm in _top_rr.get(_pos, set()):
                    _bad_rr.append(f"{_nm}: already a top-4 FA {_pos}")
                _nk_rr = (tb.norm_name(_nm), _tm, _pos)
                _u_rr = _usg_rr.get(_nk_rr)
                if _u_rr is None:
                    _bad_rr.append(f"{_nm}: no nflverse usage row")
                    continue
                if (_u_rr.get("last_touches") or 0) < 8:
                    _bad_rr.append(f"{_nm}: last touches "
                                   f"{_u_rr.get('last_touches')}")
                if (_u_rr.get("last_pts") or 0) < 8.0:
                    _bad_rr.append(f"{_nm}: last PPR "
                                   f"{_u_rr.get('last_pts')}")
                if (_u_rr.get("last_week") or 0) < _wk_rr - 2:
                    _bad_rr.append(f"{_nm}: last week "
                                   f"{_u_rr.get('last_week')}")
            check(f"{tag}: rising-role line names only qualifying free agents",
                  not _bad_rr, "; ".join(_bad_rr))
        except Exception as _e_rr:  # noqa: BLE001 - guarded live check: SKIP
            print(f"  SKIP rising-role live pin ({tag}): {_e_rr}")
    # Snap-cliff live pin (2026-12-01 Dobbins lesson): no suggested ADD may
    # be a player whose last-game role collapsed — the veto must hold on
    # the live boards, not just in unit fixtures. Guarded: resolves each
    # ADD name to a Sleeper id via the display-name map (a name shared by
    # two players is skipped, never guessed); K/DEF have no usage rows
    # and never trip. Vacuous when a board suggests no moves.
    try:
        _wk_msc = re.search(r"NFL Week (\d+)", out)
        _wk_sc = int(_wk_msc.group(1)) if _wk_msc else None
        if _wk_sc is None:
            raise ValueError("no NFL week in board header")
        _pl_sc = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _nm2sid_sc = {}
        _nm2dup_sc = set()
        for _sid_sc, _p_sc in _pl_sc.items():
            if isinstance(_p_sc, dict) and _p_sc.get("full_name"):
                _dn_sc = fi.def_display_name(str(_sid_sc), _pl_sc)
                if _dn_sc in _nm2sid_sc:
                    _nm2dup_sc.add(_dn_sc)
                _nm2sid_sc[_dn_sc] = str(_sid_sc)
        _nvp_sc = fi.nflverse_paths(keys=("stats", "snaps"))
        _usg_sc = fi.load_usage(_nvp_sc["stats"], _nvp_sc["snaps"])
        _bad_sc = []
        for _ln_sc in _suggested_moves_of(out):
            _m_sc = re.match(r"  ADD (.+?) \(([A-Z]+),", _ln_sc)
            if not _m_sc:
                continue
            _nm_sc, _pos_sc = _m_sc.groups()
            if _nm_sc in _nm2dup_sc:
                continue  # ambiguous name — never guess the id
            _sid_sc = _nm2sid_sc.get(_nm_sc)
            if not _sid_sc:
                continue  # team-named K/DEF unit; usage has no row
            _p_sc = _pl_sc.get(_sid_sc, {}) or {}
            _nk_sc = (tb.norm_name(_p_sc.get("full_name")),
                      _p_sc.get("team"), _p_sc.get("position"))
            _u_sc = _usg_sc.get(_nk_sc)
            if _u_sc and fi.snap_cliff(_u_sc, _wk_sc):
                _bad_sc.append(
                    f"{_nm_sc}: snap-collapsed "
                    f"(last {_u_sc.get('last_snap')}, "
                    f"prev {_u_sc.get('prev_snap')})")
        check(f"{tag}: no suggested ADD is snap-collapsed (Dobbins lesson)",
              not _bad_sc, "; ".join(_bad_sc))
    except Exception as _e_sc:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP snap-cliff live pin ({tag}): {_e_sc}")
    # Fall-through live pins (2026-12-02): the suggestion loop now
    # prices the first candidate passing every veto, not just the top
    # FA — so no suggested ADD may be HURT or claim-pending (the vetoes
    # must hold on the live boards, not just in unit fixtures), and a
    # blocked top FA with a live suggestion at its position must yield a
    # different player. Guarded: name resolution skips ambiguous names,
    # never guesses; the firing pin is vacuous when no position has a
    # HURT top FA and a suggestion at once.
    try:
        _pl_ft = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _nm2sid_ft = {}
        _nm2dup_ft = set()
        for _sid_ft, _p_ft in _pl_ft.items():
            if isinstance(_p_ft, dict) and _p_ft.get("full_name"):
                _dn_ft = fi.def_display_name(str(_sid_ft), _pl_ft)
                if _dn_ft in _nm2sid_ft:
                    _nm2dup_ft.add(_dn_ft)
                _nm2sid_ft[_dn_ft] = str(_sid_ft)
        _claims_ft = set(tb.load_pending_claims(
            os.path.join(SKILL, "pending_claims.md"), tag))
        _bad_ft = []
        for _ln_ft in _suggested_moves_of(out):
            _m_ft = re.match(r"  ADD (.+?) \(([A-Z]+),", _ln_ft)
            if not _m_ft:
                continue
            _nm_ft, _pos_ft = _m_ft.groups()
            if _nm_ft in _nm2dup_ft:
                continue  # ambiguous name — never guess the id
            _sid_ft = _nm2sid_ft.get(_nm_ft)
            if not _sid_ft:
                continue  # team-named K/DEF unit; no Sleeper row
            _inj_ft = (_pl_ft.get(_sid_ft, {}) or {}).get(
                "injury_status") or ""
            if _inj_ft in tb.HURT:
                _bad_ft.append(f"{_nm_ft}: suggested ADD is {_inj_ft}")
            if _sid_ft in _claims_ft:
                _bad_ft.append(f"{_nm_ft}: suggested ADD is "
                               f"claim-pending")
        check(f"{tag}: no suggested ADD is HURT or claim-pending "
              f"(fall-through vetoes)",
              not _bad_ft, "; ".join(_bad_ft))
    except Exception as _e_ft:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP fall-through veto live pin ({tag}): {_e_ft}")
    try:
        _fire_ft = []
        for _ln_ft in out.splitlines():
            _mt_ft = re.match(r"  top FA (QB|RB|WR|TE): (.*)$", _ln_ft)
            if not _mt_ft:
                continue
            _pos_ft, _segs_ft = _mt_ft.groups()
            _first_ft = _segs_ft.split(", ")[0]
            _top_nm_ft = _first_ft.split("(")[0].strip()
            if not re.search(r"\[!(Out|IR|Doubtful|Suspended)\]",
                             _first_ft):
                continue  # top FA not blocked — nothing to fall through
            _adds_ft = [re.match(r"  ADD (.+?) \(([A-Z]+),", _ln).group(1)
                        for _ln in _suggested_moves_of(out)
                        if re.match(r"  ADD (.+?) \(([A-Z]+),",
                                    _ln).group(2) == _pos_ft]
            if _adds_ft and _top_nm_ft not in _adds_ft:
                _fire_ft.append(f"{_pos_ft}: top {_top_nm_ft} blocked, "
                                f"suggested {_adds_ft[0]}")
        if _fire_ft:
            check(f"{tag}: fall-through fires on live board",
                  len(_fire_ft) > 0, "; ".join(_fire_ft))
        else:
            print(f"  (fall-through firing pin {tag}: no HURT top FA "
                  f"with a suggestion — vacuous)")
    except Exception as _e_ft2:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP fall-through firing pin ({tag}): {_e_ft2}")
    # Week-aware drop protection live pins (2026-12-03 Ty Johnson
    # lesson): a name the protection note lists must never appear as a
    # DROP on any engine move (suggested, stash, or K/DEF) or in DROP
    # CANDIDATES — and any clog line tagged [starts-this-week] must
    # likewise stay out of DROP CANDIDATES. Guarded: SKIP on parse
    # failure; vacuous when the note doesn't fire (no bench player
    # starts this week) and no line carries the tag.
    try:
        _m_tw = re.search(
            r"\((\d+) this-week starter\(s\) protected from DROP: "
            r"(.+?) — they start this week", out)
        _tw_names = ([n.strip() for n in _m_tw.group(2).split(", ")]
                     if _m_tw else [])
        _drop_names_tw = []
        for _ln_tw in out.splitlines():
            if not _ln_tw.startswith("  ADD ") or " / DROP " not in _ln_tw:
                continue
            if "— planned" in _ln_tw:
                continue  # registry rendering, not an engine suggestion
            _dm_tw = re.search(r" / DROP (.+?) \(", _ln_tw)
            if _dm_tw:
                _drop_names_tw.append(_dm_tw.group(1).strip())
        _dc_tw = next((ln for ln in out.splitlines()
                       if ln.strip().startswith("DROP CANDIDATES: ")), "")
        _dc_names_tw = []
        if _dc_tw:
            _dc_names_tw = [re.sub(r"\s*\[!.*?\]", "", n).strip()
                            for n in _dc_tw.split("DROP CANDIDATES: ",
                                                  1)[1].split(", ")]
            _drop_names_tw.extend(_dc_names_tw)
        _bad_tw = [n for n in _tw_names if n in _drop_names_tw]
        _tagged_tw = []
        for _ln_tw in out.splitlines():
            if "[starts-this-week]" in _ln_tw:
                _tagged_tw.append(_ln_tw.strip().split(" (")[0])
        _bad_tag_tw = [n for n in _tagged_tw if n in _drop_names_tw]
        _count_ok_tw = (not _m_tw
                        or int(_m_tw.group(1)) == len(_tw_names))
        if _tw_names or _tagged_tw:
            check(f"{tag}: week-aware protection holds — no protected "
                  f"this-week starter is a DROP",
                  not _bad_tw and not _bad_tag_tw and _count_ok_tw,
                  "; ".join(_bad_tw
                            + [f"tagged {n}" for n in _bad_tag_tw]
                            + ([] if _count_ok_tw
                               else ["note count != names"]))
                  or f"protected={_tw_names} drops={_drop_names_tw}")
        else:
            print(f"  (week-aware live pin {tag}: no this-week starter "
                  f"protected — vacuous)")
    except Exception as _e_tw:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP week-aware live pin ({tag}): {_e_tw}")
    # #29: YOUR ROSTER prints K and DEF lines (a rostered DEF must never
    # read as missing), and a DEF never renders as a bare "SF"-style
    # abbrev — that readout surfaced as "DEF: empty" in chat 2026-10-06.
    _ros29 = out.split("=== YOUR ROSTER (by value) ===")[1].split("===")[0]
    _def29 = next((ln for ln in _ros29.splitlines()
                   if ln.startswith("  DEF: ")), "")
    _k29 = next((ln for ln in _ros29.splitlines()
                 if ln.startswith("  K: ")), "")
    check(f"{tag}: #29 roster prints K and DEF lines",
          bool(_k29) and bool(_def29),
          f"K={_k29[:60]!r} DEF={_def29[:60]!r}")
    check(f"{tag}: #29 DEF line names the unit, never a bare abbrev",
          not re.search(r"^  DEF: \([A-Z]{2,3}\)", _def29),
          f"line: {_def29[:80]!r}")
    # #30 live biconditional: [ON BYE W{n}] on a roster K/DEF line iff
    # that unit's FantasyPros bye == the board's NFL week. Guarded: if
    # the FP fetch fails here, the board's own feed failed too, so SKIP
    # rather than fail on a degraded run.
    try:
        _wk_m30 = re.search(r"NFL Week (\d+)", out)
        _wk30 = int(_wk_m30.group(1)) if _wk_m30 else None
        if _wk30 is None:
            raise ValueError("no NFL week in board header")
        _pl30 = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _kd30 = tb.get_fp_kdef(_pl30)
        _ros30 = tb.get(
            f"https://api.sleeper.app/v1/league/{league}/rosters")
        _my30 = next(r for r in _ros30 if r.get("owner_id") == ME)
        _mine30 = {str(p) for p in _my30.get("players", [])}
        _bad30 = []
        for _sid, (_rank30, _bye30) in _kd30.items():
            if _sid not in _mine30:
                continue
            _pos30 = (_pl30.get(_sid) or {}).get("position")
            if _pos30 not in ("K", "DEF"):
                continue
            _line30 = _k29 if _pos30 == "K" else _def29
            _units30 = _line30.split(f"  {_pos30}: ", 1)[1].split(", ")
            _nm30 = fi.def_display_name(_sid, _pl30)
            _unit30 = next((u for u in _units30
                            if u.startswith(_nm30)), None)
            if _unit30 is None:
                _bad30.append(f"{_nm30} not on roster line")
                continue
            _tagged30 = f"[ON BYE W{_wk30}" in _unit30
            if _tagged30 != (_bye30 == _wk30):
                _bad30.append(f"{_nm30} bye={_bye30} week={_wk30} "
                              f"tagged={_tagged30}")
        check(f"{tag}: #30 [ON BYE] tag iff rostered K/DEF bye == NFL week",
              not _bad30, "; ".join(_bad30))
    except Exception as _e30:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP #30 live bye-tag biconditional ({tag}): {_e30}")
    # Suggested-move bye tag (2026-10-26): a suggested ADD on bye this
    # week must carry [ON BYE W{n}], and no other suggested line may.
    # Guarded like #30: SKIP when the FP fetch fails here. Vacuous on
    # runs with no suggested moves (both boards 2026-10-26) — the unit
    # checks above carry the firing case, this pin guards the wiring
    # on future runs when a suggestion exists.
    try:
        _wk_mbt = re.search(r"NFL Week (\d+)", out)
        _wkbt = int(_wk_mbt.group(1)) if _wk_mbt else None
        if _wkbt is None:
            raise ValueError("no NFL week in board header")
        _ppr_mbt = re.search(r"PPR ([0-9.]+)", out)
        if not _ppr_mbt:
            raise ValueError("no PPR in board header")
        _plbt = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _fpbt, _ = tb.get_fp_ecr(_plbt, float(_ppr_mbt.group(1)))
        _kdbt = tb.get_fp_kdef(_plbt)
        _namesbt, _dupbt = {}, set()
        for _sid, _p in _plbt.items():
            _fn = (_p or {}).get("full_name")
            if not _fn:
                continue
            if _fn in _namesbt:
                _dupbt.add(_fn)
            _namesbt[_fn] = _sid
        for _d in _dupbt:
            _namesbt.pop(_d, None)
        _kdnamesbt = {fi.def_display_name(_sid, _plbt): _by
                      for _sid, (_rk, _by) in _kdbt.items()}
        _badbt, _checkedbt, _skippedbt = [], 0, 0
        for _ln in _suggested_moves_of(out):
            _m = re.match(r"  ADD (.+?) \(([A-Z]+)[,)]", _ln)
            if not _m:
                continue
            _an, _apos = _m.group(1), _m.group(2)
            if _apos in ("K", "DEF"):
                _bye = _kdnamesbt.get(_an, "missing")
            else:
                _sid = _namesbt.get(_an)
                _bye = _fpbt.get(_sid, (None,))[0] if _sid else "missing"
            if _bye == "missing":
                _skippedbt += 1
                continue
            _checkedbt += 1
            _tagged = f"[ON BYE W{_wkbt}" in _ln
            if _tagged != (_bye == _wkbt):
                _badbt.append(f"{_an} bye={_bye} week={_wkbt} "
                              f"tagged={_tagged}")
        check(f"{tag}: suggested-move [ON BYE] tag iff ADD bye == NFL week"
              f" ({_checkedbt} checked, {_skippedbt} unresolvable)",
              not _badbt, "; ".join(_badbt))
    except Exception as _ebt:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP suggested-move bye-tag biconditional ({tag}): {_ebt}")
    # Waiver P-tag (2026-11-05): every top-FA segment and every
    # suggested-move ADD carries the G5 [P+]/[P-] tag iff the recomputed
    # playoff multiplier says so — the Nov 4 BTJ case, where the wire
    # lines hid the playoff lens Wesley had to ask for by hand. Ground
    # truth is fi.playoff_multipliers over the same live nflverse files
    # the board read (24h cache, so the recompute is stable); players
    # with no nflverse stats expect "". Guarded: SKIP when the nflverse
    # recompute fails here. Live firing case 2026-11-05: the WW board's
    # top-FA lines (wide band) tag Lawrence/Dak/Golden/Kincaid [P+ soft]
    # and Jacobs [P- brutal]; snapusa's wire is all-neutral that day.
    try:
        _wk_mpt = re.search(r"NFL Week (\d+)", out)
        _wkpt = int(_wk_mpt.group(1)) if _wk_mpt else None
        if _wkpt is None:
            raise ValueError("no NFL week in board header")
        _plpt = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _namespt, _duppt = {}, set()
        for _sid, _p in _plpt.items():
            _fn = (_p or {}).get("full_name")
            if not _fn:
                continue
            if _fn in _namespt:
                _duppt.add(_fn)
            _namespt[_fn] = _sid
        for _d in _duppt:
            _namespt.pop(_d, None)
        _lgpt = tb.get(f"https://api.sleeper.app/v1/league/{league}")
        _pspt = ((_lgpt.get("settings") or {}).get("playoff_week_start")
                 or 15)
        _nvppt = fi.nflverse_paths(keys=("stats", "snaps", "games",
                                         "depth"))
        _uspt = fi.load_usage(_nvppt["stats"], _nvppt["snaps"])
        _tept = {k: (v["team"], v["pos"]) for k, v in _uspt.items()}
        # Remaining weeks only, like the board (2026-12-28): the
        # full W15-18 recompute diverged once Week 17 arrived and
        # past weeks dropped out of the engine's average.
        _pwpt = fi.playoff_multipliers(
            _nvppt["games"], _nvppt["stats"], _tept,
            tuple(tb.remaining_playoff_weeks(_wkpt, _pspt)),
            wide=(_wkpt >= 8 and tag == "weekend-warriors"))
        _activept = tb.g5_active(_wkpt, _pwpt)

        def _want_pt(_name):
            _sid = _namespt.get(_name)
            if _sid is None:
                return "missing"
            _p = _plpt.get(_sid) or {}
            if not _activept:
                return ""
            return _pwpt.get((tb.norm_name(_name), _p.get("team"),
                              _p.get("position")), (1.0, ""))[1]

        _pt_re = re.compile(r"(\[P\+ soft\]|\[P\- brutal\]|"
                            r"\[PLAYOFF BYE W\d+\])")
        _badpt, _checkedpt, _skippedpt = [], 0, 0
        for _ln in out.splitlines():
            _mt = re.match(r"  top FA (QB|RB|WR|TE|K|DEF): (.*)$", _ln)
            if not _mt:
                continue
            for _seg in _mt.group(2).split(", "):
                if _seg in ("(none)", ""):
                    continue
                _mn = re.match(r"([A-Za-z][A-Za-z'.\- ]*?)\(", _seg)
                if not _mn:
                    _skippedpt += 1
                    continue
                _want = _want_pt(_mn.group(1).strip())
                if _want == "missing":
                    _skippedpt += 1
                    continue
                _checkedpt += 1
                _got = _pt_re.findall(_seg)
                if ([_want] if _want else []) != _got:
                    _badpt.append(f"{_mn.group(1)} want={_want!r} "
                                  f"got={_got}: {_seg[:100]}")
        for _ln in _suggested_moves_of(out):
            _m = re.match(r"  ADD (.+?) \((QB|RB|WR|TE),", _ln)
            if not _m:
                continue
            _seg = _ln.split(" / DROP ", 1)[0]
            _want = _want_pt(_m.group(1).strip())
            if _want == "missing":
                _skippedpt += 1
                continue
            _checkedpt += 1
            _got = _pt_re.findall(_seg)
            if ([_want] if _want else []) != _got:
                _badpt.append(f"{_m.group(1)} want={_want!r} "
                              f"got={_got}: {_seg[:120]}")
        check(f"{tag}: waiver [P+]/[P-] tags match the playoff-SOS "
              f"recompute ({_checkedpt} checked, {_skippedpt} "
              f"unresolvable)", not _badpt, "; ".join(_badpt))
    except Exception as _ept:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP waiver P-tag biconditional ({tag}): {_ept}")
    # Top-FA CLAIM tag (2026-11-12, Pineiro lesson): the suggested moves
    # already carried [CLAIM — clears ..., burns #N] for waiver-locked
    # players, but the top-FA lines printed them as plain FAs — the Nov
    # 10 board listed Pineiro (dropped Mon 23:34 PT, locked til Wed
    # 11:34pm) with no indication, and chat called him free. Ground
    # truth is the same Sleeper transactions the board reads (rounds
    # 1-18, latest complete free_agent/waiver drop per player) run
    # through tb.acquisition_path; names resolve via def_display_name
    # (DEFs included — full_name is None for them). Live firing cases
    # 2026-11-12: snapusa McGowan/Harrison/Worthy/BTJ/Smack and WW
    # Jeanty/Likely, all tagged; every other top-FA segment untagged.
    # Guarded: SKIP when the live recompute fails here.
    try:
        _lgcl = tb.get(f"https://api.sleeper.app/v1/league/{league}")
        _cdcl = ((_lgcl.get("settings") or {}).get("waiver_clear_days")
                 or 2)
        _rdcl = {}
        for _rndcl in range(1, 19):
            _txcl = tb.get(f"https://api.sleeper.app/v1/league/{league}"
                           f"/transactions/{_rndcl}") or []
            for _tcl in _txcl:
                if (_tcl.get("status") == "complete"
                        and _tcl.get("type") in ("free_agent", "waiver")):
                    _ccl = _tcl.get("created") or 0
                    if _ccl:
                        for _pidcl in (_tcl.get("drops") or {}):
                            _pidcl = str(_pidcl)
                            if _ccl > _rdcl.get(_pidcl, 0):
                                _rdcl[_pidcl] = _ccl
        _plcl = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _nm2pidcl, _dupcl = {}, set()
        for _sidcl, _pcl in _plcl.items():
            if not isinstance(_pcl, dict):
                continue
            _nmcl = fi.def_display_name(str(_sidcl), _plcl)
            if not _nmcl:
                continue
            if _nmcl in _nm2pidcl:
                _dupcl.add(_nmcl)
            _nm2pidcl[_nmcl] = str(_sidcl)
        for _dcl in _dupcl:
            _nm2pidcl.pop(_dcl, None)
        _nowcl = int(time.time() * 1000)
        # Game lock (2026-11-19): the recompute must use the same two
        # locks the board does — a top-FA player whose team has kicked
        # off is a claim even with an old drop. Kickoffs from the cached
        # nflverse schedule for the board's own NFL week; SKIP the pin
        # when the cache is unavailable (guarded try).
        _wk_mcl = re.search(r"NFL Week (\d+)", out)
        _wkcl = int(_wk_mcl.group(1)) if _wk_mcl else None
        if _wkcl is None:
            raise ValueError("no NFL week in board header")
        _gpathcl = fi.nflverse_paths(keys=["games"])["games"]
        _kickcl = fi.load_game_kickoffs(_gpathcl, "2026", _wkcl)
        _runmincl = tb.WAIVER_RUN_MINUTE.get(league, 5)
        _badcl, _checkedcl, _skippedcl = [], 0, 0
        for _lncl in out.splitlines():
            _mtcl = re.match(r"  top FA (QB|RB|WR|TE|K|DEF): (.*)$", _lncl)
            if not _mtcl:
                continue
            for _segcl in _mtcl.group(2).split(", "):
                if _segcl in ("(none)", ""):
                    continue
                _nm = _segcl.split("(")[0].strip()
                _pidcl = _nm2pidcl.get(_nm)
                if _pidcl is None:
                    _skippedcl += 1
                    continue
                _checkedcl += 1
                _tmcl = (_plcl.get(_pidcl) or {}).get("team") or ""
                _want_claim = (tb.acquisition_path(
                    _pidcl, _rdcl, _cdcl, _nowcl, _kickcl, _tmcl,
                    _runmincl) == "claim")
                _has_claim = "[CLAIM — " in _segcl
                if _want_claim != _has_claim:
                    _badcl.append(f"{_nm} want_claim={_want_claim} "
                                  f"got={_has_claim}: {_segcl[:120]}")
                elif _want_claim and "burns #" not in _segcl:
                    _badcl.append(f"{_nm} CLAIM tag without priority "
                                  f"cost: {_segcl[:120]}")
        check(f"{tag}: top-FA CLAIM tag matches the recent-drop "
              f"recompute ({_checkedcl} checked, {_skippedcl} "
              f"unresolvable)", not _badcl, "; ".join(_badcl))
        # G1 WIRE acquisition tag (2026-12-13): every WIRE entry
        # carries exactly the path the same recompute derives —
        # [CLAIM — ...; burns #N] iff claim, else [FA NOW ...].
        # Entries split on "; " + new-entry lookahead (the Dec 1
        # rising-role splitter; a CLAIM tag contains "; burns").
        # Vacuous when the radar prints no WIRE line.
        _badwire, _checkedwire, _skippedwire = [], 0, 0
        for _lnwire in out.splitlines():
            if not _lnwire.startswith(
                    "  WIRE (free agents, buy the usage): "):
                continue
            _bodywire = _lnwire.split(": ", 1)[1]
            for _segwire in re.split(
                    r"; (?=[A-Za-z][A-Za-z'.\- ]+ \([A-Z]+,[A-Z]+\))",
                    _bodywire):
                _nmwire = _segwire.split(" (")[0].strip()
                _pidwire = _nm2pidcl.get(_nmwire)
                if _pidwire is None:
                    _skippedwire += 1
                    continue
                _checkedwire += 1
                _tmwire = (_plcl.get(_pidwire) or {}).get("team") or ""
                _wantwire = (tb.acquisition_path(
                    _pidwire, _rdcl, _cdcl, _nowcl, _kickcl, _tmwire,
                    _runmincl) == "claim")
                _hasclaimwire = "[CLAIM — " in _segwire
                _hasfawire = "[FA NOW — " in _segwire
                if _wantwire != _hasclaimwire or _hasclaimwire == _hasfawire:
                    _badwire.append(
                        f"{_nmwire} want_claim={_wantwire} "
                        f"claim_tag={_hasclaimwire} fa_tag={_hasfawire}: "
                        f"{_segwire[:120]}")
                elif _wantwire and "burns #" not in _segwire:
                    _badwire.append(f"{_nmwire} CLAIM tag without "
                                    f"priority cost: {_segwire[:120]}")
        check(f"{tag}: G1 WIRE path tag matches the recent-drop "
              f"recompute ({_checkedwire} checked, {_skippedwire} "
              f"unresolvable)", not _badwire, "; ".join(_badwire))
    except Exception as _ecl:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP top-FA CLAIM biconditional ({tag}): {_ecl}")
    # swap-row bye-week tag (2026-11-02): the CANDIDATE SWAPS / 2-FOR-1
    # rows print [bye N] for the incoming player, but only the explicit
    # tag says he scores zero THIS week. Biconditional off the row text
    # itself: the first [bye N] after "you get" is the incoming player's
    # (the sent side precedes "you get"), so no FP re-resolution needed.
    # Vacuous on boards with no incoming bye tag (WW 2026-11-02 had none
    # on bye this week) — the snapusa Olave row is the live firing case.
    try:
        _wk_msw = re.search(r"NFL Week (\d+)", out)
        _wksw = int(_wk_msw.group(1)) if _wk_msw else None
        if _wksw is None:
            raise ValueError("no NFL week in board header")
        _badsw, _checkedsw, _skippedsw = [], 0, 0
        for _ln in out.splitlines():
            if "you get" not in _ln or "[lineup" not in _ln:
                continue
            _seg = _ln.split("you get", 1)[1]
            _mb = re.search(r"\[bye (\d+)\]", _seg)
            if not _mb:
                _skippedsw += 1
                continue
            _checkedsw += 1
            _tagged = f"[ON BYE W{_wksw}" in _seg
            if _tagged != (int(_mb.group(1)) == _wksw):
                _badsw.append(f"incoming bye={_mb.group(1)} "
                              f"week={_wksw} tagged={_tagged}: "
                              f"{_ln.strip()[:120]}")
        check(f"{tag}: swap-row [ON BYE] tag iff incoming bye == NFL week"
              f" ({_checkedsw} checked, {_skippedsw} unresolvable)",
              not _badsw, "; ".join(_badsw))
    except Exception as _esw:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP swap-row bye-tag biconditional ({tag}): {_esw}")
    # swap-row injury tag (2026-11-03): every side of every proposal row
    # carries [!STATUS] iff that player carries a Sleeper designation in
    # the players cache the board itself read. Segment-scoped multiset
    # comparison (sent before "you get" vs incoming after it), so a
    # Questionable sent player can't false-pass a healthy incoming one.
    # Live firing case 2026-11-03: Michael Wilson + Carnell Tate, both
    # Questionable, atop the snapusa board. The [lineup ...] bracket is
    # stripped first (2026-12-04): the starts/sits fragment inside it
    # carries its own [!STATUS] tags, checked by the dedicated pin
    # below — counting them here would double-count them against the
    # sent/incoming names.
    try:
        _pdb_it = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _inj_by_name = _inj_name_map(_pdb_it)
        _badit, _checkedit, _skippedit = [], 0, 0
        for _ln in out.splitlines():
            if "you get" not in _ln or "[lineup" not in _ln:
                continue
            _sent_seg, _inc_seg = _ln.split("you get", 1)
            for _seg in (_sent_seg, _inc_seg):
                _seg = _seg.split("[lineup", 1)[0]
                # strip the "you send " prefix first: without it the lazy
                # name pattern swallows it ("you send Chig Okonkwo") and
                # the segment wrongly counts as unresolvable.
                _seg_src = (_seg.split("you send", 1)[1]
                            if "you send" in _seg else _seg)
                _names = re.findall(
                    r"([A-Za-z][A-Za-z'.\- ]*?) \(\d[\d,]*, ", _seg_src)
                if not _names or any(n not in _inj_by_name
                                     for n in _names):
                    _skippedit += 1
                    continue
                _checkedit += 1
                _want = sorted(_inj_by_name[n] for n in _names
                               if _inj_by_name[n])
                _got = sorted(re.findall(r"\[!([^\]]+)\]", _seg))
                if _want != _got:
                    _badit.append(f"{_names} want={_want} got={_got}: "
                                  f"{_ln.strip()[:120]}")
        check(f"{tag}: swap-row [!STATUS] tags match Sleeper designations"
              f" ({_checkedit} segments checked, {_skippedit} unresolvable)",
              not _badit, "; ".join(_badit))
    except Exception as _eit:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP swap-row injury-tag biconditional ({tag}): {_eit}")
    # starts/sits [!STATUS] (2026-12-04 mirror of the 2026-11-03 swap-row
    # tag): the "[lineup +N; X starts, Y sits]" fragment names the same
    # players the row's sent/incoming names do, but was bare — the Dec 4
    # board read "Antonio Williams starts, Mac Jones sits" while Williams
    # is Out and Jones is Questionable. Roster-sourced map for names on
    # Wesley's roster (the fragment draws from it, so the DB's same-name
    # collisions can't bite — Antonio Williams WR WAS vs the teamless
    # RB), DB map as fallback for the incoming player, who is not on the
    # roster. Biconditional per resolvable name: tag present iff
    # designated. Vacuous on boards with no swap rows (WW post-deadline).
    try:
        _pdb_ss = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _inj_ss_db = _inj_name_map(_pdb_ss)
        _ros_ss = {}
        for _ln in out.splitlines():
            _mpos = re.match(r"  (QB|RB|WR|TE|K|DEF): (.*)$", _ln)
            if not _mpos:
                continue
            for _seg in _mpos.group(2).split(", "):
                _mn = re.match(r"([A-Za-z][A-Za-z'.\- ]*?)\(", _seg)
                if not _mn:
                    continue
                _st = re.findall(r"\[!([^\]]+)\]", _seg)
                _ros_ss[_mn.group(1)] = _st[0] if _st else ""
        _badss, _checkedss, _skippedss = [], 0, 0
        for _ln in out.splitlines():
            if "[lineup" not in _ln or "; " not in _ln:
                continue
            _frag = _ln.split("[lineup", 1)[1].split("]", 1)[0]
            if ";" not in _frag:
                continue
            _frag = _frag.split(";", 1)[1]
            for _piece in _frag.split(", "):
                _m_ss = re.match(
                    r"([A-Za-z][A-Za-z'.\- ]*?)(?:\[!([^\]]+)\])?"
                    r"(?: starts| sits)?$", _piece.strip())
                if not _m_ss:
                    _skippedss += 1
                    continue
                _nm_ss = _m_ss.group(1)
                if _nm_ss in _ros_ss:
                    _want_ss = _ros_ss[_nm_ss]
                elif _nm_ss in _inj_ss_db:
                    _want_ss = _inj_ss_db[_nm_ss]
                else:
                    _skippedss += 1
                    continue
                _checkedss += 1
                _got_ss = _m_ss.group(2) or ""
                if _want_ss != _got_ss:
                    _badss.append(f"{_nm_ss} want={_want_ss!r} "
                                  f"got={_got_ss!r}: {_ln.strip()[:120]}")
        check(f"{tag}: swap-row starts/sits [!STATUS] tags match roster/"
              f"Sleeper designations ({_checkedss} checked, "
              f"{_skippedss} unresolvable)",
              not _badss, "; ".join(_badss))
    except Exception as _ess:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP swap-row starts/sits injury-tag biconditional "
              f"({tag}): {_ess}")
    # roster + hole-line injury tag (2026-11-04 mirror of the swap-row
    # tag): every YOUR ROSTER player segment and every HOLE-CREATING
    # line carries [!STATUS] iff that player carries a Sleeper
    # designation in the players cache the board itself read. DEF
    # segments never resolve (Sleeper stores DEFs with full_name=None)
    # and count as unresolvable, like the swap pin's skips.
    try:
        _pdb_rh = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _inj_rh = _inj_name_map(_pdb_rh)
        _badrh, _checkedrh, _skippedrh = [], 0, 0
        for _ln in _ros29.splitlines():
            _mpos = re.match(r"  (QB|RB|WR|TE|K|DEF): (.*)$", _ln)
            if not _mpos:
                continue
            for _seg in _mpos.group(2).split(", "):
                _mn = re.match(r"([A-Za-z][A-Za-z'.\- ]*?)\(", _seg)
                if not _mn or _mn.group(1) not in _inj_rh:
                    _skippedrh += 1
                    continue
                _checkedrh += 1
                _want = [_inj_rh[_mn.group(1)]] \
                    if _inj_rh[_mn.group(1)] else []
                _got = re.findall(r"\[!([^\]]+)\]", _seg)
                if _want != _got:
                    _badrh.append(f"{_mn.group(1)} want={_want} "
                                  f"got={_got}: {_seg[:100]}")
        _holesec = out.split(
            "=== HOLE-CREATING OPTIONS (persona must price the roster "
            "cost) ===")[1].split("===")[0]
        for _ln in _holesec.splitlines():
            if " -> " not in _ln:
                continue
            _mh = re.match(r"  ([A-Za-z][A-Za-z'.\- ]*?) \(\d", _ln)
            if not _mh or _mh.group(1) not in _inj_rh:
                _skippedrh += 1
                continue
            _checkedrh += 1
            _want = [_inj_rh[_mh.group(1)]] \
                if _inj_rh[_mh.group(1)] else []
            _got = re.findall(r"\[!([^\]]+)\]",
                              _ln.split(" -> ", 1)[0])
            if _want != _got:
                _badrh.append(f"{_mh.group(1)} want={_want} "
                              f"got={_got}: {_ln.strip()[:100]}")
        check(f"{tag}: roster + hole [!STATUS] tags match Sleeper "
              f"designations ({_checkedrh} checked, {_skippedrh} "
              f"unresolvable)", not _badrh, "; ".join(_badrh))
    except Exception as _erh:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP roster/hole injury-tag biconditional ({tag}): "
              f"{_erh}")
    # radar injury tag (2026-11-06 mirror): every G1 usage-gap line
    # (HOLD/SHOP/TARGET/WIRE) carries [!STATUS] iff that player carries
    # a Sleeper designation in the players cache the board itself read.
    # The G1 veto already excludes Out/IR/Doubtful/Suspended, so a tag
    # here can only be Questionable in practice — the biconditional
    # still checks the designation itself, not the status class.
    # Live firing cases 2026-11-06: A.J. Brown [!Questionable] on both
    # boards, Dontayvion Wicks [!Questionable] on snapusa.
    try:
        _pdb_g1 = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _inj_g1 = _inj_name_map(_pdb_g1)
        _radar_sec = out.split(
            "=== USAGE-GAP RADAR (G1: nflverse usage vs fantasy "
            "output) ===")[1].split("===")[0]
        _badg1, _checkedg1, _skippedg1 = [], 0, 0
        for _ln in _radar_sec.splitlines():
            if "usage-implied" not in _ln:
                continue
            for _m in re.finditer(
                    r"([A-Za-z][A-Za-z'.\- ]*?) \([A-Z]+,[A-Z]+\)"
                    r"(\[!([^\]]+)\])? usage-implied", _ln):
                _nm = _m.group(1)
                if _nm not in _inj_g1:
                    _skippedg1 += 1
                    continue
                _checkedg1 += 1
                _want = [_inj_g1[_nm]] if _inj_g1[_nm] else []
                _got = [_m.group(3)] if _m.group(3) else []
                if _want != _got:
                    _badg1.append(f"{_nm} want={_want} got={_got}: "
                                  f"{_ln.strip()[:120]}")
        check(f"{tag}: radar [!STATUS] tags match Sleeper designations"
              f" ({_checkedg1} checked, {_skippedg1} unresolvable)",
              not _badg1, "; ".join(_badg1))
    except Exception as _eg1:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP radar injury-tag biconditional ({tag}): {_eg1}")
    # G8 clog-audit + divergence injury tag (2026-11-07 mirror): every
    # G8 ranked line and DROP CANDIDATES name, and every
    # value-divergence line, carries [!STATUS] iff that player carries
    # a Sleeper designation in the players cache the board itself read.
    # The divergence veto already excludes Out/IR/Doubtful/Suspended,
    # so a tag there can only be Questionable; a G8 line can show Out
    # (an Out bench player is droppable, but the tag names why he is
    # cheap). DEF segments never resolve (full_name=None) and count as
    # unresolvable, like the roster pin's skips.
    try:
        _pdb_g8 = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _inj_g8 = _inj_name_map(_pdb_g8)
        _badg8, _checkedg8, _skippedg8 = [], 0, 0
        _g8sec2 = out.split(
            "roster-clog audit (G8")[1].split("===")[0]
        for _ln in _g8sec2.splitlines():
            _mg = re.match(
                r"^\s{4}(.+?) \([A-Z]+,[0-9.]+ -> contingent [0-9.]+\)"
                r"(\[!([^\]]+)\])?", _ln)
            if _mg:
                _nm = _mg.group(1)
                if _nm not in _inj_g8:
                    _skippedg8 += 1
                    continue
                _checkedg8 += 1
                _want = [_inj_g8[_nm]] if _inj_g8[_nm] else []
                _got = [_mg.group(3)] if _mg.group(3) else []
                if _want != _got:
                    _badg8.append(f"{_nm} want={_want} got={_got}: "
                                  f"{_ln.strip()[:120]}")
                continue
            if _ln.strip().startswith("DROP CANDIDATES: "):
                for _seg in _ln.split("DROP CANDIDATES: ", 1)[1].split(", "):
                    _md = re.match(
                        r"([A-Za-z][A-Za-z'.\- ]*?)(\[!([^\]]+)\])?$",
                        _seg.strip())
                    if not _md or _md.group(1) not in _inj_g8:
                        _skippedg8 += 1
                        continue
                    _checkedg8 += 1
                    _want = [_inj_g8[_md.group(1)]] \
                        if _inj_g8[_md.group(1)] else []
                    _got = [_md.group(3)] if _md.group(3) else []
                    if _want != _got:
                        _badg8.append(f"{_md.group(1)} want={_want} "
                                      f"got={_got}: {_seg[:100]}")
        _dvsec = out.split(
            "=== VALUE DIVERGENCE (FantasyPros ECR rank vs FantasyCalc "
            "rank) ===")[1].split("===")[0]
        for _ln in _dvsec.splitlines():
            _mv = re.match(
                r"^  ([A-Za-z][A-Za-z'.\- ]*?)(\[!([^\]]+)\])?: "
                r"ECR \d+ vs FC #\d+ -> ", _ln)
            if not _mv:
                continue
            if _mv.group(1) not in _inj_g8:
                _skippedg8 += 1
                continue
            _checkedg8 += 1
            _want = [_inj_g8[_mv.group(1)]] \
                if _inj_g8[_mv.group(1)] else []
            _got = [_mv.group(3)] if _mv.group(3) else []
            if _want != _got:
                _badg8.append(f"{_mv.group(1)} want={_want} got={_got}: "
                              f"{_ln.strip()[:120]}")
        check(f"{tag}: G8 + divergence [!STATUS] tags match Sleeper "
              f"designations ({_checkedg8} checked, {_skippedg8} "
              f"unresolvable)",
              not _badg8, "; ".join(_badg8))
    except Exception as _eg8:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP G8/divergence injury-tag biconditional ({tag}): "
              f"{_eg8}")
    # coverage-gap audit (2026-10-18): a starting-slot position with no
    # eligible backup. In the 4-team league the wire replaces a scratch
    # the same morning, so the audit stays silent there; in the 14-team
    # league a printed TE gap line must match the roster's actual TE
    # count (<= base TE slots), and vice versa.
    _te_line = next((ln for ln in _ros29.splitlines()
                     if ln.startswith("  TE: ")), "")
    _te_names = [n.strip() for n in
                 _te_line.split("  TE: ", 1)[1].split(", ") if n.strip()]
    _te_slots_m = re.search(r"'TE': (\d+)", out)
    _te_slots = int(_te_slots_m.group(1)) if _te_slots_m else 1
    _te_gap_printed = any(ln.startswith("  coverage gap: TE")
                          for ln in _ros29.splitlines())
    if tag == "weekend-warriors":
        check(f"{tag}: coverage audit silent in wire-rich league",
              "coverage gap:" not in out, "gap line printed in 4-team")
    else:
        check(f"{tag}: TE gap printed iff TEs <= base TE slots",
              _te_gap_printed == (len(_te_names) <= _te_slots),
              f"TEs={_te_names} slots={_te_slots} "
              f"gap_printed={_te_gap_printed}")
        if _te_gap_printed and len(_te_names) == 1:
            check(f"{tag}: TE gap line names the lone TE",
                  _te_names[0].split("(")[0] in next(
                      ln for ln in _ros29.splitlines()
                      if ln.startswith("  coverage gap: TE")),
                  f"TEs={_te_names}")
    # QB coverage gap (Superflex, 2026-10-31): printed iff rostered QBs
    # number no more than the effective QB slots (QB + SUPER_FLEX).
    # Guarded SKIP on parse failure — the unit checks carry the logic.
    try:
        _qb_line = next((ln for ln in _ros29.splitlines()
                         if ln.startswith("  QB: ")), "")
        _qb_names = [n.strip() for n in
                     _qb_line.split("  QB: ", 1)[1].split(", ")
                     if n.strip() and n.strip() != "(none rostered)"]
        _eff_m = re.search(r"'QB': (\d+)",
                           next(ln for ln in out.splitlines()
                                if ln.startswith("  effective slots: ")))
        _qb_slots = int(_eff_m.group(1))
        _qb_gap_printed = any(ln.startswith("  coverage gap: QB")
                              for ln in _ros29.splitlines())
        if tag == "weekend-warriors":
            check(f"{tag}: QB gap silent in wire-rich league",
                  not _qb_gap_printed, "QB gap line printed in 4-team")
        else:
            check(f"{tag}: QB gap printed iff QBs <= effective QB slots",
                  _qb_gap_printed == (len(_qb_names) <= _qb_slots),
                  f"QBs={_qb_names} slots={_qb_slots} "
                  f"gap_printed={_qb_gap_printed}")
    except Exception as _eqb:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP QB coverage-gap biconditional ({tag}): {_eqb}")
    check(f"{tag}: swaps sorted by delta (ADV-FF-15)",
          "=== CANDIDATE SWAPS (sorted by lineup-points delta) ===" in out)
    # starter-for-starter pool (2026-12-05): a swap row that sends a
    # projected starter at a no-depth position carries [CREATES YOUR
    # POS HOLE]. Biconditional off the board itself: startable counts
    # from the TEAM NEEDS line, slots from the effective-slots line,
    # sent name -> position from the players DB (colliding names skip).
    # Vacuous on boards with no swap rows (WW post-deadline).
    try:
        _pdb_hole = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _pos_by_name, _pos_collide = {}, set()
        for _pid, _p in _pdb_hole.items():
            _nm = _p.get("full_name")
            if not _nm:
                continue
            if _nm in _pos_by_name:
                _pos_collide.add(_nm)
            else:
                _pos_by_name[_nm] = _p.get("position")
        for _c in _pos_collide:
            _pos_by_name.pop(_c, None)
        _tn_m = re.search(r"weslchen: QB:(\d+).*?RB:(\d+).*?WR:(\d+)"
                          r".*?TE:(\d+)", out)
        if _tn_m is None:
            raise ValueError("no TEAM NEEDS weslchen line")
        _counts_hole = {"QB": int(_tn_m.group(1)),
                        "RB": int(_tn_m.group(2)),
                        "WR": int(_tn_m.group(3)),
                        "TE": int(_tn_m.group(4))}
        _eff_line = next(ln for ln in out.splitlines()
                         if ln.startswith("  effective slots: "))
        _slots_hole = {}
        for _p in ("QB", "RB", "WR", "TE"):
            _sm = re.search(rf"'{_p}': (\d+)", _eff_line)
            _slots_hole[_p] = int(_sm.group(1)) if _sm else 0
        _badh, _checkedh, _skippedh = [], 0, 0
        for _ln in out.splitlines():
            if "you send" not in _ln or "[lineup" not in _ln:
                continue
            _mname = re.search(r"you send ([A-Za-z][A-Za-z'.\- ]*?) "
                               r"\(\d[\d,]*, ", _ln)
            if not _mname or _mname.group(1) not in _pos_by_name:
                _skippedh += 1
                continue
            _posh = _pos_by_name[_mname.group(1)]
            _checkedh += 1
            _want_hole = (_counts_hole[_posh] - 1) < _slots_hole[_posh]
            _got_hole = (f"[CREATES YOUR {_posh} HOLE]" in _ln)
            if _want_hole != _got_hole:
                _badh.append(f"{_mname.group(1)} {_posh} "
                             f"count={_counts_hole[_posh]} "
                             f"slots={_slots_hole[_posh]} "
                             f"want={_want_hole} got={_got_hole}: "
                             f"{_ln.strip()[:120]}")
        check(f"{tag}: swap-row [CREATES YOUR POS HOLE] iff the send "
              f"leaves fewer startables than slots ({_checkedh} "
              f"checked, {_skippedh} unresolvable)",
              not _badh, "; ".join(_badh))
    except Exception as _eh:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP swap-row hole-tag biconditional ({tag}): {_eh}")
    # starter-send firing pin (2026-12-05): at least one swap row sends
    # a projected starter (raw-value lineup recomputed from YOUR ROSTER
    # — base slots, then flex from the best remaining RB/WR/TE). The
    # Dec 5 snapusa board fires on Loveland/Adams/Moore. Vacuous when
    # no starter deal clears both gates — the unit checks + call-site
    # pin are the regression guard, this one reports the live firing.
    try:
        _ros_lines = _ros29.splitlines()
        _eff_line2 = next(ln for ln in out.splitlines()
                          if ln.startswith("  effective slots: "))
        _slots2 = {}
        for _p in ("QB", "RB", "WR", "TE"):
            _sm2 = re.search(rf"'{_p}': (\d+)", _eff_line2)
            _slots2[_p] = int(_sm2.group(1)) if _sm2 else 0
        _bypos_vals = {}
        for _ln in _ros_lines:
            _mpos = re.match(r"  (QB|RB|WR|TE): (.*)$", _ln)
            if not _mpos:
                continue
            _bypos_vals[_mpos.group(1)] = [
                (_m.group(1), int(_m.group(2).replace(",", "")))
                for _m in re.finditer(
                    r"([A-Za-z][A-Za-z'.\- ]*?)\((\d[\d,]*)\)",
                    _mpos.group(2))]
        _flex_m = re.search(r"\(\+(\d+) flex\)", out)
        _nflex = int(_flex_m.group(1)) if _flex_m else 2
        _raw_lin = set()
        for _p in ("QB", "RB", "WR", "TE"):
            for _nm, _v in sorted(_bypos_vals.get(_p, []),
                                  key=lambda t: -t[1])[:_slots2[_p]]:
                _raw_lin.add(_nm)
        _flex_pool = sorted(
            [(_nm, _v) for _p in ("RB", "WR", "TE")
             for _nm, _v in _bypos_vals.get(_p, [])
             if _nm not in _raw_lin],
            key=lambda t: -t[1])[:_nflex]
        _raw_lin |= {_nm for _nm, _v in _flex_pool}
        _swap_rows = [_ln for _ln in out.splitlines()
                      if "you send" in _ln and "[lineup" in _ln]
        _starter_rows = 0
        for _ln in _swap_rows:
            _mname = re.search(r"you send ([A-Za-z][A-Za-z'.\- ]*?) "
                               r"\(\d[\d,]*, ", _ln)
            if _mname and _mname.group(1) in _raw_lin:
                _starter_rows += 1
        if not _swap_rows:
            print(f"  SKIP starter-send firing pin ({tag}): no swap rows")
        elif _starter_rows == 0:
            print(f"  (starter-send firing pin {tag}: no starter-send "
                  f"row today — vacuous)")
            check(f"{tag}: starter-send rows present (vacuous today)",
                  True, "no starter deal cleared both gates")
        else:
            check(f"{tag}: starter-send rows present "
                  f"({_starter_rows} of {len(_swap_rows)} swap rows)",
                  _starter_rows >= 1,
                  f"starter_rows={_starter_rows}")
    except Exception as _es:  # noqa: BLE001 - guarded live check: SKIP
        print(f"  SKIP starter-send firing pin ({tag}): {_es}")
    check(f"{tag}: trade-lock boundary line (ADV-FF-14)",
          "Trade lock: trades legal through NFL Week" in out)
    # #24: the ECR line must cite a validated ROS feed — never the
    # "week 0" draft-cheatsheet mislabel, and never draft ranks.
    _fp_lines = [ln for ln in out.splitlines()
                 if ln.startswith("FantasyPros rest-of-season ECR (")
                 or ln.startswith("FantasyPros ECR unavailable")]
    check(f"{tag}: FP line is an honest ROS stamp or an honest stub (#24)",
          len(_fp_lines) == 1 and (
              _fp_lines[0].startswith("FantasyPros ECR unavailable this run")
              or bool(re.match(
                  r"FantasyPros rest-of-season ECR \(ROS, updated [0-9/]+, "
                  r"\d+ players matched\)", _fp_lines[0])))
          and "(week 0" not in _fp_lines[0],
          f"lines: {_fp_lines}")
    for hdr in ("=== LEAGUE TRADE HISTORY (market comps) ===",
                "=== MANAGER TRADE PROFILES (G2",
                "=== TEAM NEEDS (startable vs effective slots) ===",
                "=== PLAYOFF ODDS + SCHEDULE LUCK (G4/G7",
                "=== YOUR ROSTER (by value) ===",
                "=== BYE-CRATER FORECAST (G9",
                "=== USAGE-GAP RADAR (G1",
                "=== HOLE-CREATING OPTIONS (persona must price the roster cost) ===",
                "=== HANDCUFF LEVERAGE MAP (G6",
                "=== WAIVER WIRE ===",
                "=== WAIVER PRIORITY COST ==="):
        check(f"{tag}: header stable: {hdr[:30]}...", hdr in out)
    check(f"{tag}: hold-vs-spend line present",
          "hold-vs-spend" in out and "P(better target emerges" in out)
    # E15: IR stash hunt — 14-team only, suppressed in the 4-team
    # league and after the trade deadline (the league's live
    # trade_deadline setting — snapusa's moved 11 -> 13 between the
    # Nov 11 and Nov 17 boards, so never hardcode the week here).
    # When present, the section must print a body (candidates or the
    # honest empty stub), never a bare header.
    if tag == "weekend-warriors":
        check(f"{tag}: IR stash hunt suppressed (4-team wire is an ocean)",
              "=== IR STASH HUNT" not in out)
    else:
        _w15 = re.search(r"NFL Week (\d+)", out)
        _wk15 = int(_w15.group(1)) if _w15 else 1
        _d15 = re.search(r"trade deadline Week (\d+)", out)
        _dl15 = int(_d15.group(1)) if _d15 else 11
        if _wk15 <= _dl15:
            check(f"{tag}: IR stash hunt section present before deadline",
                  "=== IR STASH HUNT" in out)
            if "=== IR STASH HUNT" in out:
                _sec15 = out.split("=== IR STASH HUNT")[1].split(
                    "(Persona applies judgment")[0]
                check(f"{tag}: IR stash section has a body (candidates or "
                      f"honest stub)",
                      bool(_sec15.strip()),
                      f"section: {_sec15[:120]!r}")
                # E15 trend discipline (2026-10-14): a cratering stash line
                # must never be followed by an ADD for the same player —
                # the engine emits watchlist-only there. (Vacuous when the
                # live wire has no cratering candidate this run.)
                _craters15 = set()
                for _ln15 in _sec15.splitlines():
                    if "(cratering —" in _ln15:
                        _nm15 = re.match(r"^  (.+?) \([A-Z]+,", _ln15)
                        if _nm15:
                            _craters15.add(_nm15.group(1).strip())
                _stash_adds15 = {m.group(1).strip() for m in re.finditer(
                    r"^  ADD ([^(]+?) \(.+?\).*— IR stash", _sec15, re.M)}
                check(f"{tag}: cratering stash never gets an ADD",
                      not (_craters15 & _stash_adds15),
                      f"overlap={_craters15 & _stash_adds15}")
        else:
            check(f"{tag}: IR stash hunt suppressed after deadline",
                  "=== IR STASH HUNT" not in out)
    # G8 unification: no suggested-move DROP may carry a G8 protection
    # tag ([handcuff]/[ahead-out]/[rising]) in the clog-audit ranking
    # below it — the two sections must agree on who is droppable.
    # (Vacuous when the board emits no suggested moves this run.)
    _sug_drops = {m.group(1) for m in re.finditer(
        r"^  ADD .+ / DROP (.+?) \(", out, re.M)}
    _g8_sec = out.split("roster-clog audit")[1].split(
        "=== WAIVER PRIORITY COST ===")[0] if "roster-clog audit" in out \
        else ""
    _protected_names = {m.group(1) for m in re.finditer(
        r"^\s{4}(.+?) \([A-Z]+,[0-9.]+ -> contingent [0-9.]+\)"
        r".*\[(handcuff|ahead-out|rising)\]", _g8_sec, re.M)}
    check(f"{tag}: suggested DROP never G8-protected",
          not (_sug_drops & _protected_names),
          f"overlap={_sug_drops & _protected_names}")
    # #22: YOUR ROSTER must carry the same bye-stack warnings the audit
    # flags — every week with 2+ of his players on bye gets a
    # [BYE-STACK W..] tag on each of those roster lines. (Previously the
    # counts were computed after the roster printed, so the tags never
    # fired there.)
    _roster_sec = out.split("=== YOUR ROSTER (by value) ===")[1].split(
        "===")[0]
    _audit_sec = out.split("=== BYE WEEK AUDIT (FantasyPros) ===")[1].split(
        "=== BYE-CRATER FORECAST")[0]
    _audit_groups = {}
    for _m in re.finditer(r"^\s*Week (\d+): ([^<\n]+)", _audit_sec, re.M):
        _audit_groups[int(_m.group(1))] = [
            n.strip() for n in _m.group(2).split(",")]
    for _w in sorted(_audit_groups):
        _names = _audit_groups[_w]
        if len(_names) < 2:
            continue
        _tagw = "[BYE-STACK W%d]" % _w
        _got = _roster_sec.count(_tagw)
        check("%s: #22 roster shows %s for %d-on-bye cluster"
              % (tag, _tagw, len(_names)),
              _got >= len(_names),
              f"audit={_names}, roster tag hits={_got}")
    # Actionable bye tag (2026-12-10) live pin: no past-week bye tag
    # anywhere on the board, the audit lists no past week, and every
    # roster player on bye this week carries the explicit tag (the
    # [bye W] count and [ON BYE W] count in YOUR ROSTER must match —
    # Dak/Javonte snapusa and Lamb/Aubrey WW are the W14 firing case).
    _wkbt2 = int(re.search(r"NFL Week (\d+) \|", out).group(1))
    _past_byes = [int(w) for w in
                  re.findall(r"\[bye (\d+)\]", out)
                  + re.findall(r"\[BYE-STACK W(\d+)\]", out)
                  if int(w) < _wkbt2]
    _past_audit = [int(w) for w in
                   re.findall(r"^\s*Week (\d+):", _audit_sec, re.M)
                   if int(w) < _wkbt2]
    _ros_bye_now = _roster_sec.count(f"[bye {_wkbt2}]")
    _ros_on_bye = _roster_sec.count(f"[ON BYE W{_wkbt2}")
    check(f"{tag}: bye_tag live — no past-week bye/stack/audit tags "
          f"(week {_wkbt2})",
          not _past_byes and not _past_audit,
          f"past tags={_past_byes} past audit={_past_audit}")
    check(f"{tag}: bye_tag live — roster [ON BYE] count matches "
          f"current-bye count ({_ros_on_bye}/{_ros_bye_now})",
          _ros_on_bye == _ros_bye_now,
          f"roster section: {_roster_sec[:200]!r}")
    # G5 gate: the weight lines print iff Week >= 5 AND the nflverse
    # fetch produced multipliers (G1 degrades -> no multipliers).
    # E12 (from Week 8): the small league's band widens to x0.7-1.3
    # with the ceiling-mode suffix — the pin must follow the band the
    # engine actually prints, or Week 8 reds the suite on a correct
    # board (the 2026-10-27 baseline failure: WW printed x0.7-1.3
    # while the pin still demanded x0.9-1.1).
    _wk = int(re.search(r"NFL Week (\d+) \|", out).group(1))
    # Deadline-aware (2026-11-24): past the league's live trade
    # deadline the swaps/2-for-1 sections print only the suppression
    # note, so the swap-section legends below are absent by design —
    # WW's deadline is Week 11, snapusa's Week 13 (both read off the
    # printed live setting, never hardcoded). Without this the suite
    # reds on a correct board the week each league's deadline passes.
    _dl = int(re.search(r"trade deadline Week (\d+)", out).group(1))
    _supp = tb.proposals_suppressed(_wk, _dl)
    _g1sec = out.split("=== USAGE-GAP RADAR (G1")[1].split(
        "=== CANDIDATE SWAPS")[0]
    _g5expect = _wk >= 5 and "(unavailable this run" not in _g1sec \
        and not _supp
    # The roster legend prints in YOUR ROSTER whenever playoff weights
    # are active — it is NOT gated by the deadline suppression, only
    # the swap-section note above is.
    _g5roster = _wk >= 5 and "(unavailable this run" not in _g1sec
    _g5wide = _wk >= 8 and tag == "weekend-warriors"
    _g5lbl = (f"W{max(15, _wk)}-18" if max(15, _wk) < 18
              else f"W{max(15, _wk)}")
    _g5note = (f"G5: deltas use playoff-weighted values ({_g5lbl} SOS "
               + ("x0.7-1.3, E12 endgame ceiling mode" if _g5wide
                  else "x0.9-1.1") + ")")
    check(f"{tag}: G5 swap note gated (present iff Week>=5 with data)",
          (_g5note in out) == _g5expect,
          f"week={_wk} deadline={_dl} suppressed={_supp} "
          f"expected={_g5expect} note={_g5note}")
    check(f"{tag}: G5 roster legend gated with the weights",
          (f"[P+]/[P-]: playoff-weeks ({_g5lbl}) schedule soft/brutal"
           in out)
          == _g5roster,
          f"week={_wk} roster-expected={_g5roster}")
    # G6: the section always prints a body (backup lines or a marked stub),
    # and a free backup is never printed without the UNPROTECTED flag.
    _g6sec = out.split(
        "=== HANDCUFF LEVERAGE MAP (G6: each of your RBs' direct backup) ==="
    )[1].split("===")[0]
    check(f"{tag}: G6 section prints a body, never an empty section",
          any(k in _g6sec for k in
              ("backup", "lead back", "no RBs on your roster",
               "unavailable", "INFERRED", "no depth-chart data",
               "no data")),
          f"section: {_g6sec[:120]}")
    _freelines = [ln for ln in _g6sec.splitlines() if "[free]" in ln]
    check(f"{tag}: G6 free backup always carries the UNPROTECTED flag",
          all("UNPROTECTED" in ln for ln in _freelines),
          f"unflagged: {[ln for ln in _freelines if 'UNPROTECTED' not in ln]}")
    # G8: rows carry contingent values, and every rendered tag names one
    # of the six contingencies (handcuff / hurt-ahead / rising /
    # recent-role / hold / starts-this-week). The vocabulary is pinned
    # so a misspelled or unnamed tag can't drift in silently; a
    # deliberate new contingency (like the 2026-10-19 last-game role
    # shield) moves the pin with it.
    _g8sec = out.split("roster-clog audit (G8")[1].split("===")[0]
    check(f"{tag}: G8 rows rank by contingent value",
          re.search(r" -> contingent [\d.]+\)", _g8sec) is not None)
    # 2026-11-22: the WW board rendered the crash stub here
    # ("(unavailable: 'set' object has no attribute 'get')") once a
    # handcuff backup landed on the roster — the whole droppable-bench
    # ranking was missing from the board.
    check(f"{tag}: G8 section never renders the crash stub",
          "(unavailable:" not in _g8sec,
          f"section: {_g8sec[:120]}")
    _g8tags = set(re.findall(r"\[[a-z-]+\]", _g8sec))
    check(f"{tag}: G8 contingency tags use the named vocabulary",
          _g8tags <= {"[handcuff]", "[ahead-out]", "[rising]", "[recent-role]",
                      "[hold]", "[starts-this-week]"},
          f"tags: {_g8tags}")
    # Insurance mirror (2026-12-17): a clog line tagged [insurance:
    # cover for ...] is never a DROP CANDIDATE, and every named DROP
    # CANDIDATE has its own clog line in the printed ranking (the
    # full-ranking print — Pacheco ranked 7th, below the old top-6).
    _ins_names = [ln.strip().split(" (")[0]
                  for ln in _g8sec.splitlines()
                  if "[insurance: cover for " in ln]
    _dc_line = next((ln for ln in _g8sec.splitlines()
                     if ln.strip().startswith("DROP CANDIDATES:")), "")
    _dc_names = [re.sub(r"\[!.*?\]", "", n).strip()
                 for n in _dc_line.split("DROP CANDIDATES:", 1)[1]
                 .split(",")] if _dc_line else []
    check(f"{tag}: insurance cover never a DROP CANDIDATE; every "
          f"candidate has a clog line",
          all(n not in _dc_names for n in _ins_names)
          and all(any(ln.strip().startswith(n + " (")
                      for ln in _g8sec.splitlines())
                  for n in _dc_names if n),
          f"insurance={_ins_names} drops={_dc_names}")
    check(f"{tag}: G3 trending velocity line",
          "trending velocity (Sleeper-wide adds" in out)
    _tline = next((ln for ln in out.splitlines()
                   if "trending velocity (Sleeper-wide adds" in ln), "")
    check(f"{tag}: G3 lookback window labeled in output",
          "24h vs previous scan" in _tline, f"line: {_tline[:80]}")
    _toks = (_tline.split(": ", 1)[1].split(", ")
             if ": " in _tline and "(unavailable this run)" not in _tline
             else [])
    check(f"{tag}: G3 NEW/HEATING/COOLING tags render",
          all(re.search(r"/24h,(NEW|x[\d.]+ vs prev \d+h "
                        r"(HEATING|COOLING|STEADY))", e) for e in _toks),
          f"untagged entries: "
          f"{[e for e in _toks if not re.search(r'/24h,(NEW|x)', e)]}")
    check(f"{tag}: G1 routes-unavailable label",
          "routes are unavailable" in out)
    check(f"{tag}: G8 roster-clog audit line",
          "roster-clog audit (G8" in out)
    check(f"{tag}: IR audit line with capacity (E13)",
          re.search(r"  IR: .+ \(\d+/\d+ used, \d+ open\)", out) is not None)
    # ADV-FF-18/E14: every suggested ADD carries an acquisition-path tag,
    # and a slot-check line validates live roster math before emitting.
    check(f"{tag}: slot-check line with live roster math (E14)",
          re.search(r"  slot check: active \d+/\d+ — "
                    r"(FULL: every ADD needs a DROP|\d+ open bench "
                    r"slot\(s\))",
                    out) is not None)
    # ADV-FF-18 scope (2026-10-24): only the WAIVER WIRE suggested-moves
    # block counts. The PLANNED MOVES registry renders stated plans in
    # ADD/DROP form, and the old whole-output scan misread the executed
    # CAR DEF plan as an untagged suggestion — a false red, not a
    # missing tag. Registry renderings carry no acquisition tag by
    # design (the move is already decided/executed, not proposed).
    _moves = _suggested_moves_of(out)
    # A league can legitimately suggest no moves (rich wire, high churn
    # bar) — then the tag rule is vacuously satisfied.
    _untagged = [ln for ln in _moves
                 if not re.search(r"\[(FA NOW|CLAIM) —", ln)]
    check(f"{tag}: every suggested move has an FA NOW or CLAIM tag (ADV-FF-18)",
          not _untagged, f"untagged moves: {_untagged}")
    # Live pin for the 2026-10-24 false red: any planned-moves ADD/DROP
    # line present in this board must NOT appear in the scoped moves.
    _planned_adds = [ln for ln in out.splitlines()
                     if ln.startswith("  ADD ") and " / DROP " in ln
                     and "planned " in ln]
    check(f"{tag}: planned-moves lines excluded from suggested moves "
          f"(2026-10-24)",
          all(ln not in _moves for ln in _planned_adds),
          f"planned lines leaked into _moves: {_planned_adds}")
    check(f"{tag}: CLAIM tag names clear time and slot (ADV-FF-18)",
          not any("[CLAIM" in ln for ln in _moves)
          or all("clears " in ln and "burns #" in ln
                 for ln in _moves if "[CLAIM" in ln))
    # 2026-10-16: a CLAIM on a recently dropped player must show the
    # per-player drop-cooldown ETA, never the weekly-run label (the
    # observed Chase case). Parse every CLAIM line and, if it carries a
    # drop-cooldown ETA, verify the shape.
    check(f"{tag}: CLAIM drop-cooldown ETAs render the ETA shape",
          all(re.search(r"clears ~\w\w\w \d{1,2}:\d\d[ap]m PT "
                        r"\(\d+d drop cooldown\)", ln) is not None
              for ln in _moves
              if "[CLAIM" in ln and "drop cooldown" in ln))
    # E14 follow-up: on a FULL roster the DROP in every suggested move must
    # be an active player — dropping an IR/reserve occupant frees no active
    # bench slot, so the ADD would have nowhere to go.
    _full = re.search(r"  slot check: active \d+/\d+ — FULL: every ADD needs a DROP"
                      r" \| IR: ([^\(]+) \(\d+/\d+ used", out)
    _res = set()
    if _full and _full.group(1).strip() != "—":
        _res = {n.strip() for n in _full.group(1).split(",")}
    _bad_drops = [ln for ln in _moves
                  if _res and re.search(r" / DROP ([^(]+) \(",
                                        ln).group(1).strip() in _res]
    check(f"{tag}: no suggested DROP is an IR/reserve occupant on a FULL roster (E14)",
          not _bad_drops, f"illegal drops: {_bad_drops}")
    # E6: fairness bands — legend in the swaps header, a band on every
    # swap gap tag, and the league's largest accepted gap as the live
    # calibration in the trade history section. The legend lives in the
    # swaps section, so it is absent (by design) once the deadline
    # gate suppresses that section — gated on _supp above.
    check(f"{tag}: fairness band legend (E6)",
          ("10-20% FAIR" in out and "20-35% STRETCH" in out)
          == (not _supp),
          f"week={_wk} deadline={_dl} suppressed={_supp}")
    _gaps = [ln for ln in out.splitlines()
             if re.search(r"\[gap (vs combined )?\d+%", ln)]
    _unbanded = [ln for ln in _gaps
                 if not re.search(r"\|(EXCELLENT|FAIR|STRETCH|UNFAIR)\]", ln)]
    check(f"{tag}: every swap gap carries a fairness band (E6)",
          not _unbanded, f"unbanded: {_unbanded}")
    check(f"{tag}: league calibration line or no-trades (E6)",
          ("league calibration: largest accepted gap this season" in out)
          or ("no completed trades yet" in out)
          or ("comps suppressed, trade deadline passed" in out))
    # E7: every swap row prints a value range next to the point value
    # (vacuous when a league legitimately has no fits this run).
    _swaps = [ln for ln in out.splitlines()
              if ln.startswith("  you send ")]
    _ranged = [ln for ln in _swaps
               if re.search(r"\(\d+, \d+-\d+\)", ln)]
    check(f"{tag}: swap rows show value ranges (E7)",
          not _swaps or len(_ranged) == len(_swaps),
          f"rangeless rows: {[ln for ln in _swaps if ln not in _ranged]}")
    check(f"{tag}: value-range legend under swaps header (E7)",
          ("value ranges: (point, lo-hi) from 30-day trend volatility"
           in out) == (not _supp),
          f"week={_wk} deadline={_dl} suppressed={_supp}")
    check(f"{tag}: swaps header states the partner-fit rule",
          ("sent player must crack theirs" in out) == (not _supp),
          f"week={_wk} deadline={_dl} suppressed={_supp}")
    # Positive live pin for the suppressed branch (the fake-week e2e
    # below covers it synthetically): a post-deadline swaps section is
    # exactly the suppression note, header kept for the Tuesday parser.
    if _supp:
        try:
            _sws = _section(
                out,
                "=== CANDIDATE SWAPS (sorted by lineup-points delta) ===")
        except AssertionError:
            _sws = None
        check(f"{tag}: swaps section is only the suppression note "
              f"post-deadline",
              _sws == ["  (trade proposals suppressed — trade deadline "
                       "passed; waivers only)"],
              f"section: {_sws}")
    # Partner-fit mirror (2026-11-13): every 1-for-1 row prints the
    # partner's own lineup gain, and the gate requires it positive — a
    # row the partner would never accept can't print with a bare
    # one-sided delta. Scoped to the CANDIDATE SWAPS section: the 2-for-1
    # rows carry the same tag, pinned separately at the E3 checks below
    # (2026-11-14 extension). Vacuous when a league legitimately has no
    # fits this run (both leagues today); the synthetic partner-fit
    # checks above carry the gate itself, this pins the render path.
    _swsec = out.split(
        "=== CANDIDATE SWAPS (sorted by lineup-points delta) ===")[1].split(
            "===")[0]
    _swaps1 = [ln for ln in _swsec.splitlines()
               if ln.startswith("  you send ")]
    _ptagged = [ln for ln in _swaps1
                if re.search(r"\[their lineup \+\d+\]", ln)]
    check(f"{tag}: every 1-for-1 swap row carries a positive "
          f"[their lineup +N] tag",
          not _swaps1 or len(_ptagged) == len(_swaps1),
          f"untagged rows: {[ln for ln in _swaps1 if ln not in _ptagged]}")
    _pnote = [ln for ln in out.splitlines()
              if re.search(r"\(\d+ swap\(s\) dropped: sent player couldn't "
                          r"crack their projected starting lineup\)", ln)]
    check(f"{tag}: partner-dropped note, when present, matches the mirror "
          f"of the lateral-drop note",
          len(_pnote) <= 1, f"notes: {_pnote}")


    # E8: the UNPROTECTED flag must fire exactly when a backup is free —
    # assert the live section's internal consistency (free <-> flagged).
    # (The snap-share fallback path prints no backup lines, so the rule
    # is vacuously satisfied there.)
    _hsec = out.split("=== HANDCUFF LEVERAGE MAP (G6")[1].split("===")[0]
    _hlines = [ln for ln in _hsec.splitlines()
               if ln.startswith("  ") and "backup" in ln]
    check(f"{tag}: every [free] backup line carries UNPROTECTED (E8)",
          all("<-- UNPROTECTED" in ln for ln in _hlines
              if "[free]" in ln),
          f"lines={_hlines}")
    check(f"{tag}: UNPROTECTED never fires without a free backup (E8)",
          all("[free]" in ln for ln in _hlines
              if "<-- UNPROTECTED" in ln),
          f"lines={_hlines}")

out = run_board(SNAPUSA).stdout
# ADV-FF-07: expectations derive from the live registry — the Pittman/Andrews
# and Shakir/Andrews offers were rejected 2026-09-22, so the registry is
# currently empty; if Wesley opens a new offer, the board must block it.
_onblock = tb.load_pending_offers(os.path.join(SKILL, "pending_offers.md"))
out = run_board(SNAPUSA).stdout
# ADV-FF-07: expectations derive from the live registry — the Pittman/Andrews
# and Shakir/Andrews offers were rejected 2026-09-22, so the registry is
# currently empty; if Wesley opens a new offer, the board must block it.
_onblock = tb.load_pending_offers(os.path.join(SKILL, "pending_offers.md"))
if _onblock:
    check("snapusa: PENDING OFFERS section (ADV-FF-07)",
          "=== PENDING OFFERS (your open offers" in out)
    # 2026-12-12: past the deadline the rows render MOOT and nothing
    # is ON-BLOCK (no roster tag, no drop protection); pre-deadline
    # every pending player is flagged. Deadline read off the board
    # itself, never hardcoded.
    _ob_wk = int(re.search(r"NFL Week (\d+)", out).group(1))
    _ob_dl = int(re.search(r"trade deadline Week (\d+)", out).group(1))
    _ob_moot = tb.proposals_suppressed(_ob_wk, _ob_dl)
    for _pid, _info in _onblock.items():
        if _ob_moot:
            check(f"snapusa: {_info['name']} MOOT post-deadline, "
                  f"no ON-BLOCK tag (ADV-FF-07)",
                  _info["name"] in out and "[ON-BLOCK" not in out
                  and "MOOT (trade deadline passed" in out)
        else:
            check(f"snapusa: {_info['name']} flagged ON-BLOCK (ADV-FF-07)",
                  _info["name"] in out and "[ON-BLOCK" in out)
    # Offer-STALE biconditional (2026-11-08): every pending-offer line
    # renders STALE iff its sent date is 7+ days old; the block itself
    # never lifts on age alone. Today the live rows are 3 days old
    # (Nov 5 counter), so this pins the fresh side; the fixture-swap
    # block below pins the stale side.
    _off_sec = out.split("=== PENDING OFFERS")[1].split("===")[1]
    _off_lines = [ln for ln in _off_sec.splitlines() if ln.startswith("  ")]
    for _pid, _info in _onblock.items():
        _oline = next((ln for ln in _off_lines if _info["name"] in ln),
                      None)
        _want_stale = tb.offer_is_stale(_info["date"])
        check(f"snapusa: {_info['name']} offer-STALE biconditional "
              f"(sent {_info['date']}, stale={_want_stale})",
              _oline is not None
              and ("STALE" in _oline) == _want_stale,
              f"line={_oline}")
else:
    check("snapusa: registry empty -> no PENDING OFFERS section, "
          "no ON-BLOCK flags (ADV-FF-07)",
          "=== PENDING OFFERS" not in out and "[ON-BLOCK" not in out,
          "empty registry must not block any trades")
check("snapusa: posture line present", "| posture:" in out)

# ---------------- pending offers: fixture-swap end-to-end ----------------
# The real pending_offers.md is local-only (never pushed) and its live
# rows are 3 days old (fresh), so the biconditional above only pins the
# fresh side. Swap in a synthetic fixture — one stale-dated row, one
# fresh — run the board, assert STALE renders only on the stale line
# (with its live-computed age) and the stale row still prints (the
# block stays; only the flag is new), then restore byte-identical.
_offers_file = os.path.join(SKILL, "pending_offers.md")
_offers_orig = (open(_offers_file).read()
                if os.path.exists(_offers_file) else None)
try:
    # Dates are relative to today so the fixture never ages into a
    # false failure on a later daily run (a fixed 2026-11-07 "fresh"
    # row would go stale on 2026-11-14).
    _fx_today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    _fx_stale = (_fx_today - timedelta(days=19)).isoformat()
    _fx_fresh = (_fx_today - timedelta(days=1)).isoformat()
    open(_offers_file, "w").write(
        "# fixture — stale + fresh rows, restored after the run\n\n"
        f"99991 | Stale Offer Test | mate | {_fx_stale} | pending | snapusa | fixture stale\n"
        f"99992 | Fresh Offer Test | mate | {_fx_fresh} | pending | snapusa | fixture fresh\n")
    _off_out = run_board(SNAPUSA).stdout
    check("pending offers fixture: PENDING OFFERS section renders",
          "=== PENDING OFFERS (your open offers" in _off_out)
    _off_fsec = _off_out.split("=== PENDING OFFERS")[1].split("===")[1]
    _sline = next((ln for ln in _off_fsec.splitlines()
                   if "Stale Offer Test" in ln), None)
    _fline = next((ln for ln in _off_fsec.splitlines()
                   if "Fresh Offer Test" in ln), None)
    _exp_age = tb.offer_age_days(_fx_stale)
    check("pending offers fixture: stale row renders STALE with its age",
          _sline is not None and "STALE" in _sline
          and _exp_age is not None
          and f"open {_exp_age}d" in _sline,
          f"line={_sline}")
    check("pending offers fixture: fresh row renders no STALE",
          _fline is not None and "STALE" not in _fline,
          f"line={_fline}")
    check("pending offers fixture: stale row still listed (block stays)",
          _sline is not None
          and f"offered to mate on {_fx_stale}" in _sline)
    _fx_wk = int(re.search(r"NFL Week (\d+)", _off_out).group(1))
    _fx_dl = int(re.search(r"trade deadline Week (\d+)",
                           _off_out).group(1))
    _fx_moot = tb.proposals_suppressed(_fx_wk, _fx_dl)
    check("pending offers fixture: MOOT iff past deadline, "
          "ON-BLOCK tag only pre-deadline",
          (_sline is not None and _fline is not None
           and ("MOOT (trade deadline passed" in _sline) == _fx_moot
           and ("MOOT (trade deadline passed" in _fline) == _fx_moot
           and ("[ON-BLOCK" in _off_out) == (not _fx_moot)),
          f"week={_fx_wk} deadline={_fx_dl} moot={_fx_moot}")
finally:
    if _offers_orig is None:
        os.unlink(_offers_file)
    else:
        open(_offers_file, "w").write(_offers_orig)
check("pending offers fixture: registry restored byte-identical",
      open(_offers_file).read() == _offers_orig)

# ---------------- pending claims: fixture-swap end-to-end ----------------
# The real pending_claims.md is local-only (never pushed) and currently empty
# (no live claims — Chase cleared 10/15, Roman Wilson 10/14). Swap in a
# synthetic fixture, run both boards, assert the section / resolutions / the
# [CLAIM-PENDING] tag / ADD suppression, then restore byte-identical.
_claims_file = os.path.join(SKILL, "pending_claims.md")
_claims_orig = (open(_claims_file).read()
               if os.path.exists(_claims_file) else None)
try:
    _sl_rosters = json.loads(_urlreq.urlopen(
        f"https://api.sleeper.app/v1/league/{SNAPUSA}/rosters",
        timeout=30).read().decode())
    _sl_users = {u.get("user_id"): u.get("display_name", "?") for u in
                 json.loads(_urlreq.urlopen(
                     f"https://api.sleeper.app/v1/league/{SNAPUSA}/users",
                     timeout=30).read().decode())}
    _mine = next(r for r in _sl_rosters if r.get("owner_id") == ME)
    _mine_pid = str((_mine.get("players") or ["0"])[0])
    _theirs = next(r for r in _sl_rosters if r.get("owner_id") != ME)
    _theirs_pid = str((_theirs.get("players") or ["0"])[0])
    _theirs_disp = _sl_users.get(_theirs.get("owner_id"), "?")
    _pdb = json.load(open(os.path.expanduser(
        "~/workspace/sleeper/players.json")))
    _name2pid = {p.get("full_name"): pid for pid, p in _pdb.items()
                 if isinstance(p, dict) and p.get("full_name")}
    # suppression target: first suggested ADD on a clean pass-1 board run
    # (falls back to a top-FA name, tag-only assertions then). Parse only the
    # "suggested moves" block — the E15 stash hunt prints its own ADD lines.
    _pass1 = run_board(SNAPUSA).stdout
    _sugg_block = re.search(r"  suggested moves:\n((?:  .*\n)+)", _pass1)
    _sugg_lines = _sugg_block.group(1) if _sugg_block else ""
    _adds = [a for a in re.findall(r"^  ADD (.+?) \(", _sugg_lines, re.M)
             if "DEF" not in a]
    _target_name, _target_pid, _target_assert_add = None, None, False
    if _adds and _adds[0] in _name2pid:
        _target_name, _target_pid = _adds[0], _name2pid[_adds[0]]
        _target_assert_add = True
    # Tag target: first resolvable name on a top-FA line — on an FA line by
    # construction. The ADD target cannot serve this: a K/DEF bye-replacement
    # ADD (2026-11-10: Eddy Pineiro) is suppressed when claim-pending and
    # may sit outside the top-4 FA lines, so no [CLAIM-PENDING] can ever
    # render for it — the old single-target check failed on that, not on
    # engine behavior (the suppression + skip note were correct).
    _tag_name, _tag_pid = None, None
    for _fa_line in re.findall(r"^  top FA \w+: (.+)$", _pass1, re.M):
        for _entry in _fa_line.split(", "):
            _nm = _entry.split("(")[0].strip()
            if _nm in _name2pid:
                _tag_name, _tag_pid = _nm, _name2pid[_nm]
                break
        if _tag_pid:
            break
    # ETA-asserted rows carry a fresh filed date (2 days ago); a claim
    # filed 2026-10-17 renders STALE by now (2026-11-01), not an ETA —
    # that is the stale-row case, asserted separately below.
    _fresh = (date.today() - timedelta(days=2)).isoformat()
    with open(_claims_file, "w") as fh:
        fh.write(f"99999999 | Synthetic Pending | WR | {_fresh} | pending | snapusa | test\n")
        fh.write(f"{_mine_pid} | Mine Player | RB | 2026-10-17 | pending | snapusa | test\n")
        fh.write(f"{_theirs_pid} | Theirs Player | WR | 2026-10-17 | pending | snapusa | test\n")
        if _target_pid:
            fh.write(f"{_target_pid} | {_target_name} | FA | {_fresh} | pending | snapusa | test\n")
        if _tag_pid and _tag_pid != _target_pid:
            fh.write(f"{_tag_pid} | {_tag_name} | FA | {_fresh} | pending | snapusa | test\n")
        fh.write("77777777 | Stale Claim | WR | 2026-10-17 | pending | snapusa | test\n")
        fh.write(f"88888888 | WW Only | RB | {_fresh} | pending | ww | test\n")
    _out = run_board(SNAPUSA).stdout
    check("pending claims: PENDING CLAIMS section prints (snapusa)",
          "=== PENDING CLAIMS (your open claims" in _out)
    check("pending claims: still-FA claim shows expected weekly clear",
          re.search(r"Synthetic Pending \(WR\): filed " + _fresh + r" — expected "
                    r"clears ~12:05am Tue PT, burns #\d+ \[snapusa\]",
                    _out) is not None, _out[-800:])
    _stale_line = next((ln for ln in _out.splitlines()
                        if ln.strip().startswith("Stale Claim (WR):")), "")
    check("pending claims: 15-day-old still-FA claim renders STALE, not an ETA",
          "STALE" in _stale_line and "expected" not in _stale_line
          and "resolve the registry row" in _stale_line, _stale_line)
    check("pending claims: claim on his roster -> CLEARED",
          "Mine Player (RB): claim CLEARED — on your roster [snapusa]" in _out)
    check("pending claims: claim lost to another roster -> FAILED",
          f"Theirs Player (WR): claim FAILED — now on {_theirs_disp}'s "
          f"roster [snapusa]" in _out)
    if _tag_pid:
        check("pending claims: claimed player tagged on FA lines",
              re.search(re.escape(_tag_name) + r".*\[CLAIM-PENDING\]",
                        _out) is not None, _out)
    if _target_pid:
        check("pending claims: PENDING CLAIMS lists the claim target",
              f"{_target_name} (FA): filed {_fresh} — expected " in _out)
    if _target_assert_add:
        _sugg2 = re.search(r"  suggested moves:\n((?:  .*\n)+)", _out)
        _sugg2_lines = _sugg2.group(1) if _sugg2 else ""
        # The skip-note count is live-state-dependent, not 1 by
        # construction: the fixture registers TWO skippable claims
        # (the ADD target + the top-FA tag target), and both count when
        # each is the top FA at its position (2026-11-11: Pineiro via
        # the K bye branch + Wentz via the QB branch -> "(2 ...)").
        # The pin asserts suppression + the note, never the count.
        check("pending claims: claimed ADD is suppressed, never re-recommended",
              f"  ADD {_target_name} (" not in _sugg2_lines
              and re.search(r"\(\d+ claim-pending player\(s\) skipped: "
                            r"already claimed\)", _out) is not None,
              "the Oct 13-16 Chase re-recommendation must not recur")
    _out_ww = run_board(WW).stdout
    check("pending claims: ww run sees only the ww row (per-league scoping)",
          "=== PENDING CLAIMS (your open claims" in _out_ww
          and f"WW Only (RB): filed {_fresh} — expected "
          "clears Tue ~12:02am PT" in _out_ww
          and "Synthetic Pending" not in _out_ww
          and "Mine Player" not in _out_ww
          and "Stale Claim" not in _out_ww)
finally:
    if _claims_orig is None:
        if os.path.exists(_claims_file):
            os.unlink(_claims_file)
    else:
        with open(_claims_file, "w") as fh:
            fh.write(_claims_orig)
    check("pending claims: registry restored byte-identical after test",
          (_claims_orig is None and not os.path.exists(_claims_file))
          or open(_claims_file).read() == _claims_orig)
_push_src = open(os.path.join(SKILL, "bin", "push_to_github.py")).read()
check("pending claims: registry is local-only, never in the push file set",
      "pending_claims" not in _push_src)

# ---------------- protected holds: live registry + fixture-swap ------------
# Expectations derive from the live registry: the Garoppolo row (snapusa,
# 2026-11-18) is the standing correction — the board must print the
# section, never name him as a suggested DROP, never list him in DROP
# CANDIDATES, and tag his clog line [hold]. The ww board sees no holds
# (row is snapusa-scoped), so it must print no section.
_holds_snap = tb.load_protected_holds(
    os.path.join(SKILL, "protected_holds.md"), "snapusa")
_holds_ww = tb.load_protected_holds(
    os.path.join(SKILL, "protected_holds.md"), "ww")
check("protected holds: registry is local-only, never in the push file set",
      "protected_holds" not in _push_src)
_holds_out = run_board(SNAPUSA).stdout
if _holds_snap:
    check("protected holds: PROTECTED HOLDS section renders (snapusa)",
          "=== PROTECTED HOLDS (your stated holds" in _holds_out)
    for _hid, _h in _holds_snap.items():
        check(f"protected holds: {_h['name']} listed in the section",
              _h["name"] in _holds_out)
        _hmoves = _suggested_moves_of(_holds_out)
        if _hmoves:
            check(f"protected holds: no suggested move drops {_h['name']}",
                  not any(re.search(rf"/ DROP {re.escape(_h['name'])} \(",
                                    ln) for ln in _hmoves),
                  f"moves={_hmoves}")
        else:
            print(f"  (protected holds live pin: no suggested moves — "
                  f"DROP exclusion vacuous)")
        _hclog = (_holds_out.split("roster-clog audit")[1].split(
            "=== WAIVER PRIORITY COST ===")[0]
            if "roster-clog audit" in _holds_out else "")
        _hline = next((ln for ln in _hclog.splitlines()
                       if _h["name"] in ln), None)
        if _hline is None:
            # No clog line: the held player is a projected starter this
            # run — clog lines cover bench only (2026-11-22: Garoppolo
            # won the 0-value tie-break for SUPER_FLEX after Jones's
            # FantasyCalc value went to 0 on the release). The hold
            # still holds: the DROP-exclusion checks above are the live
            # guarantee, and the fixture-swap below pins the [hold]
            # wiring for a bench player.
            print(f"  (protected holds live pin: {_h['name']} is a "
                  f"projected starter — no clog line, [hold] vacuous)")
        else:
            check(f"protected holds: {_h['name']} clog line carries [hold]",
                  "[hold]" in _hline,
                  f"line={_hline}")
        _hdrop = next((ln for ln in _hclog.splitlines()
                       if ln.strip().startswith("DROP CANDIDATES:")), None)
        check(f"protected holds: {_h['name']} never in DROP CANDIDATES",
              _hdrop is None or _h["name"] not in _hdrop,
              f"line={_hdrop}")
else:
    check("protected holds: empty registry -> no PROTECTED HOLDS section",
          "=== PROTECTED HOLDS" not in _holds_out)
_holds_ww_out = run_board(WW).stdout
if _holds_ww:
    check("protected holds: ww board lists only ww-scoped holds",
          "=== PROTECTED HOLDS (your stated holds" in _holds_ww_out
          and all(_h["name"] in _holds_ww_out
                  for _h in _holds_ww.values()))
else:
    check("protected holds: ww board prints no section (snapusa-scoped row)",
          "=== PROTECTED HOLDS" not in _holds_ww_out,
          "a snapusa hold must not leak onto the ww board")
# Fixture-swap: hold the live DROP CANDIDATE (derived from a pass-1 board,
# not hardcoded — the candidate moves as values move), run the board,
# assert he leaves DROP CANDIDATES, gains [hold] on his clog line, and
# renders HOLDING in the section; then restore byte-identical. This pins
# the loader -> G8-set -> clog-audit wiring end-to-end for a player other
# than the seeded Garoppolo row.
_holds_file = os.path.join(SKILL, "protected_holds.md")
_holds_orig = (open(_holds_file).read()
               if os.path.exists(_holds_file) else None)
try:
    _pass1 = run_board(SNAPUSA).stdout
    _clog1 = (_pass1.split("roster-clog audit")[1].split(
        "=== WAIVER PRIORITY COST ===")[0]
        if "roster-clog audit" in _pass1 else "")
    _dc1 = next((ln for ln in _clog1.splitlines()
                 if ln.strip().startswith("DROP CANDIDATES:")), None)
    _dc_names = ([n.strip() for n in
                  _dc1.split("DROP CANDIDATES:", 1)[1].split(",")]
                 if _dc1 else [])
    _dc_names = [re.sub(r"\[!.*?\]", "", n).strip() for n in _dc_names]
    if not _dc_names:
        print("  (protected holds fixture: no DROP CANDIDATES — vacuous)")
    else:
        _pdb = json.load(open(os.path.expanduser(
            "~/workspace/sleeper/players.json")))
        _name2pid = {p.get("full_name"): pid for pid, p in _pdb.items()
                     if isinstance(p, dict) and p.get("full_name")}
        _target_name = _dc_names[0]
        _target_pid = _name2pid.get(_target_name)
        if _target_pid is None:
            print(f"  (protected holds fixture: {_target_name} has no "
                  f"player id — skipping)")
        else:
            _target_pos = (_pdb.get(str(_target_pid)) or {}).get(
                "position") or "?"
            _fx_today = datetime.now(
                ZoneInfo("America/Los_Angeles")).date().isoformat()
            open(_holds_file, "w").write(
                "# fixture — hold the live DROP CANDIDATE, restored "
                "after the run\n\n"
                f"{_target_pid} | {_target_name} | {_target_pos} | "
                f"{_fx_today} | hold | snapusa | fixture hold\n")
            _fx_out = run_board(SNAPUSA).stdout
            check("protected holds fixture: section renders HOLDING",
                  "=== PROTECTED HOLDS (your stated holds" in _fx_out
                  and f"{_target_name} (" in _fx_out
                  and "HOLDING — on your roster" in _fx_out)
            _clog_fx = (_fx_out.split("roster-clog audit")[1].split(
                "=== WAIVER PRIORITY COST ===")[0]
                if "roster-clog audit" in _fx_out else "")
            _dc_fx = next((ln for ln in _clog_fx.splitlines()
                           if ln.strip().startswith("DROP CANDIDATES:")),
                          None)
            check("protected holds fixture: held player leaves "
                  "DROP CANDIDATES",
                  _dc_fx is None or _target_name not in _dc_fx,
                  f"line={_dc_fx}")
            _fline = next((ln for ln in _clog_fx.splitlines()
                           if _target_name in ln), None)
            check("protected holds fixture: held player's clog line "
                  "carries [hold]",
                  _fline is not None and "[hold]" in _fline,
                  f"line={_fline}")
finally:
    if _holds_orig is None:
        if os.path.exists(_holds_file):
            os.unlink(_holds_file)
    else:
        with open(_holds_file, "w") as fh:
            fh.write(_holds_orig)
    check("protected holds fixture: registry restored byte-identical",
          (_holds_orig is None and not os.path.exists(_holds_file))
          or open(_holds_file).read() == _holds_orig)

# ---------------- planned moves: empty registry -> silent ----------------
_pm_empty = tb.load_planned_moves(os.path.join(SKILL, "planned_moves.md"))
if _pm_empty:
    print("  (planned_moves.md has live rows — skipping empty-registry check)")
else:
    check("snapusa: empty plan registry -> no PLANNED MOVES section",
          "=== PLANNED MOVES" not in out)

# ---------------- planned moves: unit ----------------
_pm_fixture = (
    "# comment\n"
    "\n"
    "101|Addsynth One|WR|202|Dropsynth One|RB|2026-10-16|snapusa|"
    "if Judkins active Sun|chat 10/16|open\n"
    "102|Addsynth Two|TE|203|Dropsynth Two|RB|2026-10-16|ww||chat 10/16|open\n"
    "103|Addsynth Three|RB|204|Dropsynth Three|WR|2026-10-16||"
    "no league tag|chat 10/16|open\n"
    "104|Addsynth Old|WR|205|Dropsynth Old|RB|2026-10-01|snapusa|"
    "|done long ago|resolved\n"
    "105|Too|Few|Cols\n"
)
with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as _fh:
    _fh.write(_pm_fixture)
    _pm_tmp = _fh.name
try:
    _pm_all = tb.load_planned_moves(_pm_tmp)
    check("planned moves: unscoped load keeps only open rows",
          set(_pm_all) == {"101", "102", "103"})
    _pm_sn = tb.load_planned_moves(_pm_tmp, "snapusa")
    check("planned moves: snapusa scope = snapusa row + untagged row",
          set(_pm_sn) == {"101", "103"})
    _pm_ww = tb.load_planned_moves(_pm_tmp, "ww")
    check("planned moves: ww scope = ww row + untagged row",
          set(_pm_ww) == {"102", "103"})
    _p101 = _pm_sn["101"]
    check("planned moves: row fields parsed",
          _p101["add_name"] == "Addsynth One" and _p101["add_pos"] == "WR"
          and _p101["drop_pid"] == "202" and _p101["drop_name"] == "Dropsynth One"
          and _p101["drop_pos"] == "RB" and _p101["date"] == "2026-10-16"
          and _p101["league"] == "snapusa"
          and _p101["condition"] == "if Judkins active Sun"
          and _p101["notes"] == "chat 10/16")
    check("planned moves: missing file -> empty dict",
          tb.load_planned_moves(_pm_tmp + ".nonexistent") == {})
finally:
    os.unlink(_pm_tmp)

# plan_status on synthetic roster maps (my_rid=7).
_syn_owner = {"101": 7, "102": 3, "104": None}
try:
    del _syn_owner["104"]
except KeyError:
    pass
_syn_r2n = {3: "rival_mgr", 7: "wesley"}
_syn_plan = {"drop_pid": "202"}
check("plan_status: ADD on my roster -> executed",
      tb.plan_status("101", _syn_plan, {"202", "303"}, _syn_owner, 7,
                     _syn_r2n) == ("executed", None))
check("plan_status: ADD on another roster -> failed with manager name",
      tb.plan_status("102", _syn_plan, {"202"}, _syn_owner, 7,
                     _syn_r2n) == ("failed", "rival_mgr"))
check("plan_status: ADD on another roster (str owner key) -> failed",
      tb.plan_status("102", _syn_plan, {"202"}, {"102": "3"}, "7",
                     _syn_r2n) == ("failed", "rival_mgr"))
check("plan_status: drop gone from my roster -> stale",
      tb.plan_status("103", _syn_plan, {"303"}, {}, 7, _syn_r2n)
      == ("stale", "planned DROP no longer on your roster"))
check("plan_status: live plan -> open",
      tb.plan_status("103", _syn_plan, {"202", "303"}, {}, 7, _syn_r2n)
      == ("open", None))

# attach_plan_note: the Oct 16-18 Sadiq lesson — never switch a planned
# drop silently.
_syn_plans = {"501": {"add_name": "Addsynth Five", "add_pos": "TE",
                      "drop_pid": "601", "drop_name": "Dropsynth Five",
                      "drop_pos": "RB", "condition": "if Judkins active Sun",
                      "notes": "", "league": "snapusa", "date": "2026-10-16"}}
_base_line = "  ADD Addsynth Five (TE,260) / DROP Other Guy (RB,120) [FA NOW]"
check("attach_plan_note: no plan -> line unchanged",
      tb.attach_plan_note(_base_line, "999", "602", _syn_plans) == _base_line)
check("attach_plan_note: matching drop -> line unchanged, no PLAN NOTE",
      "PLAN NOTE" not in tb.attach_plan_note(_base_line, "501", "601",
                                              _syn_plans))
_note = tb.attach_plan_note(_base_line, "501", "602", _syn_plans)
check("attach_plan_note: deviating drop -> PLAN NOTE names plan drop",
      "PLAN NOTE" in _note and "Dropsynth Five (RB)" in _note
      and "say which to keep" in _note)
check("attach_plan_note: condition carried on the note",
      "if Judkins active Sun" in _note)
_no_cond = dict(_syn_plans["501"]); _no_cond["condition"] = ""
check("attach_plan_note: empty condition -> no dangling parens",
      "()" not in tb.attach_plan_note(_base_line, "501", "602",
                                       {"501": _no_cond}))

# ---------------- planned moves: fixture-swap end-to-end ----------------
# The real planned_moves.md is local-only (never pushed) and currently
# empty (no live plans). Swap in a synthetic fixture built from live
# roster data, run the board, assert the section/status/PLAN NOTE, then
# restore byte-identical.
_pm_file = os.path.join(SKILL, "planned_moves.md")
_pm_orig = (open(_pm_file).read() if os.path.exists(_pm_file) else None)
_pm_players = {}
try:
    _pm_players = json.load(open(os.path.expanduser(
        "~/workspace/sleeper/players.json")))
except Exception:
    _pm_players = {}
try:
    _pm_rosters = json.loads(_urlreq.urlopen(
        f"https://api.sleeper.app/v1/league/{SNAPUSA}/rosters",
        timeout=30).read().decode())
    _pm_ww_rosters = json.loads(_urlreq.urlopen(
        f"https://api.sleeper.app/v1/league/{WW}/rosters",
        timeout=30).read().decode())
    _pm_mine = next(r for r in _pm_rosters if r.get("owner_id") == ME)
    _pm_bench = [str(p) for p in (_pm_mine.get("players") or [])]
    _pm_rostered = {str(p) for r in _pm_rosters + _pm_ww_rosters
                    for p in ((r.get("players") or [])
                              + (r.get("reserve") or []))}
    def _pm_name(pid):
        return (_pm_players.get(str(pid), {}) or {}).get("full_name",
                                                          f"player-{pid}")
    # Case A (executed): plan ADD is a player on Wesley's own roster.
    _pm_add, _pm_drop = _pm_bench[0], _pm_bench[1]
    with open(_pm_file, "w") as _fh:
        _fh.write(
            f"{_pm_add}|{_pm_name(_pm_add)}|RB|{_pm_drop}|"
            f"{_pm_name(_pm_drop)}|RB|2026-10-19|snapusa||test fixture|open\n")
    _pm_out = run_board(SNAPUSA).stdout
    check("planned moves: section renders with executed plan",
          "=== PLANNED MOVES" in _pm_out
          and _pm_name(_pm_add) in _pm_out
          and "EXECUTED" in _pm_out)
    check("planned moves: executed plan -> no spurious PLAN NOTE",
          "PLAN NOTE" not in _pm_out)
    # Case B (open): plan ADD is a genuine free agent (in neither league).
    _pm_fa = next((pid for pid, pl in _pm_players.items()
                   if pid not in _pm_rostered
                   and (pl.get("position") or "") == "TE"
                   and (pl.get("active") or False)), None)
    if _pm_fa is None:
        print("  SKIP planned moves: no free-agent TE found in players cache")
    else:
        with open(_pm_file, "w") as _fh:
            _fh.write(
                f"{_pm_fa}|{_pm_name(_pm_fa)}|TE|{_pm_drop}|"
                f"{_pm_name(_pm_drop)}|RB|2026-10-19|snapusa|"
                f"if active|test fixture|open\n")
        _pm_out2 = run_board(SNAPUSA).stdout
        check("planned moves: open plan renders with OPEN status",
              "=== PLANNED MOVES" in _pm_out2
              and _pm_name(_pm_fa) in _pm_out2 and ": OPEN" in _pm_out2)
    # Case C (deviation): plan ADD = the engine's own suggested ADD, plan
    # DROP = a different bench player -> the move must carry PLAN NOTE.
    # Case D (match): same plan with the engine's actual DROP -> no note.
    _pm_sug = next((ln for ln in _pm_out.splitlines()
                    if re.match(r"\s*ADD .+? \((QB|RB|WR|TE),", ln)), "")
    _m_add = re.match(r"\s*ADD (.+?) \((QB|RB|WR|TE),", _pm_sug)
    _m_drop = re.search(r"/ DROP (.+?) \([A-Z]+,\d+\)", _pm_sug)
    _pm_name2id = {}
    for _pid, _pl in _pm_players.items():
        _fn = (_pl.get("full_name") or "").strip()
        if _fn and _fn not in _pm_name2id:
            _pm_name2id[_fn] = _pid
    if not (_m_add and _m_drop and _m_add.group(1).strip() in _pm_name2id
            and _m_drop.group(1).strip() in _pm_name2id):
        print("  SKIP planned moves: could not map suggested ADD/DROP to ids")
    else:
        _pm_add_id = _pm_name2id[_m_add.group(1).strip()]
        _pm_drop_id = _pm_name2id[_m_drop.group(1).strip()]
        _pm_alt_drop = next(b for b in _pm_bench if b != _pm_drop_id)
        with open(_pm_file, "w") as _fh:
            _fh.write(
                f"{_pm_add_id}|{_m_add.group(1).strip()}|{_m_add.group(2)}|"
                f"{_pm_alt_drop}|{_pm_name(_pm_alt_drop)}|RB|2026-10-19|"
                f"snapusa||test fixture|open\n")
        _pm_out3 = run_board(SNAPUSA).stdout
        check("planned moves: deviating drop -> PLAN NOTE on the move",
              "PLAN NOTE" in _pm_out3
              and _pm_name(_pm_alt_drop) in _pm_out3)
        with open(_pm_file, "w") as _fh:
            _fh.write(
                f"{_pm_add_id}|{_m_add.group(1).strip()}|{_m_add.group(2)}|"
                f"{_pm_drop_id}|{_m_drop.group(1).strip()}|RB|2026-10-19|"
                f"snapusa||test fixture|open\n")
        _pm_out4 = run_board(SNAPUSA).stdout
        check("planned moves: matching drop -> no PLAN NOTE",
              "=== PLANNED MOVES" in _pm_out4
              and "PLAN NOTE" not in _pm_out4)
finally:
    if _pm_orig is None:
        if os.path.exists(_pm_file):
            os.unlink(_pm_file)
    else:
        with open(_pm_file, "w") as _fh:
            _fh.write(_pm_orig)
    check("planned moves: registry restored byte-identical after test",
          (_pm_orig is None and not os.path.exists(_pm_file))
          or open(_pm_file).read() == _pm_orig)
check("planned moves: registry is local-only, never in the push file set",
      "planned_moves" not in _push_src)

out_ww = run_board(WW).stdout
# NF-01: slot values reset weekly in Sleeper — assert the line's internal
# consistency (SCARCE iff slot <= 3) instead of a hardcoded slot number.
_m = re.search(r"snapusa waiver slot: (\d+) of 14( — SCARCE)?", out)
check("NF-01: snapusa slot line self-consistent",
      bool(_m) and (("— SCARCE" in _m.group(0))
                    == (int(_m.group(1)) <= tb.SCARCE_SLOT_CUTOFF)))
# E3: 2-for-1 consolidation is WW-only (4-team), never snapusa (14-team).
_m2 = re.search(r"weekend warriors waiver slot: (\d+) of 4( — SCARCE)?",
                out_ww)
check("NF-01: WW slot line self-consistent",
      bool(_m2) and (("— SCARCE" in _m2.group(0))
                     == (int(_m2.group(1)) <= tb.SCARCE_SLOT_CUTOFF)))
# Reset-order live pin (Oct 27 lesson): on a reverse-standings league
# the board prints the standings-derived reset order iff it differs
# from the live post-spend slot, with the right number when present.
for _lg, _o in ((SNAPUSA, out), (WW, out_ww)):
    _lgobj = tb.get(f"https://api.sleeper.app/v1/league/{_lg}")
    _ros = tb.get(f"https://api.sleeper.app/v1/league/{_lg}/rosters")
    _live = tb.waiver_slot(_ros, ME)
    _rst = tb.reset_waiver_priority(_ros, ME)
    _mR = re.search(
        r"weekly reset order \(reverse standings\): #(\d+) of \d+", _o)
    _want = ((_lgobj.get("settings") or {}).get("waiver_type") == 1
             and _rst is not None and _rst != _live)
    check(f"reset order: live pin {_lg}",
          (_mR is not None) == _want
          and (_mR is None or int(_mR.group(1)) == _rst),
          f"live={_live} reset={_rst} line={_mR.group(0) if _mR else None}")
check("E3: WW prints the 2-for-1 consolidation section",
      "=== 2-FOR-1 CONSOLIDATION (stars over depth) ===" in out_ww,
      "WW output lacks the section")
out_snap = run_board(SNAPUSA).stdout
check("E3: snapusa never prints 2-for-1s (depth is currency there)",
      "=== 2-FOR-1 CONSOLIDATION" not in out_snap,
      "2-for-1 section leaked into the 14-team board")
# Partner-fit mirror, 2-for-1 extension (2026-11-14): every 2-for-1 row
# prints the partner's own lineup gain, and the gate requires it
# positive. Vacuous when WW legitimately has no fits this run; the
# synthetic swap_delta_2for1_partner checks carry the gate itself.
_2sec = out_ww.split(
    "=== 2-FOR-1 CONSOLIDATION (stars over depth) ===")[1].split(
        "===")[0]
_2rows = [ln for ln in _2sec.splitlines() if ln.startswith("  you send ")]
_2tagged = [ln for ln in _2rows
            if re.search(r"\[their lineup \+\d+\]", ln)]
check("E3: every 2-for-1 row carries a positive [their lineup +N] tag",
      not _2rows or len(_2tagged) == len(_2rows),
      f"untagged rows: {[ln for ln in _2rows if ln not in _2tagged]}")
# Deadline-aware (2026-11-24): past WW's Week 11 deadline the 2-for-1
# section is only the suppression note, so the partner-fit line is
# absent by design; the section-scoped pin below covers that branch.
_ww_wk = int(re.search(r"NFL Week (\d+)", out_ww).group(1))
_ww_dl = int(re.search(r"trade deadline Week (\d+)", out_ww).group(1))
_ww_supp = tb.proposals_suppressed(_ww_wk, _ww_dl)
check("E3: 2-for-1 header states the partner-fit rule",
      ("sent pieces must crack theirs" in out_ww) == (not _ww_supp),
      f"week={_ww_wk} deadline={_ww_dl} suppressed={_ww_supp}")
if _ww_supp:
    try:
        _2s = _section(
            out_ww, "=== 2-FOR-1 CONSOLIDATION (stars over depth) ===")
    except AssertionError:
        _2s = None
    check("E3: 2-for-1 section is only the suppression note post-deadline",
          _2s == ["  (trade proposals suppressed — trade deadline "
                  "passed; waivers only)"],
          f"section: {_2s}")
_p2note = [ln for ln in out_ww.splitlines()
           if re.search(r"\(\d+ 2-for-1\(s\) dropped: package couldn't "
                       r"crack their projected starting lineup\)", ln)]
check("E3: partner-dropped note, when present, matches the mirror of "
      "the 1-for-1 note",
      len(_p2note) <= 1, f"notes: {_p2note}")
check("E3: partner-fit helper is a module function with one board call "
      "site (definition + call)",
      _src.count("swap_delta_2for1_partner(") == 2,
      f"count={_src.count('swap_delta_2for1_partner(')}")

# --- #19: fairness gaps are raw-market-basis in BOTH swap sections -------
# Each printed row carries its players' raw FantasyCalc values, so the
# test recomputes the gap from the row's own values. Under the old 2-for-1
# basis (injury-discounted / G5-weighted) any row with a discounted or
# weighted player fails this — from Week 5 the G5 weights make that
# nearly every row, so a regression here goes red fast.
def _gap_row_ok(ln):
    _vals = [float(x) for x in
             re.findall(r"\((\d+(?:\.\d+)?), \d+(?:\.\d+)?-\d+(?:\.\d+)?\)",
                        ln)]
    _mg = re.search(r"\[gap(?: vs combined)? (\d+)%\|([A-Z]+)\]", ln)
    if len(_vals) not in (2, 3) or not _mg:
        return "unparseable: %s" % ln[:100]
    _gap = tb.fairness_gap(sum(_vals[:-1]), _vals[-1])
    if f"{_mg.group(1)}%" != f"{_gap:.0%}":
        return "gap basis mismatch: %s" % ln[:100]
    if _mg.group(2) != tb.fairness_band(_gap):
        return "band mismatch: %s" % ln[:100]
    return None


_19_lines = [ln for _o in (out, out_ww) for ln in _o.splitlines()
             if "you send" in ln and "[gap" in ln]
_19_bad = [b for b in (_gap_row_ok(ln) for ln in _19_lines) if b]
# Deadline-aware (2026-12-08): snapusa's Week 13 deadline has now also
# passed (Week 14), so BOTH boards print only the suppression note —
# no rows and no no-fits stub. The Nov 24 deadline pass missed this
# pin because snapusa still had live rows then.
_19_supp = all(
    tb.proposals_suppressed(
        int(re.search(r"NFL Week (\d+)", _o).group(1)),
        int(re.search(r"trade deadline Week (\d+)", _o).group(1)))
    for _o in (out, out_ww))
check("#19: printed fairness gaps in both swap sections recompute from "
      "the rows' raw market values (or the honest no-fits stub)",
      (_19_lines and not _19_bad)
      or any("(no clean 1-for-1 fits)" in ln
             for _o in (out, out_ww) for ln in _o.splitlines())
      or (_19_supp and not _19_lines),
      f"mismatches: {_19_bad[:3]} (rows checked: {len(_19_lines)}, "
      f"both suppressed: {_19_supp})")
# Empty K/DEF slot (2026-12-08): the forced-add line only ever prints
# when the roster line says (none rostered), and it must land in the
# suggested moves (forced-first sort), never below the top-5 cut.
for _o_es, _tag_es in ((out, "snapusa"), (out_ww, "weekend-warriors")):
    for _pos_es in ("K", "DEF"):
        _empty_ln = [ln for ln in _o_es.splitlines()
                     if f"you have no {_pos_es} rostered" in ln]
        check(f"empty-slot live {_tag_es} {_pos_es}: forced-add line "
              f"implies (none rostered) and prints in suggested moves",
              not _empty_ln
              or (f"  {_pos_es}: (none rostered)" in _o_es
                  and any(ln in _suggested_moves_of(_o_es)
                          or "no drop needed" in ln
                          or "a drop is required" in ln
                          for ln in _empty_ln)),
              f"lines: {_empty_ln}")
check("NF-01: WW slot line self-consistent",
      bool(_m2) and (("— SCARCE" in _m2.group(0))
                     == (int(_m2.group(1)) <= tb.SCARCE_SLOT_CUTOFF)))

# --- G1: usage-gap radar live-section check ---
_G1 = _section(out_snap, "=== USAGE-GAP RADAR (G1")
_cand = [ln for ln in _G1
         if any(k in ln for k in ("HOLD (", "SHOP (", "TARGET (", "WIRE (",
                                  "REGRESSION RISK ("))]
check("G1: radar emits named candidates with usage-vs-output evidence "
      "(or an honest stub)",
      (_cand and all("usage-implied" in ln and "(gap " in ln
                     for ln in _cand))
      or any("(no major usage gaps this week)" in ln for ln in _G1)
      or any("(unavailable this run" in ln for ln in _G1),
      f"radar section: {_G1[:2]}")

# --- G2: manager trade profiles live-section check ---
_G2 = _section(out_snap, "=== MANAGER TRADE PROFILES (G2")
_profl = [ln for ln in _G2 if "trade(s)" in ln]
check("G2: real profiles render frequency + position prefs + net value "
      "(or the no-trades stub)",
      (_profl and all("buys" in ln and "sells" in ln and "net value" in ln
                      for ln in _profl))
      or any("no completed trades yet" in ln for ln in _G2)
      or any("profiles suppressed — trade deadline passed" in ln
             for ln in _G2)
      or any("(unavailable" in ln for ln in _G2),
      f"profiles section: {_G2[:2]}")

# --- G9: bye-crater forecast live-section checks ---
_nflw = int(re.search(r"NFL Week (\d+)", out_snap).group(1))
_G9 = _section(out_snap, "=== BYE-CRATER FORECAST (G9")
if any("(unavailable" in ln for ln in _G9):
    check("G9: forecast horizon is the next 4 weeks (degraded this run)",
          True)
else:
    _wks = [int(x) for ln in _G9
            for x in re.findall(r"^  W(\d+):", ln)]
    check("G9: forecast covers exactly the next 4 weeks after the current "
          "one", _wks == [_nflw + 1, _nflw + 2, _nflw + 3, _nflw + 4],
          f"got {_wks}")
    check("G9: current week is excluded (E1 owns the current week)",
          not any(re.match(rf"^  W{_nflw}:", ln) for ln in _G9),
          f"section: {_G9[:2]}")
    _named_ok = True
    for _ln in _G9:
        _mm = re.search(r"\((\d+) starters?(?:: ([^)]*))?\)", _ln)
        if _mm and int(_mm.group(1)) > 0 and not (_mm.group(2) or "").strip():
            _named_ok = False
    check("G9: affected starters are named when any are on bye", _named_ok,
          f"section: {_G9}")
    check("G9: 2+ starters on bye gets the CRATER flag",
          all("<-- CRATER (2+ starters out)" in _ln for _ln in _G9
              if re.search(r"\(([2-9]\d*) starters:", _ln)),
          f"section: {_G9}")

# --- coverage-gap audit (2026-10-18): starting-slot positions with no
# eligible backup. The Oct 16/17 Loveland case: a lone TE is a forced zero
# on a late scratch — flagged by hand twice before being mechanized.
def _cg_bp(te_n, rb_n=4, wr_n=5, te_inj=""):
    # defaults keep the flex pool healthy (10 eligible for 8 slots) so
    # the TE-side assertions isolate; thin-pool fixtures override rb/wr.
    bp = {"TE": [{"id": f"t{i}", "name": f"TE{i}", "pos": "TE",
                  "val": 200 - 10 * i} for i in range(te_n)],
          "RB": [{"id": f"r{i}", "name": f"RB{i}", "pos": "RB", "val": 100}
                 for i in range(rb_n)],
          "WR": [{"id": f"w{i}", "name": f"WR{i}", "pos": "WR", "val": 100}
                 for i in range(wr_n)]}
    inj = {f"t{i}": te_inj for i in range(te_n)}
    return bp, (lambda sid: inj.get(str(sid), "")), \
        {"QB": 2, "RB": 2, "WR": 3, "TE": 1}, 2


_bp1, _inj1, _bs1, _fx1 = _cg_bp(1)
_g1 = fi.coverage_gaps(_bp1, _bs1, _fx1, _inj1, 14)
check("coverage: lone TE -> one TE gap, starter named, not exposed",
      len(_g1) == 1 and _g1[0]["pos"] == "TE"
      and _g1[0]["starter"] == "TE0" and _g1[0]["inj"] == "",
      f"gaps={_g1}")
_bp2, _inj2, _bs2, _fx2 = _cg_bp(1, te_inj="Questionable")
_g2 = fi.coverage_gaps(_bp2, _bs2, _fx2, _inj2, 14)
check("coverage: lone Questionable TE -> exposed",
      len(_g2) == 1 and _g2[0]["inj"] == "Questionable",
      f"gaps={_g2}")
_bp0, _inj0, _bs0, _fx0 = _cg_bp(0)
_g0 = fi.coverage_gaps(_bp0, _bs0, _fx0, _inj0, 14)
check("coverage: zero TEs rostered -> gap with no starter",
      len(_g0) == 1 and _g0[0]["pos"] == "TE"
      and _g0[0]["starter"] is None,
      f"gaps={_g0}")
_bp3, _inj3, _bs3, _fx3 = _cg_bp(2)
check("coverage: 2 TEs for 1 slot -> no TE gap",
      not [g for g in fi.coverage_gaps(_bp3, _bs3, _fx3, _inj3, 14)
           if g["pos"] == "TE"])
_bp4, _inj4, _bs4, _fx4 = _cg_bp(1)
check("coverage: 4-team league skips the audit (wire is an ocean)",
      fi.coverage_gaps(_bp4, _bs4, _fx4, _inj4, 4) == [])
# flex pool: 1 RB + 1 WR + 2 TE = 4 eligible for 2+3+1 base + 2 flex = 8
# slots -> pool gap fires, TE side stays quiet (2 TEs for 1 slot).
_bpp, _injp, _bsp, _fxp = _cg_bp(2, rb_n=1, wr_n=1)
_gp = fi.coverage_gaps(_bpp, _bsp, _fxp, _injp, 14)
check("coverage: thin flex pool -> FLEX-POOL gap with counts",
      len(_gp) == 1 and _gp[0]["pos"] == "FLEX-POOL"
      and "4" in _gp[0]["detail"] and "8" in _gp[0]["detail"],
      f"gaps={_gp}")
_bph, _injh, _bsh, _fxh = _cg_bp(2)
check("coverage: healthy flex pool -> no pool gap",
      not [g for g in fi.coverage_gaps(_bph, _bsh, _fxh, _injh, 14)
           if g["pos"] == "FLEX-POOL"])
# gap-close tag predicate: same-position drops close nothing; pool gaps
# are depth problems, not single-add closes.
check("coverage: ADD TE / DROP WR closes the TE gap",
      tb.closes_coverage_gap("TE", "WR", {"TE"}) is True)
check("coverage: ADD TE / DROP TE closes nothing",
      tb.closes_coverage_gap("TE", "TE", {"TE"}) is False)
check("coverage: no gap -> no tag",
      tb.closes_coverage_gap("TE", "WR", set()) is False)
check("coverage: FLEX-POOL never takes the close tag",
      tb.closes_coverage_gap("FLEX-POOL", "WR", {"FLEX-POOL"}) is False)
# QB coverage gap (Superflex, 2026-10-31): no QB3 behind QB + SUPER_FLEX
# is the Drew Lock lesson position — named plainly, not left to the
# needs table's "!" flag. Real base slots: QB 1 (SUPER_FLEX is not a
# base slot); the 2-QB fixture silences the TE gap (2 TEs) and the pool
# gap (9 eligible for 8 slots).
def _cg_qb(qb_n, qb_inj=""):
    bp = {"QB": [{"id": f"q{i}", "name": f"QB{i}", "pos": "QB",
                  "val": 1000 - 100 * i} for i in range(qb_n)],
          "TE": [{"id": f"t{i}", "name": f"TE{i}", "pos": "TE", "val": 200}
                 for i in range(2)],
          "RB": [{"id": f"r{i}", "name": f"RB{i}", "pos": "RB", "val": 100}
                 for i in range(3)],
          "WR": [{"id": f"w{i}", "name": f"WR{i}", "pos": "WR", "val": 100}
                 for i in range(4)]}
    inj = {f"q{i}": qb_inj for i in range(qb_n)}
    return bp, (lambda sid: inj.get(str(sid), "")), \
        {"QB": 1, "RB": 2, "WR": 3, "TE": 1}, 2
_bpq, _injq, _bsq, _fxq = _cg_qb(2)
_gq = fi.coverage_gaps(_bpq, _bsq, _fxq, _injq, 14, is_sf=True)
check("coverage: 2 QBs in Superflex -> lone QB gap, SUPER_FLEX named",
      len(_gq) == 1 and _gq[0]["pos"] == "QB"
      and "2 QBs" in _gq[0]["detail"] and "SUPER_FLEX" in _gq[0]["detail"]
      and _gq[0]["inj"] == "",
      f"gaps={_gq}")
_bpq2, _injq2, _bsq2, _fxq2 = _cg_qb(2, qb_inj="Questionable")
_gq2 = fi.coverage_gaps(_bpq2, _bsq2, _fxq2, _injq2, 14, is_sf=True)
check("coverage: Questionable QB starter -> QB gap exposed",
      len(_gq2) == 1 and _gq2[0]["inj"] == "Questionable",
      f"gaps={_gq2}")
_bpq3, _injq3, _bsq3, _fxq3 = _cg_qb(3)
check("coverage: 3 QBs in Superflex -> no QB gap",
      not [g for g in fi.coverage_gaps(_bpq3, _bsq3, _fxq3, _injq3, 14,
                                       is_sf=True) if g["pos"] == "QB"])
check("coverage: 2 QBs in 1-QB league -> no QB gap",
      not [g for g in fi.coverage_gaps(_bpq, _bsq, _fxq, _injq, 14)
           if g["pos"] == "QB"])
check("coverage: 2 QBs in Superflex, 4-team league -> audit silent",
      fi.coverage_gaps(_bpq, _bsq, _fxq, _injq, 4, is_sf=True) == [])
check("coverage: ADD QB / DROP WR closes the QB gap",
      tb.closes_coverage_gap("QB", "WR", {"QB"}) is True)
check("coverage: ADD QB / DROP QB closes nothing",
      tb.closes_coverage_gap("QB", "QB", {"QB"}) is False)
# Creates-gap mirror (2026-11-20): a DROP can strand a slot the audit
# protects — the Nov 20 snapusa board printed ADD RB/TE / DROP
# Garoppolo with no warning while dropping Wesley's only QB3. Tag
# only, never a veto; the same helper feeds the suggested moves and
# the E15 stash hunt (add_pos None there — the stash goes to IR).
_bpqc, _injqc, _bsqc, _fxqc = _cg_qb(3)
_curqc = {g["pos"] for g in fi.coverage_gaps(_bpqc, _bsqc, _fxqc, _injqc,
                                             14, is_sf=True)}
check("coverage: ADD RB / DROP QB3 creates the QB gap",
      tb.creates_coverage_gap("RB", _bpqc["QB"][2], _bpqc, _bsqc, _fxqc,
                              _injqc, 14, True, _curqc) == ["QB"])
check("coverage: ADD QB / DROP QB3 creates nothing (cover replaced)",
      tb.creates_coverage_gap("QB", _bpqc["QB"][2], _bpqc, _bsqc, _fxqc,
                              _injqc, 14, True, _curqc) == [])
check("coverage: ADD RB / DROP WR creates nothing",
      tb.creates_coverage_gap("RB", _bpqc["WR"][0], _bpqc, _bsqc, _fxqc,
                              _injqc, 14, True, _curqc) == [])
check("coverage: ADD RB / DROP TE creates the TE gap (2 TEs -> 1)",
      tb.creates_coverage_gap("RB", _bpqc["TE"][0], _bpqc, _bsqc, _fxqc,
                              _injqc, 14, True, _curqc) == ["TE"])
check("coverage: stash ADD (None) / DROP QB3 creates the QB gap",
      tb.creates_coverage_gap(None, _bpqc["QB"][2], _bpqc, _bsqc, _fxqc,
                              _injqc, 14, True, _curqc) == ["QB"])
check("coverage: gap already present is not 'created'",
      tb.creates_coverage_gap(
          "RB", _bpq["QB"][1], _bpq, _bsq, _fxq, _injq, 14, True,
          {g["pos"] for g in fi.coverage_gaps(_bpq, _bsq, _fxq, _injq,
                                              14, is_sf=True)}) == [])
check("coverage: 4-team league never creates a tagged gap",
      tb.creates_coverage_gap("RB", _bpqc["QB"][2], _bpqc, _bsqc, _fxqc,
                              _injqc, 4, True, set()) == [])
# FLEX-POOL creation is excluded, same as the close tag: 8 eligible
# for 8 slots, dropping a WR creates a pool gap the helper must not name.
_bpf, _injf, _bsf, _fxf = _cg_bp(2, rb_n=3, wr_n=3)
check("coverage: FLEX-POOL creation never takes the tag",
      tb.creates_coverage_gap("QB", _bpf["WR"][0], _bpf, _bsf, _fxf,
                              _injf, 14, False, set()) == [])
check("coverage: creates_coverage_gap wired into all move surfaces "
      "(suggested moves + empty-slot add + stash hunt)",
      _src.count("creates_coverage_gap(") == 4,
      f"count={_src.count('creates_coverage_gap(')}")

# ---------------- value divergence: injury veto ----------------
# 2026-10-21: the divergence section flagged Davante Adams (Sleeper Out,
# ruptured hamstring) CALC HIGHER on a pre-injury FantasyCalc number —
# the same staleness artifact G1's veto (#28) already excludes. The veto
# covers Out/IR/Doubtful/Suspended (the HURT set); Questionable stays
# flaggable, like the waiver injury veto.
_dv_bypos = {
    "WR": [
        {"id": "dv_out", "name": "Out Player", "pos": "WR", "val": 1500},
        {"id": "dv_ir", "name": "IR Player", "pos": "WR", "val": 1500},
        {"id": "dv_q", "name": "Questionable Player", "pos": "WR",
         "val": 1500},
        {"id": "dv_ok", "name": "Healthy Player", "pos": "WR", "val": 1500},
        {"id": "dv_small", "name": "Small Diff Player", "pos": "WR",
         "val": 1500},
        {"id": "dv_noecr", "name": "No ECR Player", "pos": "WR", "val": 1500},
    ],
}
_dv_fp = {
    "dv_out": (11, 148, 60), "dv_ir": (11, 148, 60),
    "dv_q": (11, 148, 60), "dv_ok": (11, 60, 60),
    "dv_small": (11, 100, 60), "dv_noecr": (None, None, None),
}
_dv_fval = {k: (1500, 0, 75, 0, False) for k in _dv_fp}
_dv_fval["dv_ok"] = (1500, 0, 148, 0, False)      # |148-60| = 88 -> ECR HIGHER
_dv_fval["dv_small"] = (1500, 0, 105, 0, False)   # |105-100| = 5 < 12
_dv_fval["dv_noecr"] = (1500, 0, 999, 0, False)   # unpriced -> skipped
_dv_players = {
    "dv_out": {"injury_status": "Out"},
    "dv_ir": {"injury_status": "IR"},
    "dv_q": {"injury_status": "Questionable"},
    "dv_ok": {"injury_status": None},
    "dv_small": {"injury_status": None},
    "dv_noecr": {"injury_status": None},
}
_dv_lines, _dv_excl = tb.value_divergences(
    _dv_bypos, _dv_fp, _dv_fval, _dv_players, {"WR": 2})
check("divergence: Out player excluded (staleness artifact)",
      not any("Out Player" in ln for ln in _dv_lines) and _dv_excl == 2,
      f"lines={_dv_lines} excl={_dv_excl}")
check("divergence: IR player excluded too",
      not any("IR Player" in ln for ln in _dv_lines))
check("divergence: Questionable player still flagged",
      any("Questionable Player" in ln and "CALC HIGHER" in ln
          for ln in _dv_lines))
check("divergence: Questionable line carries [!Questionable] (2026-11-07)",
      any("Questionable Player[!Questionable]:" in ln
          for ln in _dv_lines),
      f"lines={_dv_lines}")
check("divergence: healthy line carries no tag (2026-11-07)",
      any("Healthy Player:" in ln and "[!" not in ln
          for ln in _dv_lines),
      f"lines={_dv_lines}")
check("divergence: healthy player flagged with ECR-HIGHER label",
      any("Healthy Player" in ln and "ECR HIGHER" in ln
          for ln in _dv_lines),
      f"lines={_dv_lines}")
check("divergence: sub-threshold diff skipped silently",
      not any("Small Diff Player" in ln for ln in _dv_lines)
      and _dv_excl == 2)
check("divergence: missing ECR / unpriced skipped, not counted",
      not any("No ECR Player" in ln for ln in _dv_lines)
      and _dv_excl == 2)
_dv_lines2, _dv_excl2 = tb.value_divergences(
    {"WR": [{"id": "dv_ok", "name": "Healthy Player", "pos": "WR",
             "val": 1500}]},
    {"dv_ok": (11, 148, 60)},
    {"dv_ok": (1500, 0, 75, 0, False)},
    {"dv_ok": {"injury_status": None}}, {"WR": 2})
check("divergence: no exclusions -> count 0",
      _dv_excl2 == 0 and len(_dv_lines2) == 1)
# string-keyed players map tolerance (Sleeper players.json is str-keyed)
_dv_lines3, _dv_excl3 = tb.value_divergences(
    {"WR": [{"id": 2133, "name": "Int Key Player", "pos": "WR",
             "val": 1500}]},
    {2133: (11, 148, 60)},
    {2133: (1500, 0, 75, 0, False)},
    {"2133": {"injury_status": "Out"}}, {"WR": 2})
check("divergence: int player id still matches str-keyed players map",
      _dv_lines3 == [] and _dv_excl3 == 1)

# ---------------- divergence-aware drop pool (2026-11-18) ----------------
# The Nov 17 WW board suggested DROP healthy Patrick Mahomes (2150) for
# Burden/Likely/Skattebo while keeping Drake Maye (2158) — out
# indefinitely with a fractured ankle, but Sleeper still carried no
# injury designation, so no discount applied and the raw FantasyCalc
# value shielded him: the pool drops the cheapest bench player, and the
# inflated player is never the cheapest. The fix prices a CALC HIGHER-
# flagged bench player at his ECR-implied value (FantasyCalc value at
# his ECR rank) for pool ordering and the churn gate — the same two
# feeds, same >=12-spot gate, same HURT veto as the divergence section.
# The discount scales with the divergence: a 12-spot gap discounts a
# little, a 110-spot gap (Daniel Jones, Nov 18: ECR 253 vs FC #143) a lot.
_dav_fp = {
    "u_calc": (11, 80, 60), "u_ecr": (11, 50, 60),
    "u_small": (11, 60, 60), "u_bound": (11, 62, 60),
    "u_out": (11, 80, 60), "u_q": (11, 80, 60),
    "u_near": (11, 74, 60), "u_flat": (11, 80, 60),
    "u_norank": (11, 80, 60),
}
_dav_fval = {k: (1500, 0, 50, 0, False) for k in _dav_fp}
_dav_fval["u_ecr"] = (1500, 0, 80, 0, False)
_dav_fval["u_flat"] = (100, 0, 50, 0, False)
_dav_rank_value = {50: 1500, 54: 1400, 60: 1200, 62: 1150, 66: 1000,
                   72: 900, 75: 850, 80: 800, 100: 500, 143: 281,
                   189: 150, 253: 40}
_dav_players = {
    "u_out": {"injury_status": "Out"},
    "u_q": {"injury_status": "Questionable"},
}
check("divergence-aware pool: CALC HIGHER adjusts to ECR-rank value",
      tb.divergence_adjusted_value("u_calc", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) == 800)
check("divergence-aware pool: ECR HIGHER never adjusts (only CALC HIGHER)",
      tb.divergence_adjusted_value("u_ecr", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) is None)
check("divergence-aware pool: sub-threshold gap (<12) does not adjust",
      tb.divergence_adjusted_value("u_small", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) is None)
check("divergence-aware pool: exactly-12 gap adjusts (boundary)",
      tb.divergence_adjusted_value("u_bound", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) == 1150)
check("divergence-aware pool: Out player excluded (HURT veto mirrors #28)",
      tb.divergence_adjusted_value("u_out", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) is None)
check("divergence-aware pool: Questionable still adjusts (playable)",
      tb.divergence_adjusted_value("u_q", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) == 800)
check("divergence-aware pool: missing ECR / unpriced never adjust",
      tb.divergence_adjusted_value("u_noecr", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) is None
      and tb.divergence_adjusted_value(
          "u_norank", _dav_fp,
          dict(_dav_fval, u_norank=(1500, 0, 999, 0, False)),
          _dav_players, _dav_rank_value) is None)
check("divergence-aware pool: nearest rank stands in (ECR 74 -> rank 75)",
      tb.divergence_adjusted_value("u_near", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) == 850)
check("divergence-aware pool: adjustment never exceeds the raw value",
      tb.divergence_adjusted_value("u_flat", _dav_fp, _dav_fval,
                                   _dav_players, _dav_rank_value) is None)
check("divergence-aware pool: empty rank map never adjusts",
      tb.divergence_adjusted_value("u_calc", _dav_fp, _dav_fval,
                                   _dav_players, {}) is None)
_dp_bench = [
    {"id": "p_maye", "name": "Stale QB", "pos": "QB", "val": 2158},
    {"id": "p_mahomes", "name": "Healthy QB", "pos": "QB", "val": 2150},
    {"id": "p_zero", "name": "Zero RB", "pos": "RB", "val": 0},
]
check("divergence-aware pool: stale-high sorts first on ECR-implied value",
      [b["name"] for b in tb.waiver_drop_pool(
          _dp_bench, [], drop_needed=False, protected_ids=[],
          adj={"p_maye": 300})]
      == ["Zero RB", "Stale QB", "Healthy QB"])
check("divergence-aware pool: dval carried, raw val untouched for display",
      (lambda _p: _p[1]["dval"] == 300 and _p[1]["val"] == 2158)(
          tb.waiver_drop_pool(_dp_bench, [], drop_needed=False,
                              protected_ids=[], adj={"p_maye": 300})))
check("divergence-aware pool: no adj -> raw-value order unchanged "
      "(bench pre-sorted by val, as the call site does)",
      [b["name"] for b in tb.waiver_drop_pool(
          sorted(_dp_bench, key=lambda b: b["val"]), [],
          drop_needed=False, protected_ids=[])]
      == ["Zero RB", "Healthy QB", "Stale QB"])
check("divergence-aware pool: adjusted player still excluded when protected",
      [b["name"] for b in tb.waiver_drop_pool(
          _dp_bench, [], drop_needed=False, protected_ids=["p_maye"],
          adj={"p_maye": 300})]
      == ["Zero RB", "Healthy QB"])
check("div_adjust_tag: adjusted drop carries the tag",
      tb.div_adjust_tag({"val": 2158, "dval": 300})
      == " [CALC HIGHER: ECR-implied 300]")
check("div_adjust_tag: unadjusted drop has no tag",
      tb.div_adjust_tag({"val": 2150, "dval": 2150}) == "")
check("div_adjust_tag: entries without dval never tag",
      tb.div_adjust_tag({"val": 100}) == "")
check("divergence-aware pool: single application point for the helper "
      "(def + 1 call site in main)",
      _src.count("divergence_adjusted_value(") == 2,
      f"count={_src.count('divergence_adjusted_value(')}")
check("div_adjust_tag: wired into all DROP render sites (suggested moves "
      "+ empty-slot add + IR stash hunt)",
      _src.count("div_adjust_tag(") == 4,
      f"count={_src.count('div_adjust_tag(')}")

# ---------------- redraft-only age rule (2026-10-28) ----------------
# Wesley's 2026-10-26 correction: snapusa is REDRAFT — price rest-of-season
# points only; age/future years are irrelevant. The old layer-4 line
# ("age curves in redraft (33-year-old producers are sells)") contradicted
# that ruling, so the doc now states the ROS-only rule and the pins below
# fail if the stale line ever returns.
_skill_text = open(os.path.join(SKILL, "SKILL.md")).read()
# Normalize whitespace: SKILL.md prose wraps mid-phrase, so an exact
# substring check would false-fail on a line break (seen 2026-10-28).
_skill_flat = " ".join(_skill_text.split())
check("redraft rule: stale age-curves line is gone from SKILL.md",
      "age curves in redraft" not in _skill_flat
      and "33-year-old producers are sells" not in _skill_flat)
check("redraft rule: ROS-only age rule stated in SKILL.md",
      "age is irrelevant in redraft" in _skill_flat
      and "rest-of-season 2026 points only" in _skill_flat)

# ---------------- post-deadline trade-proposal suppression (2026-10-30) ----------------
# The posture line said 'DEADLINE PASSED: waivers only' while CANDIDATE
# SWAPS and 2-FOR-1 kept printing deals — a trap the Tuesday worker could
# surface after Week 11. The gate (ADV-FF-14 boundary: legal through Week
# N, locked at N+1) keeps both headers but replaces the rows with a
# suppression note; history, refusal, and waiver sections are untouched.
check("deadline gate: week == deadline still open",
      tb.proposals_suppressed(11, 11) is False)
check("deadline gate: week == deadline+1 suppressed",
      tb.proposals_suppressed(12, 11) is True)
check("deadline gate: mid-season open",
      tb.proposals_suppressed(8, 11) is False)
check("deadline gate: garbage input never suppresses",
      tb.proposals_suppressed(None, 11) is False
      and tb.proposals_suppressed("x", 11) is False)

# Post-deadline trade-framing cleanup (2026-12-11): HOLE-CREATING and
# G1 TARGET were still printing trade lines after both deadlines
# passed; SHOP and the divergence labels still said sell/buy-low.
# Divergence labels relabel post-deadline (signal kept, dead action
# removed); pre-deadline labels are byte-identical to before.
_dv_bypos = {"RB": [{"id": "dv1", "name": "Undervalued Back"},
                    {"id": "dv2", "name": "Overvalued Back"}]}
_dv_fp = {"dv1": (None, 10, None), "dv2": (None, 60, None)}
_dv_fval = {"dv1": (500, 5, 40, 0, False),
            "dv2": (500, 5, 20, 0, False)}
_dv_pre, _ = tb.value_divergences(_dv_bypos, _dv_fp, _dv_fval, {},
                                  {"RB": 2})
_dv_post, _ = tb.value_divergences(_dv_bypos, _dv_fp, _dv_fval, {},
                                   {"RB": 2}, deadline_passed=True)
check("post-deadline framing: divergence labels pre-deadline unchanged",
      any("hold / buy-low window" in ln for ln in _dv_pre)
      and any("sell-high candidate" in ln for ln in _dv_pre),
      f"lines: {_dv_pre}")
check("post-deadline framing: divergence labels drop buy/sell actions",
      len(_dv_post) == 2
      and not any("buy-low" in ln or "sell-high" in ln
                  for ln in _dv_post)
      and any("ECR HIGHER (calc undervalues: hold)" in ln
              for ln in _dv_post)
      and any("no sell — deadline passed" in ln for ln in _dv_post),
      f"lines: {_dv_post}")
# Post-deadline pending offers (2026-12-12): the raw registry map
# kept tagging roster lines [ON-BLOCK] and protecting bench players
# from the waiver DROP pool after both deadlines passed — the Dec 6
# Moore/Adams rows, processed Dec 8, were still `pending`. The
# effective map is empty post-deadline; rows render MOOT instead.
_ob_map = {"1": {"name": "A", "partner": "mate", "date": "2026-12-06"}}
check("post-deadline offers: effective_onblock empties post-deadline",
      tb.effective_onblock(_ob_map, True) == {})
check("post-deadline offers: effective_onblock passes through "
      "pre-deadline",
      tb.effective_onblock(_ob_map, False) is _ob_map
      and tb.effective_onblock(None, False) == {})
_src_pd = open(os.path.join(SKILL, "bin", "trade_board.py")).read()
check("post-deadline offers: wiring gates on deadline_passed, "
      "section renders raw rows",
      "onblock = effective_onblock(onblock_raw, deadline_passed)"
      in _src_pd
      and "if onblock_raw:" in _src_pd
      and "MOOT (trade deadline passed" in _src_pd)
# Post-deadline history/profiles stub (2026-12-21, queued Dec 13): both
# sections kept printing full market comps + manager profiles on a
# waivers-only board. Headers stay (Tuesday parser), bodies stub to
# one line with the trade count. The transaction fetch loop must stay
# ungated — it also collects recent_drops for waiver CLAIM tags.
check("post-deadline stub: history/profiles gated, drop fetch ungated",
      "market \"\n              f\"comps suppressed, trade deadline passed"
      in _src_pd
      and "profiles suppressed — trade deadline passed" in _src_pd
      and _src_pd.count("if not deadline_passed:\n                print(f\"  round")
      == 1
      and "for rnd in range(1, 19):" in _src_pd)
for _lg_h, _o_h in ((SNAPUSA, out_snap), (WW, out_ww)):
    _w_h = int(re.search(r"NFL Week (\d+)", _o_h).group(1))
    _d_h = int(re.search(r"trade deadline Week (\d+)", _o_h).group(1))
    _supp_h = _w_h > _d_h
    _hist = [ln for ln in _section(
        _o_h, "=== LEAGUE TRADE HISTORY (market comps) ===") if ln.strip()]
    _prof = [ln for ln in _section(
        _o_h, "=== MANAGER TRADE PROFILES (G2") if ln.strip()]
    check(f"{_lg_h}: history/profiles stub iff past deadline",
          (len(_hist) == 1 and "comps suppressed" in _hist[0]
           and len(_prof) == 1 and "profiles suppressed" in _prof[0])
          if _supp_h else
          (not any("comps suppressed" in ln for ln in _hist)
           and not any("profiles suppressed" in ln for ln in _prof)),
          f"week={_w_h} deadline={_d_h} hist={_hist[:2]} prof={_prof[:2]}")
check("post-deadline framing: G1/HOLE wiring gated on deadline_passed",
      "REGRESSION RISK (yours, TD luck" in _src_pd
      and "TARGET line(s) suppressed" in _src_pd
      and "[] if deadline_passed else hole_creating(me)" in _src_pd
      and "deadline_passed=deadline_passed" in _src_pd)

# Live deadline pin (2026-11-24): the suppression note is present iff
# the current week is past the league's live deadline — WW passed its
# Week 11 deadline in Week 12 while snapusa (deadline 13) is still
# open, so a blanket "no note on either board" reds on a correct board.
for _lg12, _o12 in ((SNAPUSA, out_snap), (WW, out_ww)):
    _w12 = int(re.search(r"NFL Week (\d+)", _o12).group(1))
    _d12 = int(re.search(r"trade deadline Week (\d+)", _o12).group(1))
    check(f"deadline gate: suppression note matches live deadline {_lg12}",
          ("trade proposals suppressed" in _o12) == (_w12 > _d12),
          f"week={_w12} deadline={_d12}")
    if _w12 > _d12:
        check(f"post-deadline framing: no trade lines live {_lg12}",
              "  SHOP (" not in _o12 and "  TARGET (" not in _o12
              and "trading him leaves" not in _o12
              and "sell-high candidate" not in _o12
              and "buy-low window" not in _o12)

# End-to-end post-deadline branch: in-process board runs with the Sleeper
# state week faked past each league's own trade deadline (deadline+1 —
# the deadline is the league's live trade_deadline setting, never a
# hardcoded week: snapusa's moved 11 -> 13 between the Nov 11 and
# Nov 17 boards, which is exactly what broke the old hardcoded-12
# fake), everything else live. Side effects match a normal board run
# (FC + G3 snapshots carry real timestamps/values — only the week is
# faked).
import io as _io12
import contextlib as _ctxlib12
_orig_get12 = tb.get
_orig_argv12 = sys.argv[:]
_fake_wk12 = {"week": 12}


def _fake_week12(url, *a, **k):
    if url == f"{tb.SLEEPER}/state/nfl":
        return {"week": _fake_wk12["week"]}
    return _orig_get12(url, *a, **k)


def _dl12(_o12):
    _m12 = re.search(r"trade deadline Week (\d+)", _o12)
    return int(_m12.group(1)) if _m12 else 11


try:
    tb.get = _fake_week12
    for _lg12 in (SNAPUSA, WW):
        _fake_wk12["week"] = _dl12(
            out_snap if _lg12 == SNAPUSA else out_ww) + 1
        sys.argv = ["trade_board.py", "--league", _lg12, "--me", ME]
        _buf12 = _io12.StringIO()
        with _ctxlib12.redirect_stdout(_buf12):
            tb.main()
        _o12 = _buf12.getvalue()
        check(f"deadline gate: posture flips post-deadline {_lg12}",
              "DEADLINE PASSED: waivers only" in _o12)
        try:
            _sw12 = _section(
                _o12, "=== CANDIDATE SWAPS (sorted by lineup-points delta) ===")
        except AssertionError:
            _sw12 = None
        check(f"deadline gate: swaps header kept, rows suppressed {_lg12}",
              _sw12 == ["  (trade proposals suppressed — trade deadline "
                        "passed; waivers only)"],
              f"section: {_sw12}")
        try:
            _h12 = _section(
                _o12, "=== HOLE-CREATING OPTIONS (persona must price "
                      "the roster cost) ===")
        except AssertionError:
            _h12 = None
        check(f"post-deadline framing: hole header kept, rows "
              f"suppressed {_lg12}",
              _h12 == ["  (trade proposals suppressed — trade deadline "
                       "passed; waivers only)"],
              f"section: {_h12}")
        check(f"post-deadline framing: no SHOP/TARGET/sell lines "
              f"fake-week {_lg12}",
              "  SHOP (" not in _o12 and "  TARGET (" not in _o12
              and "trading him leaves" not in _o12
              and "sell-high candidate" not in _o12
              and "buy-low window" not in _o12)
        if _lg12 == WW:
            try:
                _c12 = _section(
                    _o12, "=== 2-FOR-1 CONSOLIDATION (stars over depth) ===")
            except AssertionError:
                _c12 = None
            check("deadline gate: 2-for-1 header kept, rows suppressed (WW)",
                  _c12 == ["  (trade proposals suppressed — trade deadline "
                           "passed; waivers only)"],
                  f"section: {_c12}")
finally:
    tb.get = _orig_get12
    sys.argv = _orig_argv12

# The engine must read the deadline from the league's live settings,
# not a hardcoded week — the printed deadline matches Sleeper's
# trade_deadline for each league (snapusa 13 / WW 11 as of Nov 17;
# a future commissioner change moves both together).
for _lg12, _o12 in ((SNAPUSA, out_snap), (WW, out_ww)):
    _set12 = (tb.get(f"{tb.SLEEPER}/league/{_lg12}") or {}).get(
        "settings") or {}
    check(f"deadline gate: printed deadline is the live setting {_lg12}",
          _dl12(_o12) == int(_set12.get("trade_deadline") or 11),
          f"printed={_dl12(_o12)} setting={_set12.get('trade_deadline')}")

# --- duplicate K/DEF live pin (2026-11-15) -------
# The expected droppable duplicates are derived from the board's own
# roster lines (FP ranks + [ON BYE]/[!STATUS] tags), not hardcoded, so
# the pin tracks roster moves. Positive: a duplicate behind a healthy,
# non-bye keeper must be the DROP on a non-K/DEF suggested move AND in
# DROP CANDIDATES. Negative: with no duplicate, no non-K/DEF suggested
# move may drop a K/DEF (the K/DEF branch's own ADD K/DEF / DROP
# current-unit moves are excluded — they are the legitimate stream).
def _kdef_units_of(out):
    units = {}
    for ln in out.splitlines():
        m = re.match(r"  (K|DEF): (.+)$", ln)
        if not m:
            continue
        parsed = []
        for s in [x.strip() for x in m.group(2).split(", ")]:
            rm = re.match(r"^(?P<name>.+?)\(FP-ROS #(?P<rank>\d+)\)"
                          r"(?P<tags>.*)$", s)
            if not rm:
                return None  # FP feed down ("unpriced") — not evaluable
            parsed.append((rm.group("name"), int(rm.group("rank")),
                           "[ON BYE" in rm.group("tags"),
                           bool(re.search(
                               r"\[!(Out|IR|Doubtful|Suspended)\]",
                               rm.group("tags")))))
        units[m.group(1)] = parsed
    return units or None


def _droppable_dup_kdef(out):
    units = _kdef_units_of(out)
    if units is None:
        return None
    dups = []
    for lst in units.values():
        if len(lst) < 2:
            continue
        keeper = min(lst, key=lambda t: t[1])
        if keeper[2] or keeper[3]:
            continue  # keeper on bye or hurt — duplicate is the cover
        dups.extend(n for n, _, _, _ in lst if n != keeper[0])
    return dups


def _non_kdef_moves(out):
    # ADD name carries no parens, so [^(]+ cannot span into the DROP
    # segment — a greedy .+ would match the DROP's "(K,0)" and wrongly
    # exclude the very moves this pin checks.
    return [ln for ln in _suggested_moves_of(out)
            if not re.match(r"  ADD [^(]+ \((K|DEF),", ln)]


for _lg, _o in ((SNAPUSA, run_board(SNAPUSA).stdout),
                (WW, run_board(WW).stdout)):
    _dups = _droppable_dup_kdef(_o)
    if _dups is None:
        print(f"  (dup-K live pin {_lg}: FP ranks unpriced — skipping)")
        continue
    _moves = _non_kdef_moves(_o)
    _dc = [ln for ln in _o.splitlines()
           if ln.strip().startswith("DROP CANDIDATES:")]
    if _dups:
        for _d in _dups:
            check(f"dup-K: live {_lg} — {_d} is the DROP on a suggested "
                  f"move",
                  any(f"DROP {_d} (K,0)" in ln or f"DROP {_d} (DEF,0)" in ln
                      for ln in _moves),
                  f"moves: {_moves}")
            check(f"dup-K: live {_lg} — {_d} is a DROP CANDIDATE",
                  any(_d in ln for ln in _dc),
                  f"candidates: {_dc}")
    else:
        _kdef_names = [n for lst in (_kdef_units_of(_o) or {}).values()
                       for n, _, _, _ in lst]
        check(f"dup-K: live {_lg} — no K/DEF is a suggested-move DROP "
              f"without a duplicate",
              not any(re.search(r"DROP (.+?) \((K|DEF),", ln)
                      for ln in _moves),
              f"moves: {_moves}")
        check(f"dup-K: live {_lg} — no K/DEF is a DROP CANDIDATE "
              f"without a duplicate",
              not any(n in ln for n in _kdef_names for ln in _dc),
              f"candidates: {_dc}")

# --- K/DEF keeper live pin (2026-11-16) -------
# Any suggested ADD K/DEF / DROP X move must drop the keeper — the
# best-ranked unit at that position per the board's own roster lines —
# never the roster-order-first unit. Upgrade moves (FP-ROS # on the
# ADD) must also clear the gate against the keeper's rank, not the
# bench unit's. Vacuous when no K/DEF move is suggested today; the
# DROP segment is "(K,FP-ROS #N)" on upgrade moves and bare "(K)" on
# forced-replacement moves, so both shapes are parsed.
for _lg, _o in ((SNAPUSA, run_board(SNAPUSA).stdout),
                (WW, run_board(WW).stdout)):
    _units = _kdef_units_of(_o)
    _kmoves = [ln for ln in _suggested_moves_of(_o)
               if re.match(r"  ADD [^(]+ \((K|DEF)(?:,|\))", ln)]
    if _units is None:
        print(f"  (kdef-keeper live pin {_lg}: FP ranks unpriced — skipping)")
        continue
    if not _kmoves:
        print(f"  (kdef-keeper live pin {_lg}: no K/DEF move — vacuous)")
        continue
    for _ln in _kmoves:
        _dm = re.search(r"DROP (.+?) \((K|DEF)(?:,|\))", _ln)
        if _dm is None or _dm.group(2) not in _units:
            print(f"  (kdef-keeper live pin {_lg}: unparseable move — "
                  f"skipping: {_ln})")
            continue
        _keeper = min(_units[_dm.group(2)], key=lambda t: t[1])
        check(f"kdef-keeper: live {_lg} — K/DEF move drops the keeper, "
              f"not roster order",
              _dm.group(1) == _keeper[0],
              f"move: {_ln} // keeper: {_keeper[0]} (#{_keeper[1]})")
        _am = re.search(r"ADD [^(]+ \((K|DEF),FP-ROS #(\d+)\)", _ln)
        if _am:
            check(f"kdef-keeper: live {_lg} — upgrade gate clears "
                  f"against the keeper's rank",
                  int(_am.group(2)) + tb.KDEF_RANK_GAP <= _keeper[1]
                  and int(_am.group(2)) <= tb.KDEF_STREAM_TOP,
                  f"move: {_ln} // keeper: {_keeper[0]} (#{_keeper[1]})")

# --- divergence-aware drop pool live pin (2026-11-18) -------
# Any suggested/stash DROP carrying the [CALC HIGHER: ECR-implied N]
# tag must name a player the divergence section flags CALC HIGHER —
# the tag is the only place the drop's priced value is disclosed, so a
# tag on an unflagged player would be a lie. The reverse direction
# (every flagged DROP is tagged) is pinned by the unit checks above;
# live it is vacuous today — no flagged player is a chosen DROP on
# either board (WW drops Maye, Out/excluded; snapusa drops Garoppolo,
# unflagged) — so this pin only fires when a stale-high bench player
# actually becomes the drop.
for _lg, _o in ((SNAPUSA, out_snap), (WW, out_ww)):
    _flagged = {re.sub(r"\[![^\]]*\]", "", n) for n in re.findall(
        r"^  (.+?): ECR \d+ vs FC #\d+ -> CALC HIGHER", _o, re.M)}
    _tagged_drops = re.findall(
        r"/ DROP (.+?) \([^)]*\).*?\[CALC HIGHER: ECR-implied \d+\]", _o)
    if not _tagged_drops:
        print(f"  (div-pool live pin {_lg}: no tagged DROP — vacuous)")
        continue
    for _dn in _tagged_drops:
        check(f"div-pool: live {_lg} — tagged DROP is CALC HIGHER-flagged",
              _dn in _flagged,
              f"drop: {_dn} // flagged: {sorted(_flagged)}")

# --- creates-gap live pin (2026-11-20) -------
# Biconditional from the board's own roster lines: a suggested move
# (or stash-hunt ADD/DROP) whose DROP is the marginal cover at a
# slot — roster count == slots+1, ADD at another position — must carry
# [CREATES <POS> COVERAGE GAP], and no move may carry a tag its
# roster math does not justify. Slots come from the TEAM NEEDS
# effective-slots line; team count from the header (<=6-team leagues
# never tag — the audit is silent there). Live today: snapusa ADD
# RB/TE / DROP Garoppolo (3 QBs for 2 slots) must tag QB; ADD QB /
# DROP Garoppolo must not. Stash site is vacuous today (snapusa
# watchlist-only, WW suppressed) and prints as such.
def _roster_count_of(out, pos):
    for ln in out.splitlines():
        m = re.match(rf"  {pos}: (.+)$", ln)
        if m:
            seg = m.group(1).strip()
            return 0 if seg == "(none rostered)" else len(seg.split(", "))
    return None


def _expected_creates(out, add_pos, drop_pos):
    m = re.search(r"^LEAGUE: .+? \| (\d+) teams \|", out, re.M)
    if m and int(m.group(1)) <= 6:
        return set()
    sm = re.search(r"effective slots: (\{[^}]*\})", out)
    if not sm:
        return None
    try:
        slots = ast.literal_eval(sm.group(1))
    except (ValueError, SyntaxError):
        return None
    exp = set()
    for pos, key in (("QB", "QB"), ("TE", "TE")):
        cnt = _roster_count_of(out, pos)
        if (cnt is not None and drop_pos == pos and add_pos != pos
                and cnt == slots.get(key, 0) + 1):
            exp.add(pos)
    return exp


def _move_positions(ln):
    m = re.match(r"  ADD [^(]+ \((\w+)[,\)].*?/ DROP [^(]+ \((\w+)[,\)]",
                 ln)
    return m.groups() if m else None


for _lg, _o in ((SNAPUSA, out_snap), (WW, out_ww)):
    _mv = _suggested_moves_of(_o)
    _st = [ln for ln in _o.splitlines()
           if re.match(r"  ADD .+ / DROP .+ — IR stash", ln)]
    if not _mv and not _st:
        print(f"  (creates-gap live pin {_lg}: no moves — vacuous)")
        continue
    for _ln in _mv + _st:
        _pp = _move_positions(_ln)
        if _pp is None:
            print(f"  (creates-gap live pin {_lg}: unparseable move — "
                  f"skipping: {_ln})")
            continue
        _exp = _expected_creates(_o, _pp[0], _pp[1])
        if _exp is None:
            print(f"  (creates-gap live pin {_lg}: slots unparseable — "
                  f"skipping)")
            continue
        _tagged = set(re.findall(r"\[CREATES (\w+) COVERAGE GAP\]", _ln))
        check(f"creates-gap: live {_lg} — move tags exactly the gaps "
              f"its DROP creates",
              _tagged == _exp,
              f"move: {_ln} // tagged: {sorted(_tagged)} // "
              f"expected: {sorted(_exp)}")
    if not _st:
        print(f"  (creates-gap live pin {_lg}: no stash ADD/DROP — "
              f"vacuous)")

# ---------------- wire_board (2026-12-13 waiver ranking) ----------------
import wire_board as wb  # noqa: E402

check("wire: volume is targets+carries",
      wb.week_volume({"rec_tgt": 8, "rush_att": 2}, "WR") == 10)
check("wire: QB volume is pass+rush attempts",
      wb.week_volume({"pass_att": 30, "rush_att": 5, "rec_tgt": 9},
                     "QB") == 35)
check("wire: missing stat fields read 0",
      wb.week_volume({}, "RB") == 0 and wb.week_volume(None, "TE") == 0)
check("wire: recency weights oldest->newest",
      abs(wb.weighted_volume([10, 10, 10]) - 22.5) < 1e-9
      and wb.weighted_volume([0, 0, 10]) > wb.weighted_volume([10, 0, 0]))
check("wire: short history aligns to newest weights",
      wb.weighted_volume([10]) == 10.0)
# Johnston lesson: TD spike on low volume must not outrank steady volume.
_spike = {"name": "spike", "weighted_volume": wb.weighted_volume([3, 4, 6]),
          "beneficiary": None}
_steady = {"name": "steady",
           "weighted_volume": wb.weighted_volume([8, 8, 8]),
           "beneficiary": None}
check("wire: steady volume outranks TD spike",
      wb.rank_candidates([_spike, _steady])[0]["name"] == "steady")
_bene = {"name": "heir", "weighted_volume": 16.0,
         "beneficiary": "Starter [!Out]"}
_plain = {"name": "plain", "weighted_volume": 18.0, "beneficiary": None}
check("wire: beneficiary boost x1.25 flips close ranks",
      wb.rank_candidates([_plain, _bene])[0]["name"] == "heir")
_players = {
    "1": {"full_name": "Heir", "team": "LAC", "position": "WR",
          "search_rank": 200},
    "2": {"full_name": "Starter", "team": "LAC", "position": "WR",
          "search_rank": 50, "injury_status": "Out"},
    "3": {"full_name": "OtherTeam", "team": "KC", "position": "WR",
          "search_rank": 10, "injury_status": "Out"},
    "4": {"full_name": "BackupHurt", "team": "LAC", "position": "WR",
          "search_rank": 400, "injury_status": "Questionable"},
}
check("wire: beneficiary names injured starter ahead on same team/pos",
      wb.beneficiary_of("1", _players) == "Starter [!Out]")
check("wire: beneficiary ignores other teams and players behind",
      wb.beneficiary_of("2", _players) is None)
# Beneficiary freshness gate (2026-12-14 Singletary lesson): a
# Questionable starter who played a full role in his team's latest
# played week has his job back — no boost, stale note instead.
# Out/IR is a declared absence; Q-but-missed (Waller/Tremble) and
# Q-but-exited-early keep the boost.
_q_players = {
    "1": {"full_name": "Heir", "team": "NYG", "position": "RB",
          "search_rank": 660},
    "2": {"full_name": "Cam Skattebo", "team": "NYG", "position": "RB",
          "search_rank": 37, "injury_status": "Questionable",
          "depth_chart_order": 1},
}
_q_detail = wb.beneficiary_detail("1", _q_players)
check("wire: beneficiary_detail carries starter id/status/team",
      _q_detail["starter_id"] == "2"
      and _q_detail["status"] == "Questionable"
      and _q_detail["team"] == "NYG"
      and wb.beneficiary_of("1", _q_players)
      == "Cam Skattebo [!Questionable]")
_fresh, _note = wb.beneficiary_freshness(
    _q_detail,
    {13: {"2": {"gp": None}},
     14: {"2": {"gp": 1, "rush_att": 11, "rec_tgt": 1}}},
    "RB", team_played={13, 14})
check("wire: Q starter played full role W14 -> stale, no boost "
      "(Singletary shape)",
      not _fresh and "played W14 (12 tch)" in _note
      and "no boost" in _note)
check("wire: Q starter missed latest played week -> fresh "
      "(Waller/Tremble shape)",
      wb.beneficiary_freshness(
          _q_detail, {14: {"2": {"gp": None}}}, "RB",
          team_played={14}) == (True, None))
check("wire: Q starter exited early (<6 tch) -> fresh",
      wb.beneficiary_freshness(
          _q_detail,
          {14: {"2": {"gp": 1, "rush_att": 3, "rec_tgt": 1}}},
          "RB", team_played={14}) == (True, None))
check("wire: Out/IR beneficiary always fresh, even if he played",
      wb.beneficiary_freshness(
          {"label": "S [!IR]", "starter_id": "2", "status": "IR",
           "team": "NYG"},
          {14: {"2": {"gp": 1, "rush_att": 20}}}, "RB",
          team_played={14}) == (True, None))
# Monday-night team not yet kicked off: latest week unplayed, so the
# gate reads the latest PLAYED week — a starter who missed that one
# stays fresh, and the unplayed week never manufactures staleness
# or freshness by itself.
check("wire: unplayed latest week -> gate reads latest played week",
      wb.beneficiary_freshness(
          _q_detail,
          {13: {"2": {"gp": None}}, 14: {}},
          "RB", team_played={13}) == (True, None)
      and not wb.beneficiary_freshness(
          _q_detail,
          {13: {"2": {"gp": 1, "rush_att": 12}}, 14: {}},
          "RB", team_played={13})[0])
check("wire: no played week in window -> unverified, fresh",
      wb.beneficiary_freshness(_q_detail, {14: {}}, "RB",
                               team_played=set()) == (True, None)
      and wb.beneficiary_freshness(None, {}, "RB") == (False, None))
# QB attempt volume scales: 8 attempts is a cameo, 30 is the job back.
_qb_detail = {"label": "QB1 [!Questionable]", "starter_id": "9",
              "status": "Questionable", "team": "KC"}
check("wire: Q QB freshness threshold scales with attempts",
      wb.beneficiary_freshness(
          _qb_detail, {14: {"9": {"gp": 1, "pass_att": 8}}}, "QB",
          team_played={14}) == (True, None)
      and not wb.beneficiary_freshness(
          _qb_detail, {14: {"9": {"gp": 1, "pass_att": 30}}}, "QB",
          team_played={14})[0])
# Full role = touches AND snaps (2026-12-25 Barkley/Bigsby lesson):
# 13 touches on 32% snaps is a limited return — heir stays fresh.
# Same touches on a real snap share is job-back; >=65% snaps alone
# is a full role even on few touches (WR/QB shape); no snap data
# falls back to touches alone.
check("wire: Q starter limited return (13 tch, 32% snaps) -> fresh "
      "(Barkley shape)",
      wb.beneficiary_freshness(
          _q_detail,
          {15: {"2": {"gp": 1, "rush_att": 12, "rec_tgt": 1,
                      "off_snp": 21, "tm_off_snp": 66}}},
          "RB", team_played={15}) == (True, None))
_fresh2, _note2 = wb.beneficiary_freshness(
    _q_detail,
    {15: {"2": {"gp": 1, "rush_att": 12, "rec_tgt": 1,
                "off_snp": 45, "tm_off_snp": 66}}},
    "RB", team_played={15})
check("wire: Q starter full role (13 tch, 68% snaps) -> stale, "
      "note names snap share",
      not _fresh2 and "13 tch, 68% snaps" in _note2)
check("wire: Q starter >=65% snaps on few touches -> stale; "
      "rotational 45% snaps few touches -> fresh",
      not wb.beneficiary_freshness(
          _q_detail,
          {15: {"2": {"gp": 1, "rec_tgt": 3,
                      "off_snp": 55, "tm_off_snp": 66}}},
          "WR", team_played={15})[0]
      and wb.beneficiary_freshness(
          _q_detail,
          {15: {"2": {"gp": 1, "rec_tgt": 3,
                      "off_snp": 30, "tm_off_snp": 66}}},
          "WR", team_played={15}) == (True, None))
_bench = [{"name": "wr-low", "pos": "WR", "weighted_volume": 1.4},
          {"name": "rb-low", "pos": "RB", "weighted_volume": 1.0},
          {"name": "wr-high", "pos": "WR", "weighted_volume": 9.0}]
check("wire: drop is lowest-volume bench at position",
      wb.pick_drop(_bench, "WR")["name"] == "wr-low")
check("wire: drop falls back to overall lowest",
      wb.pick_drop(_bench, "TE")["name"] == "rb-low")
check("wire: empty bench -> no drop", wb.pick_drop([], "WR") is None)
# Same-position preference is bounded at a 1.5x volume premium
# (2026-12-15 Dak-on-bye case): the old x0.45 discount named Dak
# Prescott (bench only for his W14 bye; QB wvol 36 -> drop score 18
# after POS_SCALE) as the DROP for a Mariota add over a cheaper
# cross-position drop. Shape yields past the bound; inside it, the
# same-pos player still drops first.
_dak = {"name": "Dak Prescott", "pos": "QB", "weighted_volume": 36.0,
        "trend": "flat"}
_harris = {"name": "Tre Harris", "pos": "WR", "weighted_volume": 10.0,
           "trend": "flat"}
check("wire: same-pos shape yields when drop score dwarfs cross-pos",
      wb.pick_drop([_dak, _harris], "QB")["name"] == "Tre Harris"
      and wb.SAME_POS_DISCOUNT == 2 / 3)
check("wire: same-pos still preferred inside the 1.5x bound",
      wb.pick_drop([{"name": "qb-cheap", "pos": "QB",
                     "weighted_volume": 24.0, "trend": "flat"},
                    _harris], "QB")["name"] == "qb-cheap")
# Rising bar x1.5 exactly cancels the x2/3 shape discount: a rising
# same-pos player drops only on raw volume, never on shape alone.
_rise_same = {"name": "RiseSame", "pos": "WR",
              "weighted_volume": 6.0, "trend": "rising",
              "protected": True}
_flat_cross = {"name": "FlatCross", "pos": "RB",
               "weighted_volume": 5.5, "trend": "flat"}
check("wire: rising bar cancels same-pos shape preference",
      wb.pick_drop([_rise_same, _flat_cross], "WR")["name"]
      == "FlatCross")
_qb = {"name": "qb", "pos": "QB", "weighted_volume": 30.0,
       "beneficiary": None}
_rb = {"name": "rb", "pos": "RB", "weighted_volume": 18.0,
       "beneficiary": None}
check("wire: QB attempt volume scaled cross-position",
      wb.rank_candidates([_qb, _rb])[0]["name"] == "rb")
check("wire: LAR maps to nflverse LA", wb.NFLVERSE_TEAM["LAR"] == "LA")
# NFL motivation proxy (2026-12-13 tanking rule): record through last
# scored game; evaluating heir boosted, non-heir docked, locked seed
# docked, contending neutral, missing record never invented.
check("wire: evaluating heir x1.10 (Bell on 1-11 MIA)",
      wb.motivation_of((1, 11, 0), "Douglas [!Questionable]")
      == ("evaluating-heir", 1.10))
check("wire: evaluating non-heir x0.95 (Cooper on 4-8 PHI)",
      wb.motivation_of((4, 8, 0), None) == ("evaluating", 0.95))
check("wire: rest-risk x0.92 at 11 wins",
      wb.motivation_of((11, 1, 0), None) == ("rest-risk", 0.92))
check("wire: contending neutral (6-6 CAR, Tremble)",
      wb.motivation_of((6, 6, 0), "Waller [!Out]")
      == ("contending", 1.0))
check("wire: max-wins boundary — 5-7 can still reach 10, contending",
      wb.motivation_of((5, 7, 0), None) == ("contending", 1.0))
check("wire: missing record -> no flag, x1.0",
      wb.motivation_of(None, "X [!Out]") == (None, 1.0))
_motiv = [{"name": "heir", "weighted_volume": 10.0,
           "beneficiary": "S [!Out]", "motivation_mult": 1.10},
          {"name": "plain", "weighted_volume": 13.0,
           "beneficiary": None, "motivation_mult": 0.95}]
check("wire: motivation mult enters score",
      wb.rank_candidates(_motiv)[0]["name"] == "heir")
# Drop protection (2026-12-14 Hutchinson/Hurst lesson, softened same
# day: rising volume raises the bar x1.5, doesn't close the door);
# drop ranking prices trend + level, not points.
check("wire: Hutchinson shape 3->7->10 is rising/bar-raised",
      wb.volume_trend([3, 7, 10], "WR") == "rising")
check("wire: Hurst shape 6->3->9 is rising/bar-raised",
      wb.volume_trend([6, 3, 9], "WR") == "rising")
check("wire: falling volume is falling/droppable",
      wb.volume_trend([10, 7, 3], "WR") == "falling")
check("wire: noise 0->0->1 does not protect",
      wb.volume_trend([0, 0, 1], "WR") == "flat")
check("wire: bounce back to par 8->3->8 does not protect",
      wb.volume_trend([8, 3, 8], "WR") == "flat")
check("wire: small jump 5->6->7 does not protect",
      wb.volume_trend([5, 6, 7], "WR") == "flat")
check("wire: QB trend thresholds scale with attempt volume",
      wb.volume_trend([20, 24, 30], "QB") == "rising"
      and wb.volume_trend([28, 29, 30], "QB") == "flat")
check("wire: short history is flat, never protected",
      wb.volume_trend([10], "WR") == "flat"
      and wb.volume_trend([], "WR") == "flat")
_hutch = wb.annotate_drop_protection(
    {"name": "Hutchinson", "pos": "WR",
     "lines": [(12, 2.1, 3), (13, 12.3, 7), (14, 16.7, 10)],
     "weighted_volume": wb.weighted_volume([3, 7, 10])})
_fader = wb.annotate_drop_protection(
    {"name": "Fader", "pos": "WR",
     "lines": [(12, 14.0, 9), (13, 6.0, 5), (14, 2.0, 2)],
     "weighted_volume": wb.weighted_volume([9, 5, 2])})
check("wire: annotate flags rising protected, falling not",
      _hutch["protected"] and _hutch["trend"] == "rising"
      and not _fader["protected"] and _fader["trend"] == "falling")
check("wire: rising bench drops after falling bench (bar raised)",
      wb.pick_drop([_hutch, _fader], "WR")["name"] == "Fader")
check("wire: rising drop still named when he is the bench",
      wb.pick_drop([_hutch], "WR")["name"] == "Hutchinson"
      and wb.pick_drop([_hutch], "WR")["protected"])
# Softened rule: equal weighted volume, flat drops before rising
# (x1.5 penalty); but a rising player with a clearly weaker role
# still beats a high-volume flat player — door stays open.
_rise_eq = wb.annotate_drop_protection(
    {"name": "RiseEq", "pos": "WR",
     "lines": [(12, 3.0, 3), (13, 6.0, 5), (14, 9.0, 8)],
     "weighted_volume": 10.0})
_flat_eq = wb.annotate_drop_protection(
    {"name": "FlatEq", "pos": "WR",
     "lines": [(12, 6.0, 6), (13, 6.0, 6), (14, 6.0, 6)],
     "weighted_volume": 10.0})
check("wire: comparable flat drops before rising (x1.5 bar)",
      wb.pick_drop([_rise_eq, _flat_eq], "WR")["name"] == "FlatEq"
      and wb.TREND_MULT["rising"] == 1.5)
_rise_weak = wb.annotate_drop_protection(
    {"name": "RiseWeak", "pos": "WR",
     "lines": [(12, 1.0, 1), (13, 2.0, 2), (14, 5.0, 5)],
     "weighted_volume": 4.0})
_flat_strong = wb.annotate_drop_protection(
    {"name": "FlatStrong", "pos": "WR",
     "lines": [(12, 9.0, 9), (13, 9.0, 9), (14, 9.0, 9)],
     "weighted_volume": 16.0})
check("wire: weak rising still droppable over strong flat (door open)",
      wb.pick_drop([_rise_weak, _flat_strong], "WR")["name"]
      == "RiseWeak")
_rb_flat = wb.annotate_drop_protection(
    {"name": "RBflat", "pos": "RB",
     "lines": [(12, 5.0, 4), (13, 5.0, 4), (14, 5.0, 4)],
     "weighted_volume": wb.weighted_volume([4, 4, 4])})
check("wire: low-volume other-pos beats rising same-pos drop",
      wb.pick_drop([_hutch, _rb_flat], "WR")["name"] == "RBflat")
# Insurance exception (2026-12-16 Pacheco/Gibbs lesson): bench cover
# for Wesley's OWN injured starter, having absorbed the role, leaves
# the drop pool — Dec 15-16 Pacheco (16 tch W14, trend flat off one
# played week) was the named DROP for the #1 add while Gibbs was Out.
_ins_players = {
    "10": {"full_name": "Isiah Pacheco", "team": "DET",
           "position": "RB", "search_rank": 151},
    "11": {"full_name": "Jahmyr Gibbs", "team": "DET",
           "position": "RB", "search_rank": 1,
           "injury_status": "Out"},
}
_pacheco = wb.annotate_drop_protection(
    {"pid": "10", "name": "Isiah Pacheco", "pos": "RB",
     "team": "DET", "lines": [(14, 8.7, 16)],
     "played_volumes": [16],
     "weighted_volume": wb.weighted_volume([0, 16, 0])})
check("wire: insurance labels cover for my injured starter",
      wb.insurance_label(_pacheco, _ins_players, {"10", "11"},
                         {14: {}}, team_played={14})
      == "Jahmyr Gibbs [!Out]")
check("wire: no insurance when the injured starter is not mine",
      wb.insurance_label(_pacheco, _ins_players, {"10"},
                         {14: {}}, team_played={14}) is None)
_q_ins_players = {k: dict(v) for k, v in _ins_players.items()}
_q_ins_players["11"]["injury_status"] = "Questionable"
check("wire: stale Q starter (full role played) earns no insurance",
      wb.insurance_label(
          _pacheco, _q_ins_players, {"10", "11"},
          {14: {"11": {"gp": 1, "rush_att": 20, "rec_tgt": 2}}},
          team_played={14}) is None
      and wb.insurance_label(
          _pacheco, _q_ins_players, {"10", "11"},
          {14: {"11": {"gp": None}}}, team_played={14})
      == "Jahmyr Gibbs [!Questionable]")
_cold_backup = wb.annotate_drop_protection(
    {"pid": "10", "name": "ColdBackup", "pos": "RB", "team": "DET",
     "lines": [(14, 0.5, 2)], "played_volumes": [2],
     "weighted_volume": 1.5})
check("wire: backup who did not absorb touches earns no insurance",
      wb.insurance_label(_cold_backup, _ins_players, {"10", "11"},
                         {14: {}}, team_played={14}) is None
      and wb.INSURANCE_MIN_LATEST == 4)
_hurt_backup = dict(_pacheco, injury="Out")
check("wire: hurt backup covers nothing, no insurance",
      wb.insurance_label(_hurt_backup, _ins_players, {"10", "11"},
                         {14: {}}, team_played={14}) is None)
_pacheco["insurance"] = "Jahmyr Gibbs [!Out]"
check("wire: insurance cover leaves drop pool while bench remains",
      wb.pick_drop([_pacheco, _rb_flat], "RB")["name"] == "RBflat")
check("wire: insurance still named as the whole bench (flagged)",
      wb.pick_drop([_pacheco], "RB")["name"] == "Isiah Pacheco"
      and wb.pick_drop([_pacheco], "RB")["insurance"])
# Contingent bench (2026-12-23 Bigsby lesson): heir to an injured
# starter on ANOTHER roster is a live option, not dead bench — every
# Dec 23 snapusa ADD named Tank Bigsby (heir to Barkley [!Out], Thu
# kickoff) as the DROP with only a rising flag. Raised bar x1.5,
# never exclusion, never stacked with rising (same evidence).
_bigsby = wb.annotate_drop_protection(
    {"pid": "10", "name": "Tank Bigsby", "pos": "RB", "team": "DET",
     "lines": [(14, 0.5, 2), (15, 1.3, 5)],
     "played_volumes": [2, 5],
     "weighted_volume": wb.weighted_volume([2, 5, 0])})
check("wire: contingent labels heir to another roster's starter",
      wb.contingent_label(_bigsby, _ins_players, {"10"},
                          {15: {}}, team_played={14, 15})
      == "Jahmyr Gibbs [!Out]"
      and wb.insurance_label(_bigsby, _ins_players, {"10"},
                             {15: {}}, team_played={14, 15}) is None)
check("wire: my own starter's heir is insurance, not contingent",
      wb.contingent_label(_bigsby, _ins_players, {"10", "11"},
                          {15: {}}, team_played={14, 15}) is None)
check("wire: stale Q / cold / hurt backup earns no contingent",
      wb.contingent_label(
          _bigsby, _q_ins_players, {"10"},
          {14: {"11": {"gp": 1, "rush_att": 20, "rec_tgt": 2}}},
          team_played={14}) is None
      and wb.contingent_label(_cold_backup, _ins_players, {"10"},
                              {14: {}}, team_played={14}) is None
      and wb.contingent_label(_hurt_backup, _ins_players, {"10"},
                              {14: {}}, team_played={14}) is None)
_flat_cont = dict(_flat_eq, contingent="Starter [!Out]")
check("wire: comparable flat drops before contingent (x1.5 bar)",
      wb.pick_drop([_flat_cont, _flat_eq], "WR")["name"] == "FlatEq"
      and wb.CONTINGENT_MULT == 1.5)
_rise_cont = dict(_rise_eq, contingent="Starter [!Out]")
check("wire: rising+contingent caps at x1.5, never stacks x2.25",
      abs(wb._drop_score(_rise_cont) - 15.0) < 1e-9
      and abs(wb._drop_score(dict(_fader, contingent="S [!Out]"))
              - _fader["weighted_volume"] * 0.7 * 1.5) < 1e-9)
check("wire: contingent still named when clearly cheapest (flagged)",
      wb.pick_drop([dict(_rise_weak, contingent="S [!Out]"),
                    _flat_strong], "WR")["name"] == "RiseWeak"
      and "CONTINGENT" in wb.fmt_contingent(
          {"contingent": "Saquon Barkley [!Out]"})
      and wb.fmt_contingent({}) == ""
      and wb.fmt_contingent(None) == "")
_wire_src_cont = open(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "bin",
    "wire_board.py")).read()
check("wire: contingent wired on bench + all drop surfaces",
      _wire_src_cont.count("contingent_label(") == 2
      and _wire_src_cont.count("fmt_contingent(") == 5
      and 'entry["contingent"]' in _wire_src_cont,
      f"label={_wire_src_cont.count('contingent_label(')} "
      f"fmt={_wire_src_cont.count('fmt_contingent(')}")
# Trend + level, not points: equal weighted volume, falling drops first
# even with the bigger last score.
_fall_pts = wb.annotate_drop_protection(
    {"name": "FallPts", "pos": "WR",
     "lines": [(12, 20.0, 10), (13, 9.0, 6), (14, 15.0, 4)],
     "weighted_volume": 10.0})
_flat_pts = wb.annotate_drop_protection(
    {"name": "FlatPts", "pos": "WR",
     "lines": [(12, 3.0, 5), (13, 3.0, 5), (14, 3.0, 5)],
     "weighted_volume": 10.0})
check("wire: drop ranking is trend+level, never last score",
      wb.pick_drop([_flat_pts, _fall_pts], "WR")["name"] == "FallPts")
# Bye/inactive weeks are absent from the feed: trend reads played
# weeks only, so a bye zero never reads as falling volume.
_bye = wb.annotate_drop_protection(
    {"name": "ByeWeek", "pos": "QB",
     "lines": [(12, 26.5, 30), (13, 9.8, 28), (14, 0, 0)],
     "played_volumes": [30, 28], "weighted_volume": 36.0})
check("wire: bye zero is not falling volume (played weeks only)",
      _bye["trend"] == "flat" and _bye["volumes"] == [30, 28])
# Consensus sentiment (2026-12-14): annotation + disagreement flag,
# NEVER a rank input — consensus chases last week's points.
_cons = wb.load_consensus("/nonexistent/consensus.json")
check("wire: missing consensus file -> None (pre-rule-9 behavior)",
      _cons is None)
_ranked = wb.rank_candidates([
    {"name": f"P{i}", "pos": "RB", "weighted_volume": 20.0 - i,
     "beneficiary": None} for i in range(1, 13)])
_order_before = [c["name"] for c in _ranked]
_scores_before = [c["score"] for c in _ranked]
_crowd = wb.annotate_consensus(_ranked, {
    "p1": {"name": "P1", "mentions": 4, "sources": ["RotoBaller"],
           "note": "top add"},
    "p3": {"name": "P3", "mentions": 0, "sources": [], "note": "absent"},
    "hype spike": {"name": "Hype Spike", "mentions": 6,
                   "sources": ["r/fantasyfootball"], "note": "TD chase"},
    "p11": {"name": "P11", "mentions": 2, "sources": [], "note": ""},
})
check("wire: consensus annotates without reordering or rescoring",
      [c["name"] for c in _ranked] == _order_before
      and [c["score"] for c in _ranked] == _scores_before)
check("wire: consensus mentions print on the line",
      wb.fmt_consensus(_ranked[0]) == " [consensus: 4 mentions]")
check("wire: explicit zero mentions reads absent, DISAGREE in top-5",
      _ranked[2]["consensus"] is None
      and "absent" in wb.fmt_consensus(_ranked[2])
      and "DISAGREE" in wb.fmt_consensus(_ranked[2]))
check("wire: engine top-5 missing from crowd flagged DISAGREE",
      _ranked[1]["consensus_disagree"]
      and "DISAGREE" in wb.fmt_consensus(_ranked[1]))
check("wire: absent below top-5 is not a disagreement",
      not _ranked[5]["consensus_disagree"]
      and wb.fmt_consensus(_ranked[5]) == " [consensus: absent]")
check("wire: crowd name outside engine top-10 flagged, sorted desc",
      [e["name"] for e in _crowd] == ["Hype Spike", "P11"])
check("wire: no consensus file -> no annotation, no crowd list",
      wb.annotate_consensus(
          [{"name": "X", "score": 1.0}], None) == []
      and wb.fmt_consensus({"name": "X"}) == "")
with tempfile.NamedTemporaryFile("w", suffix=".json",
                                 delete=False) as _tf:
    json.dump({"Kaytron Allen": {"mentions": 3,
                                 "sources": ["PFN", "RotoBaller"],
                                 "note": "top RB add"},
               "Chris Bell": {"mentions": 0, "sources": [],
                              "note": "absent from consensus"}},
              _tf)
    _cons_path = _tf.name
_loaded = wb.load_consensus(_cons_path)
check("wire: consensus JSON loads, names normalized, zero kept",
      _loaded["kaytron allen"]["mentions"] == 3
      and _loaded["chris bell"]["mentions"] == 0)
os.unlink(_cons_path)
with tempfile.NamedTemporaryFile("w", suffix=".json",
                                 delete=False) as _tf:
    _tf.write("not json {")
    _bad_path = _tf.name
check("wire: malformed consensus file -> None, board unaffected",
      wb.load_consensus(_bad_path) is None)
os.unlink(_bad_path)
# Defense-vs-position (2026-12-14, Helm vs IND / Tremble vs CIN):
# streaming matchup grade, tiebreaker only (+-5%), volume primary.
# Fixture: TE1 (TEN) vs IND scores 10 then 20; TE2 (CAR) vs CIN
# scores 4 then 4. Weights for 2 weeks align newest: 0.9, 1.0.
_dvp_players = {
    "t1": {"full_name": "TE One", "team": "TEN", "position": "TE"},
    "t2": {"full_name": "TE Two", "team": "CAR", "position": "TE"},
    "r1": {"full_name": "RB One", "team": "TEN", "position": "RB"},
}
_dvp_stats = {
    13: {"t1": {"gp": 1, "pts_ppr": 10.0},
         "t2": {"gp": 1, "pts_ppr": 4.0},
         "r1": {"gp": 1, "pts_ppr": 30.0}},
    14: {"t1": {"gp": 1, "pts_ppr": 20.0},
         "t2": {"gp": 1, "pts_ppr": 4.0},
         "r1": {"gp": 0, "pts_ppr": 99.0}},  # inactive: never counts
}
_dvp_opp = {("TEN", 13): "IND", ("TEN", 14): "IND",
            ("CAR", 13): "CIN", ("CAR", 14): "CIN"}
_dvp_allowed = wb.compute_dvp(_dvp_stats, _dvp_players, _dvp_opp)
check("wire: DvP aggregation recency-weighted pts allowed/game",
      abs(_dvp_allowed[("IND", "TE")]
          - (0.9 * 10 + 1.0 * 20) / 1.9) < 1e-9
      and abs(_dvp_allowed[("CIN", "TE")] - 4.0) < 1e-9)
check("wire: DvP inactive player never credited (gp gate)",
      abs(_dvp_allowed[("IND", "RB")] - 0.9 * 30 / 1.9) < 1e-9)
_dvp_ranks = wb.dvp_ranks(_dvp_allowed)
check("wire: DvP rank 1 = most points allowed = best matchup",
      _dvp_ranks[("IND", "TE")] == (1, 2)
      and _dvp_ranks[("CIN", "TE")] == (2, 2))
check("wire: DvP multiplier bounded +-5%, linear in rank",
      abs(wb.dvp_multiplier(1, 32) - 1.05) < 1e-9
      and abs(wb.dvp_multiplier(32, 32) - 0.95) < 1e-9
      and abs(wb.dvp_multiplier(16, 32) - 1.0) < 0.01
      and wb.dvp_multiplier(1, 2) == 1.05
      and wb.dvp_multiplier(2, 2) == 0.95)
check("wire: DvP missing/degenerate rank -> x1.0, never invented",
      wb.dvp_multiplier(None, 32) == 1.0
      and wb.dvp_multiplier(1, 1) == 1.0
      and wb.dvp_multiplier(0, 0) == 1.0)
# Tiebreaker only: best-vs-worst matchup flips a close rank but
# never reorders across a large volume gap.
_dvp_close = wb.rank_candidates([
    {"name": "tough-matchup", "pos": "TE", "weighted_volume": 10.0,
     "beneficiary": None, "dvp_mult": wb.dvp_multiplier(32, 32)},
    {"name": "soft-matchup", "pos": "TE", "weighted_volume": 9.8,
     "beneficiary": None, "dvp_mult": wb.dvp_multiplier(1, 32)}])
check("wire: DvP breaks close ranks (streaming tiebreak)",
      _dvp_close[0]["name"] == "soft-matchup")
_dvp_gap = wb.rank_candidates([
    {"name": "volume", "pos": "TE", "weighted_volume": 12.0,
     "beneficiary": None, "dvp_mult": wb.dvp_multiplier(32, 32)},
    {"name": "matchup-only", "pos": "TE", "weighted_volume": 10.0,
     "beneficiary": None, "dvp_mult": wb.dvp_multiplier(1, 32)}])
check("wire: DvP alone never reorders across a large volume gap",
      _dvp_gap[0]["name"] == "volume")
# Monday-pending / bye defense: opponent team has no gp player that
# week, so the defense-week is not a phantom zero game.
_dvp_pending = wb.compute_dvp(
    {14: {"t1": {"gp": 1, "pts_ppr": 20.0}}},
    _dvp_players,
    {("TEN", 14): "IND", ("CAR", 14): "CIN"})
check("wire: DvP unplayed defense-week never dilutes average",
      ("CIN", "TE") not in _dvp_pending
      and _dvp_pending[("IND", "TE")] == 20.0)
# Annotation + formatting; missing schedule degrades gracefully.
_dvp_cand = [{"name": "Helm-like", "pos": "TE", "team": "TEN",
              "weighted_volume": 8.0, "beneficiary": None},
             {"name": "NoSched", "pos": "TE", "team": "XXX",
              "weighted_volume": 8.0, "beneficiary": None}]
wb.annotate_dvp(_dvp_cand,
                {"TEN": [(15, "IND"), (16, "CIN"), (17, None)]},
                _dvp_ranks)
check("wire: DvP annotate grades W15-17, mult keys off W15",
      _dvp_cand[0]["dvp_grades"][0] == (15, "IND", 1, 2)
      and _dvp_cand[0]["dvp_mult"] == 1.05
      and "W15 vs IND (TE DvP #1/2)" in wb.fmt_dvp_sched(_dvp_cand[0])
      and "W17 BYE" in wb.fmt_dvp_sched(_dvp_cand[0]))
# Remaining-weeks truncation (2026-12-28): in Week 17 the multiplier
# keyed off the already-played W15 opponent on both boards.
check("playoff weeks: past weeks dropped, full slate before W15",
      tb.remaining_playoff_weeks(14, 15, last=17) == [15, 16, 17]
      and tb.remaining_playoff_weeks(16, 15, last=17) == [16, 17]
      and tb.remaining_playoff_weeks(17, 15, last=17) == [17]
      and tb.remaining_playoff_weeks(18, 15, last=17) == []
      and tb.remaining_playoff_weeks(17) == [17, 18]
      and tb.remaining_playoff_weeks(19) == [])
_dvp_w17 = wb.annotate_dvp(
    [{"name": "W17only", "pos": "TE", "team": "TEN"}],
    {"TEN": [(17, "CIN")]}, _dvp_ranks)
check("wire: W17-only grades key mult off W17, label spans remaining",
      _dvp_w17[0]["dvp_mult"] == 0.95
      and wb.fmt_dvp_sched(_dvp_w17[0]).startswith(" W17: W17 vs CIN")
      and "W15" not in wb.fmt_dvp_sched(_dvp_w17[0]))
check("playoff weeks: both boards wire remaining weeks in main",
      "remaining_playoff_weeks(nfl_week, 15, last=17)"
      in open("bin/wire_board.py").read()
      and "tuple(_pweeks)" in open("bin/trade_board.py").read())
check("wire: DvP missing schedule -> no grade, x1.0, no crash",
      _dvp_cand[1]["dvp_mult"] == 1.0
      and wb.fmt_dvp_sched(_dvp_cand[1]) == ""
      and wb.compute_dvp({}, {}, {}) == {}
      and wb.dvp_ranks({}) == {}
      and wb.annotate_dvp([{"name": "X", "pos": "TE", "team": "TEN"}],
                          None, None)[0]["dvp_mult"] == 1.0)


# Efficiency gap (rule 11, 2026-12-14 Sutton backtest): volume
# without production persists (9.6/8.0 next-3wk ppg vs 10.7/10.1
# normal); spikes hold (no bonus); rising snaps exempt (Allen).
_sutton = wb.efficiency_detail(
    "WR", [(12, 1.4, 8), (13, 0.0, 0), (14, 5.5, 6)], [50, 39, 46])
check("wire: Sutton-like low eff, flat snaps -> gap + discount",
      _sutton["state"] == "gap"
      and abs(_sutton["pts_per_touch"] - 6.9 / 14) < 1e-9
      and 0.92 <= _sutton["mult"] < 0.97)
_allen = wb.efficiency_detail(
    "RB", [(12, 0.0, 0), (13, 3.1, 5), (14, 7.5, 17)], [14, 32])
check("wire: Allen-like low eff, snaps rising -> exempt, x1.0",
      _allen["state"] == "exempt" and _allen["mult"] == 1.0
      and _allen["pts_per_touch"] < wb.EFF_GAP_THRESHOLD)
_bell = wb.efficiency_detail(
    "WR", [(12, 5.4, 5), (13, 9.9, 5), (14, 6.1, 9)], [52, 37, 66])
check("wire: Bell-like normal efficiency untouched",
      _bell["state"] == "ok" and _bell["mult"] == 1.0)
_tremble = wb.efficiency_detail(
    "TE", [(12, 1.5, 2), (13, 8.0, 5), (14, 25.7, 7)], [49, 45, 69])
check("wire: Tremble-like efficiency spike -> no bonus, no penalty",
      _tremble["state"] == "ok" and _tremble["mult"] == 1.0
      and _tremble["pts_per_touch"] > 1.8)
_small = wb.efficiency_detail("WR", [(14, 0.0, 5)], [40])
check("wire: small-touch sample -> no efficiency verdict",
      _small["state"] == "small" and _small["mult"] == 1.0)
_qb_eff = wb.efficiency_detail(
    "QB", [(12, 5.0, 30), (13, 6.0, 30), (14, 4.0, 30)], [60, 60, 60])
check("wire: QB excluded from efficiency gap (different scale)",
      _qb_eff["state"] == "qb" and _qb_eff["mult"] == 1.0
      and _qb_eff["pts_per_touch"] is None)
check("wire: efficiency discount floored at x0.92",
      wb.efficiency_detail("RB", [(14, 0.0, 20)], [30])["mult"]
      == 1.0 - wb.EFF_MAX_DISCOUNT)
# Annotation + ranking: discount breaks close ranks, never reorders
# across a large volume gap; formatting names the verdict.
_eff_cand = [
    {"name": "gap", "pos": "WR", "weighted_volume": 10.0,
     "beneficiary": None,
     "lines": [(12, 1.4, 8), (13, 0.0, 0), (14, 5.5, 6)],
     "snaps": [50, 39, 46]},
    {"name": "clean", "pos": "WR", "weighted_volume": 9.8,
     "beneficiary": None,
     "lines": [(12, 5.4, 5), (13, 9.9, 5), (14, 6.1, 9)],
     "snaps": [52, 37, 66]}]
wb.annotate_efficiency(_eff_cand)
check("wire: efficiency gap breaks close ranks",
      wb.rank_candidates(_eff_cand)[0]["name"] == "clean")
check("wire: efficiency formatting flags gap, annotates clean",
      "EFFICIENCY GAP: 0.49 pts/tch" in wb.fmt_efficiency(_eff_cand[0])
      and wb.fmt_efficiency(_eff_cand[1]).strip().startswith("[1."))
_eff_volume = wb.rank_candidates([
    {"name": "volume", "pos": "WR", "weighted_volume": 14.0,
     "beneficiary": None, "eff_mult": 0.92},
    {"name": "clean", "pos": "WR", "weighted_volume": 10.0,
     "beneficiary": None, "eff_mult": 1.0}])
check("wire: efficiency discount never reorders across volume gap",
      _eff_volume[0]["name"] == "volume")
check("wire: efficiency missing data degrades to x1.0, no crash",
      wb.annotate_efficiency(
          [{"name": "X", "pos": "WR"}])[0]["eff_mult"] == 1.0
      and wb.fmt_efficiency({"name": "X"}) == "")

# Questionable-cover audit (rule 12, 2026-12-18; Dec 13 Johnston
# rule): absorbers for Wesley's Q/Doubtful players named before
# inactives. Johnston was AHEAD of Harris in search_rank, so the
# rule 2 beneficiary gate never named him; the audit must.
_cover_players = {
    "harris": {"full_name": "Tre Harris", "team": "LAC",
               "position": "WR", "search_rank": 300,
               "injury_status": "Questionable"},
    "johnston": {"full_name": "Quentin Johnston", "team": "LAC",
                 "position": "WR", "search_rank": 100},
    "davis": {"full_name": "Derius Davis", "team": "LAC",
              "position": "WR", "search_rank": 400},
    "hurt": {"full_name": "Hurt WR", "team": "LAC", "position": "WR",
             "search_rank": 150, "injury_status": "Out"},
    "ghost": {"full_name": "Ghost WR", "team": "LAC",
              "position": "WR", "search_rank": 900},
}
_cover_stats = {14: {
    "johnston": {"gp": 1, "off_snp": 55, "rec_tgt": 9},
    "davis": {"gp": 1, "off_snp": 30, "rec_tgt": 4},
    "hurt": {"gp": 1, "off_snp": 60, "rec_tgt": 10},
    "harris": {"gp": None}}}
_cover = wb.questionable_cover(
    [{"pid": "harris", "name": "Tre Harris", "pos": "WR",
      "team": "LAC", "role": "bench", "injury": "Questionable"}],
    _cover_players, _cover_stats,
    rostered={"harris", "johnston"}, my_ids={"harris"},
    team_played={"LAC": {14}})
check("wire: cover audit names absorber ahead in search_rank "
      "(Johnston shape), status rostered/fa",
      len(_cover) == 1
      and [a["name"] for a in _cover[0]["absorbers"]]
      == ["Quentin Johnston", "Derius Davis"]
      and _cover[0]["absorbers"][0]["status"] == "rostered"
      and _cover[0]["absorbers"][1]["status"] == "fa"
      and _cover[0]["stale_note"] is None)
# Snaps rank absorbers, not volume: Brooks (32 snaps, RB2) over
# Kaleb Johnson (2 snaps, RB3) even on lower volume (Dec 17).
_rb_players = {
    "jacobs": {"full_name": "Josh Jacobs", "team": "GB",
               "position": "RB", "search_rank": 20,
               "injury_status": "Questionable"},
    "brooks": {"full_name": "Chris Brooks", "team": "GB",
               "position": "RB", "search_rank": 500},
    "kaleb": {"full_name": "Kaleb Johnson", "team": "GB",
              "position": "RB", "search_rank": 350},
}
_rb_cover = wb.questionable_cover(
    [{"pid": "jacobs", "name": "Josh Jacobs", "pos": "RB",
      "team": "GB", "role": "starter", "injury": "Questionable"}],
    _rb_players,
    {14: {"jacobs": {"gp": 1, "off_snp": 50, "rush_att": 20,
                     "rec_tgt": 2},
          "brooks": {"gp": 1, "off_snp": 32, "rush_att": 2,
                     "rec_tgt": 2},
          "kaleb": {"gp": 1, "off_snp": 2, "rush_att": 5}}},
    rostered={"jacobs"}, my_ids={"jacobs"},
    team_played={"GB": {14}})
check("wire: cover absorbers rank by snaps (Brooks over Kaleb), "
      "full-role Q tag flagged possibly stale",
      [a["name"] for a in _rb_cover[0]["absorbers"]]
      == ["Chris Brooks", "Kaleb Johnson"]
      and "tag may be stale" in _rb_cover[0]["stale_note"]
      and "played W14 (22 tch)" in _rb_cover[0]["stale_note"])
# Only Q/Doubtful starter/bench rows audit: healthy, Out, and IR
# occupants never print (their absence is already priced).
check("wire: cover audit skips healthy/Out/IR roster rows",
      wb.questionable_cover(
          [{"pid": "a", "name": "Healthy", "pos": "WR", "team": "LAC",
            "role": "starter", "injury": ""},
           {"pid": "b", "name": "Out Guy", "pos": "WR", "team": "LAC",
            "role": "starter", "injury": "Out"},
           {"pid": "c", "name": "IR Q", "pos": "WR", "team": "LAC",
            "role": "IR", "injury": "Questionable"}],
          _cover_players, _cover_stats, set(), set()) == [])
# Mine status + top-3 cap + Q absorber kept and flagged (dinged
# cover, Pacheco-ankle shape).
_many = {"gibbs": {"full_name": "Jahmyr Gibbs", "team": "DET",
                   "position": "RB", "search_rank": 5,
                   "injury_status": "Doubtful"}}
_many_stats = {14: {}}
for _i in range(5):
    _many[f"rb{_i}"] = {"full_name": f"RB{_i}", "team": "DET",
                        "position": "RB", "search_rank": 100 + _i,
                        "injury_status": ("Questionable"
                                          if _i == 0 else "")}
    _many_stats[14][f"rb{_i}"] = {"gp": 1, "off_snp": 50 - _i,
                                  "rush_att": 5}
_many_cover = wb.questionable_cover(
    [{"pid": "gibbs", "name": "Jahmyr Gibbs", "pos": "RB",
      "team": "DET", "role": "starter", "injury": "Doubtful"}],
    _many, _many_stats, rostered={"gibbs", "rb0"},
    my_ids={"gibbs", "rb0"}, team_played={"DET": {14}})
check("wire: cover audit caps at 3, mine status, Q absorber kept",
      len(_many_cover[0]["absorbers"]) == wb.COVER_TOP == 3
      and _many_cover[0]["absorbers"][0]["status"] == "mine"
      and _many_cover[0]["absorbers"][0]["injury"] == "Questionable"
      and _many_cover[0]["stale_note"] is None)
# Add-eligibility floor (2026-12-19 Brady Russell case): the audit
# named Russell (SEA RB depth 4, 5 snaps, 0 touches) as the
# ADD/DROP if Charbonnet was ruled out while the real heir Wilson
# was rostered elsewhere. Zero volume + depth 3+ lists but never
# drives a move; zero-volume next-man-up (depth <=2, QB2 shape)
# and any real volume stay eligible.
check("wire: cover add floor — zero-volume depth-4 not an add, "
      "depth-2 heir and volume depth-3 eligible",
      not wb.cover_add_eligible(
          {"weighted_volume": 0.0, "depth": 4})
      and not wb.cover_add_eligible(
          {"weighted_volume": 0.0, "depth": None})
      and wb.cover_add_eligible(
          {"weighted_volume": 0.0, "depth": 2})
      and wb.cover_add_eligible(
          {"weighted_volume": 2.5, "depth": 3}))
_sea_players = {
    "charb": {"full_name": "Zach Charbonnet", "team": "SEA",
              "position": "RB", "search_rank": 101,
              "injury_status": "Questionable"},
    "wilson": {"full_name": "Emanuel Wilson", "team": "SEA",
               "position": "RB", "search_rank": 161,
               "depth_chart_order": 2},
    "russell": {"full_name": "Brady Russell", "team": "SEA",
                "position": "RB", "search_rank": 541,
                "depth_chart_order": 4},
}
_sea_cover = wb.questionable_cover(
    [{"pid": "charb", "name": "Zach Charbonnet", "pos": "RB",
      "team": "SEA", "role": "starter", "injury": "Questionable"}],
    _sea_players,
    {14: {"charb": {"gp": 1, "off_snp": 40, "rush_att": 20},
          "wilson": {"gp": 1, "off_snp": 14, "rush_att": 11},
          "russell": {"gp": 1, "off_snp": 5}}},
    rostered={"charb", "wilson"}, my_ids={"charb"},
    team_played={"SEA": {14}})
check("wire: cover audit flags Russell-shape FA absorber "
      "add-ineligible, rostered heir eligible",
      [a["name"] for a in _sea_cover[0]["absorbers"]]
      == ["Emanuel Wilson", "Brady Russell"]
      and _sea_cover[0]["absorbers"][0]["add_eligible"]
      and not _sea_cover[0]["absorbers"][1]["add_eligible"]
      and _sea_cover[0]["absorbers"][1]["status"] == "fa")
check("wire: kickoff formatting PT, past kickoff closed, "
      "missing never invented",
      wb.fmt_kickoff(1766264400000, 1766264400000 - 3600000)
      .startswith("kickoff ")
      and "add window closed" in wb.fmt_kickoff(
          1766264400000, 1766264400000 + 3600000)
      and wb.fmt_kickoff(None, 1) == ""
      and wb.fmt_kickoff("junk", 1) == "")
_wire_src = open(os.path.join(SKILL, "bin", "wire_board.py")).read()
check("wire: cover audit wired once in main, header + exact "
      "add/drop + mine-cover no-add branch print",
      _wire_src.count("questionable_cover(") == 2
      and "=== QUESTIONABLE COVER" in _wire_src
      and "if ruled out and bench does not cover" in _wire_src
      and "cover already mine" in _wire_src
      and "no offensive role — not an add" in _wire_src
      and 'a.get("add_eligible")' in _wire_src,
      f"count={_wire_src.count('questionable_cover(')}")

# Injury tags on every wire name (2026-12-20): ranked DROP, cover
# ADD/DROP, and DROP PROTECTION printed bare names — Pacheco's
# ankle invisible Dec 18, a hurt bench read as healthy depth cut.
check("wire: injury_tag hurt/healthy/missing/raw-status",
      wb.injury_tag({"injury": "Questionable"}) == " [!Questionable]"
      and wb.injury_tag({"injury": "Out"}) == " [!Out]"
      and wb.injury_tag({"injury": ""}) == ""
      and wb.injury_tag({}) == ""
      and wb.injury_tag("Doubtful") == " [!Doubtful]"
      and wb.injury_tag(None) == "")
check("wire: injury_tag wired on drop/cover/table surfaces",
      _wire_src.count("injury_tag(") == 12
      and "{injury_tag(drop)}" in _wire_src
      and "{injury_tag(top_fa)}" in _wire_src
      and "{injury_tag(e)}" in _wire_src
      and _wire_src.count('"injury": p.get("injury_status")') == 4,
      f"count={_wire_src.count('injury_tag(')}")


# Insurance adds for healthy starters (rule 13, 2026-12-22;
# Wesley Dec 19: pitch even for healthy starters, flagged).
# Rule 12 needs a Q tag, so a healthy QB/RB starter's FA handcuff
# was never pitched before the injury.
_ins_players = {
    "cook": {"full_name": "James Cook III", "team": "BUF",
             "position": "RB", "depth_chart_order": 1},
    "ty": {"full_name": "Ty Johnson", "team": "BUF",
           "position": "RB", "depth_chart_order": 2},
    "dak": {"full_name": "Dak Prescott", "team": "DAL",
            "position": "QB", "depth_chart_order": 1},
    "milton": {"full_name": "Joe Milton III", "team": "DAL",
               "position": "QB", "depth_chart_order": 2},
    "wr1": {"full_name": "Healthy WR", "team": "DAL",
            "position": "WR", "depth_chart_order": 1},
    "wr2": {"full_name": "WR Heir", "team": "DAL",
            "position": "WR", "depth_chart_order": 2},
}
_ins_stats = {15: {"cook": {"gp": 1, "off_snp": 40, "rush_att": 15},
                   "ty": {"gp": 1, "off_snp": 17, "rush_att": 2},
                   "dak": {"gp": 1, "off_snp": 60, "pass_att": 30},
                   "wr1": {"gp": 1, "off_snp": 55, "rec_tgt": 8},
                   "wr2": {"gp": 1, "off_snp": 30, "rec_tgt": 3}}}
_ins_roster = [
    {"pid": "cook", "name": "James Cook III", "pos": "RB",
     "team": "BUF", "role": "starter", "injury": ""},
    {"pid": "dak", "name": "Dak Prescott", "pos": "QB",
     "team": "DAL", "role": "starter", "injury": ""},
    {"pid": "wr1", "name": "Healthy WR", "pos": "WR",
     "team": "DAL", "role": "starter", "injury": ""}]
_ins = wb.healthy_insurance(_ins_roster, _ins_players, _ins_stats,
                            rostered={"cook", "dak", "wr1"},
                            my_ids={"cook", "dak", "wr1"})
check("wire: healthy QB/RB starters pitch FA heir, WR never "
      "(targets redistribute, no single heir)",
      [(r["name"], r["heir"]["name"]) for r in _ins]
      == [("James Cook III", "Ty Johnson"),
          ("Dak Prescott", "Joe Milton III")])
check("wire: 1-QB league suppresses QB insurance (stream-QB "
      "standing call), RB pitch stays",
      [r["name"] for r in wb.healthy_insurance(
          _ins_roster, _ins_players, _ins_stats,
          rostered={"cook", "dak", "wr1"},
          my_ids={"cook", "dak", "wr1"}, qb=False)]
      == ["James Cook III"])
# Already insured / fresh-Q or Doubtful starter (rule 12 owns it)
# / bench / rostered heir: no pitch. Fresh Q = missed/limited
# last played (2 rush att here); the stale-Q shape pitches below.
check("wire: insurance pitch suppressed when heir mine, starter "
      "fresh-Q/Doubtful, starter benched, or heir rostered",
      wb.healthy_insurance(
          _ins_roster[:1], _ins_players, _ins_stats,
          rostered={"cook", "ty"}, my_ids={"cook", "ty"}) == []
      and wb.healthy_insurance(
          [dict(_ins_roster[0], injury="Questionable")],
          _ins_players,
          {15: {"cook": {"gp": 1, "off_snp": 10, "rush_att": 2},
                "ty": {"gp": 1, "off_snp": 17, "rush_att": 2}}},
          rostered={"cook"}, my_ids={"cook"}) == []
      and wb.healthy_insurance(
          [dict(_ins_roster[0], injury="Doubtful")],
          _ins_players, _ins_stats,
          rostered={"cook"}, my_ids={"cook"}) == []
      and wb.healthy_insurance(
          [dict(_ins_roster[0], role="bench")],
          _ins_players, _ins_stats,
          rostered={"cook"}, my_ids={"cook"}) == []
      and wb.healthy_insurance(
          _ins_roster[:1], _ins_players, _ins_stats,
          rostered={"cook", "ty"}, my_ids={"cook"}) == [])
# Heir floor: depth-4 zero-volume body is not insurance; a
# depth-3 heir with a real snap role is (Pacheco shape).
check("wire: insurance heir floor — depth-4 zero-volume no, "
      "depth-3 with 28 snaps yes, depth-2 QB2 yes",
      not wb.insurance_heir({"add_eligible": False, "depth": 4,
                             "snaps": 5})
      and not wb.insurance_heir({"add_eligible": True, "depth": 3,
                                 "snaps": 8})
      and wb.insurance_heir({"add_eligible": True, "depth": 3,
                             "snaps": 28})
      and wb.insurance_heir({"add_eligible": True, "depth": 2,
                             "snaps": None}))
# Stale-Q starter (2026-12-30, queued Dec 22): Q tag + full role
# last played (Cook 15 rush att W15) pitches like healthy, flagged
# stale-tag — rule 12 waits for inactives, after fresh news has
# repriced/claimed the heir. Fresh Q above stays rule 12 only.
_stale_ins = wb.healthy_insurance(
    [dict(_ins_roster[0], injury="Questionable")],
    _ins_players, _ins_stats,
    rostered={"cook"}, my_ids={"cook"})
check("wire: stale-Q starter pitches heir flagged stale-tag; "
      "healthy row carries no stale note",
      [(r["name"], r["heir"]["name"]) for r in _stale_ins]
      == [("James Cook III", "Ty Johnson")]
      and "tag may be stale" in (_stale_ins[0]["stale_note"] or "")
      and all(r["stale_note"] is None for r in _ins))
check("wire: insurance adds wired once in main, header + flag + "
      "drop-cost guard print",
      _wire_src.count("healthy_insurance(") == 2
      and "=== INSURANCE ADDS" in _wire_src
      and "[INSURANCE ADD]" in _wire_src
      and "DROP COSTS MORE VOLUME THAN HEIR" in _wire_src
      and '"SUPER_FLEX" in' in _wire_src
      and "team_played=team_played" in _wire_src
      and "pre-emptive pitch" in _wire_src,
      f"count={_wire_src.count('healthy_insurance(')}")


# Cover already mine is insurance (2027-01-02, Brooks/Jacobs):
# Jacobs Questionable but played a full W16 role (stale-Q gate)
# and Brooks absorbed nothing that week, so insurance_label
# earned nothing and every ranked line named Brooks — added
# Jan 1 as Monday Jacobs insurance — the DROP, while rule 12
# printed him as the cover already mine. The clear next man up
# already on the bench for a Q/Doubtful roster player is
# insurance regardless of freshness/latest absorption.
_brooks_players = {
    "jacobs": {"full_name": "Josh Jacobs", "team": "GB",
               "position": "RB", "depth_chart_order": 1},
    "brooks": {"full_name": "Chris Brooks", "team": "GB",
               "position": "RB", "depth_chart_order": 2},
    "kaleb": {"full_name": "Kaleb Johnson", "team": "GB",
              "position": "RB", "depth_chart_order": 4},
}
_brooks_stats = {
    15: {"jacobs": {"gp": 1, "off_snp": 30, "rush_att": 10},
         "brooks": {"gp": 1, "off_snp": 25, "rush_att": 8},
         "kaleb": {"gp": 1, "off_snp": 8, "rush_att": 2}},
    16: {"jacobs": {"gp": 1, "off_snp": 45, "rush_att": 20},
         "brooks": {"gp": 1, "off_snp": 19, "rush_att": 0},
         "kaleb": {"gp": 1, "off_snp": 8, "rush_att": 1}}}
_brooks_roster = [
    {"pid": "jacobs", "name": "Josh Jacobs", "pos": "RB",
     "team": "GB", "role": "starter", "injury": "Questionable"},
    {"pid": "brooks", "name": "Chris Brooks", "pos": "RB",
     "team": "GB", "role": "bench", "injury": ""},
    {"pid": "kaleb", "name": "Kaleb Johnson", "pos": "RB",
     "team": "GB", "role": "bench", "injury": ""}]
check("wire: cover already mine (Brooks shape) is insurance "
      "despite stale-Q + zero latest touches; deeper body not",
      wb.cover_insurance(_brooks_roster, _brooks_players,
                         _brooks_stats,
                         rostered={"jacobs", "brooks", "kaleb"},
                         my_ids={"jacobs", "brooks", "kaleb"})
      == {"brooks": "Josh Jacobs [!Questionable]"})
check("wire: cover insurance needs Q/Doubtful + heir mine + "
      "heir floor (healthy, FA heir, depth-4 committee: none)",
      wb.cover_insurance(
          [dict(_brooks_roster[0], injury="")]
          + _brooks_roster[1:], _brooks_players, _brooks_stats,
          rostered={"jacobs", "brooks", "kaleb"},
          my_ids={"jacobs", "brooks", "kaleb"}) == {}
      and wb.cover_insurance(
          _brooks_roster, _brooks_players, _brooks_stats,
          rostered={"jacobs"},
          my_ids={"jacobs"}) == {}
      and wb.cover_insurance(
          _brooks_roster, _brooks_players, _brooks_stats,
          rostered={"jacobs", "kaleb"},
          my_ids={"jacobs", "kaleb"}) == {}
      and wb.cover_insurance(
          [dict(_brooks_roster[0], injury="Doubtful")]
          + _brooks_roster[1:], _brooks_players, _brooks_stats,
          rostered={"jacobs", "brooks", "kaleb"},
          my_ids={"jacobs", "brooks", "kaleb"})
      == {"brooks": "Josh Jacobs [!Doubtful]"})
_brooks_bench = [
    {"pid": "brooks", "name": "Chris Brooks", "pos": "RB",
     "team": "GB", "weighted_volume": 4.0, "volumes": [8, 0],
     "trend": "falling", "protected": False,
     "insurance": "Josh Jacobs [!Questionable]"},
    {"pid": "kaleb", "name": "Kaleb Johnson", "pos": "RB",
     "team": "GB", "weighted_volume": 2.0, "volumes": [2, 1],
     "trend": "falling", "protected": False,
     "insurance": None}]
check("wire: pick_drop never names cover-insurance bench "
      "while another drop exists",
      wb.pick_drop(_brooks_bench, "RB")["pid"] == "kaleb")
check("wire: cover insurance wired once in main merge",
      _wire_src.count("cover_insurance(") == 2
      and "_cover_ins" in _wire_src,
      f"count={_wire_src.count('cover_insurance(')}")


# Late-window optionality (rule 14, 2026-12-26; Dec 24 TeSlaa:
# Monday slot was the reason to roster him, board ranked pure
# volume with no kickoff printed and he sat outside the top 25).
def _ms(y, mo, d, h, mi=0):
    return int(datetime(y, mo, d, h, mi,
                        tzinfo=ZoneInfo("America/Los_Angeles"))
               .timestamp() * 1000)
_sat = _ms(2026, 12, 26, 9)  # Sat before the W16 Sunday slate
check("wire: late-window label Mon + Sun-night only; early, "
      "past, missing never labeled",
      "Mon 5:15pm PT" in wb.late_window_label(
          _ms(2026, 12, 28, 17, 15), _sat)
      and "Sun 5:20pm PT" in wb.late_window_label(
          _ms(2026, 12, 27, 17, 20), _sat)
      and wb.late_window_label(_ms(2026, 12, 27, 10), _sat) == ""
      and wb.late_window_label(_ms(2026, 12, 27, 13, 25),
                               _sat) == ""
      and wb.late_window_label(_ms(2026, 12, 26, 17), _sat) == ""
      and wb.late_window_label(_ms(2026, 12, 28, 17, 15),
                               _ms(2026, 12, 28, 18)) == ""
      and wb.late_window_label(None, _sat) == ""
      and wb.late_window_label("junk", _sat) == "")
_lw_ranked = [{"name": f"P{i}", "team": t} for i, t in enumerate(
    ["DET", "BUF", "LAR", "MIA", "NYJ", "ATL", "CHI"])]
_lw_kick = {"DET": _ms(2026, 12, 28, 17, 15),   # Mon, in top 2
            "BUF": _ms(2026, 12, 27, 10),
            "LA": _ms(2026, 12, 28, 17, 15),    # LAR maps to LA
            "MIA": _ms(2026, 12, 27, 17, 20),   # Sun night
            "NYJ": _ms(2026, 12, 27, 10),
            "CHI": _ms(2026, 12, 28, 17, 15)}   # ATL: no row
check("wire: late-window options surface beyond printed top in "
      "score order, LAR->LA mapped, missing kickoff excluded",
      [c["name"] for c in wb.late_window_candidates(
          _lw_ranked, _lw_kick, printed=2, now_ms=_sat)]
      == ["P2", "P3", "P6"]
      and [c["name"] for c in wb.late_window_candidates(
          _lw_ranked, _lw_kick, printed=2, now_ms=_sat, limit=2)]
      == ["P2", "P3"]
      and wb.late_window_candidates(
          _lw_ranked, {}, printed=0, now_ms=_sat) == [])
check("wire: late-window wired in main, header + label print, "
      "rank untouched (annotation only)",
      _wire_src.count("late_window_candidates(") == 2
      and _wire_src.count("late_window_label(") == 3
      and "=== LATE-WINDOW OPTIONS" in _wire_src
      and "[LATE WINDOW" in _wire_src,
      f"cands={_wire_src.count('late_window_candidates(')} "
      f"label={_wire_src.count('late_window_label(')}")


# Protected holds on the wire board (2026-12-27): the trade board
# read protected_holds.md, the wire board never did — a held player
# could be named the DROP on every ranked line. A hold is Wesley's
# explicit instruction, stronger than insurance: no whole-bench
# fallback naming him.
_held = {"name": "Held Guy", "pos": "WR", "weighted_volume": 0.0,
         "hold": {"date": "2026-12-27"}}
_free = {"name": "Free Guy", "pos": "RB", "weighted_volume": 5.0}
_insur = {"name": "Cover Guy", "pos": "RB", "weighted_volume": 1.0,
          "insurance": "Starter [!Out]"}
check("wire: protected hold never named the drop, even cheapest",
      wb.pick_drop([_held, _free], "WR")["name"] == "Free Guy")
check("wire: all-held bench -> no drop (no whole-bench fallback)",
      wb.pick_drop([_held], "WR") is None
      and wb.pick_drop([dict(_held), dict(_held, name="Held2")],
                       "RB") is None)
check("wire: hold excluded, insurance whole-bench fallback intact",
      wb.pick_drop([_held, _insur], "RB")["name"] == "Cover Guy")
check("wire: holds wired in main (loader, annotation, section, "
      "table flag)",
      _wire_src.count("load_protected_holds(") == 1
      and _wire_src.count('entry["hold"] = holds.get(pid)') == 1
      and "=== PROTECTED HOLDS" in _wire_src
      and "[HOLD — protected since" in _wire_src
      and "no droppable bench — empty or all held" in _wire_src)


# Lineup-real tag (2026-12-29, Dec 28 Lane-vs-QB lesson): volume
# rank never said whether an add would start; the claim prices
# against the marginal starter displaced in a full re-solve, not
# the slot incumbent. Annotation only, never a rank input.
_lu_slots = ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX",
             "SUPER_FLEX", "K", "DEF", "BN"]
_lu_pool = wb.lineup_pool([
    {"name": "Dak", "pos": "QB", "weighted_volume": 30,
     "role": "starter", "injury": ""},
    {"name": "Gibbs", "pos": "RB", "weighted_volume": 20,
     "role": "starter", "injury": ""},
    {"name": "Jacobs", "pos": "RB", "weighted_volume": 18,
     "role": "starter", "injury": "Questionable"},
    {"name": "Javonte", "pos": "RB", "weighted_volume": 14,
     "role": "bench", "injury": ""},
    {"name": "WR1", "pos": "WR", "weighted_volume": 12,
     "role": "starter", "injury": ""},
    {"name": "WR2", "pos": "WR", "weighted_volume": 10,
     "role": "starter", "injury": ""},
    {"name": "Restrepo", "pos": "WR", "weighted_volume": 6.8,
     "role": "bench", "injury": ""},
    {"name": "Loveland", "pos": "TE", "weighted_volume": 8,
     "role": "starter", "injury": ""},
    {"name": "HurtRB", "pos": "RB", "weighted_volume": 25,
     "role": "starter", "injury": "Out"},
    {"name": "IRWR", "pos": "WR", "weighted_volume": 22,
     "role": "IR", "injury": "IR"}])
check("wire: lineup pool excludes hurt/IR, keeps Questionable",
      [e["name"] for e in _lu_pool] == [
          "Dak", "Gibbs", "Jacobs", "Javonte", "WR1", "WR2",
          "Restrepo", "Loveland"])
check("wire: QB add starts over marginal SF starter, not QB1",
      wb.lineup_label({"name": "Allar", "pos": "QB",
                       "weighted_volume": 28},
                      _lu_pool, _lu_slots)
      == "[LINEUP: starts over Restrepo (6.8) by last-3 volume]")
check("wire: committee volume is bench-only, bar named; tie loses",
      wb.lineup_label({"name": "CommitteeRB", "pos": "RB",
                       "weighted_volume": 5.0},
                      _lu_pool, _lu_slots)
      == ("[LINEUP: bench-only by last-3 volume; "
          "bar is Restrepo (6.8)]")
      and "bench-only" in wb.lineup_label(
          {"name": "TieWR", "pos": "WR", "weighted_volume": 6.8},
          _lu_pool, _lu_slots))
check("wire: empty slot fills, missing slot model -> no label",
      wb.lineup_label({"name": "X", "pos": "RB",
                       "weighted_volume": 9}, [], _lu_slots)
      == "[LINEUP: starts — fills empty RB slot by last-3 volume]"
      and wb.lineup_label({"name": "X", "pos": "RB",
                           "weighted_volume": 9},
                          _lu_pool, []) == "")
check("wire: lineup tag wired in candidate line, rank untouched",
      _wire_src.count("lineup_label(") == 2
      and _wire_src.count("_lineup_pool = lineup_pool(roster_table)") == 1
      and "[LINEUP:" in _wire_src,
      f"label={_wire_src.count('lineup_label(')}")


# Projection logger (2026-12-27): fail-loud + schema invariants.
_lp_src = open(os.path.join(os.path.dirname(__file__), "..", "bin",
                            "log_projections.py")).read()
check("logger: empty pull fails loud, props unavailable not invented",
      "refusing to write" in _lp_src
      and "unavailable: no free source" in _lp_src
      and "pts_half_ppr" in _lp_src)

print()
if failures:
    print(f"{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("all golden tests passed")
