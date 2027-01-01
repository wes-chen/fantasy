#!/usr/bin/env python3
"""Fantasy trade board: league-wide needs/surplus + candidate deals.

Pulls live Sleeper rosters, FantasyCalc redraft values (settings-matched:
superflex/QB count, team count, PPR), FantasyPros rest-of-season ECR +
bye weeks (independent cross-check, scraped from their rankings page),
the season clock (NFL week vs trade deadline -> posture), and the league's
completed trade history as market comps. Prints a readable board; the
analyst (persona) turns it into recommendations.

Usage:
  trade_board.py --league <league_id> --me <user_id>
                 [--players-cache ~/workspace/sleeper/players.json]
"""
import argparse, json, os, re, sys, time, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fantasy_insights as fi  # G1-G10 analytics (pure functions + fetchers)

SLEEPER = "https://api.sleeper.app/v1"
FC = "https://api.fantasycalc.com/values/current"

# --- tuning constants (see gap-analysis ADV-FF-05/06/09/10) ---
CHURN_THRESHOLD = 1.4  # persona veto (SKILL.md judgment 7): no ADD/DROP churn
                       # below a ~40% value edge — a 12% edge in the 14-team
                       # desert means dropping a healthy contributor for a
                       # streamer, exactly the churn the persona prevents.
WPOS = ("QB", "RB", "WR", "TE", "K", "DEF")  # waiver model covers K/DEF:
                       # Wesley's real claims are mostly K/DST.
HURT = ("Out", "IR", "Doubtful", "Suspended")  # never suggest adding


def g1_veto_injured(buys, sells, inj_of):
    """#28 (ADV-FF-19): injury veto for the G1 usage-gap radar.

    The waiver engine excludes HURT-status players from suggestions, but
    fi.usage_gaps() has no injury context — so a season-IR player
    (De'Von Achane, torn ACL, 2026-10-05) surfaced as a WIRE "buy the
    usage" target. Same veto here: drop any gap row whose Sleeper
    injury_status is in HURT before the board emits HOLD/SHOP/TARGET/WIRE
    lines. inj_of(nkey) -> injury_status string ("" when unknown).
    Returns (kept_buys, kept_sells, n_vetoed). Unknown status stays.
    """
    kept_buys = [r for r in buys if (inj_of(r["nkey"]) or "") not in HURT]
    kept_sells = [r for r in sells if (inj_of(r["nkey"]) or "") not in HURT]
    return (kept_buys, kept_sells,
            len(buys) - len(kept_buys) + len(sells) - len(kept_sells))
# --- NF-01: waiver priority cost model (see gap-analysis NF-01) ---
# The engine suggests ADD/DROP pairs but never priced the priority slot
# burned. Opportunity cost = P(a better target emerges before the weekly
# waiver run — per-league, ADV-FF-20) x typical pickup value; scarce
# slots demand a bigger edge.
BASE_EMERGE = 0.6     # ~3-in-5 weeks a claim-worthy target emerges on a RICH
                      # wire; scaled down by wire richness for deep leagues
SCARCE_SLOT_CUTOFF = 3  # slots 1..3 are scarce: spending one is a real cost
SCARCE_SLOT_MIN_EDGE = 0.75  # a scarce slot demands a >=75% value upgrade
                      # (stricter than the 40% CHURN_THRESHOLD gate) —
                      # a 40% edge means less when it costs the #1 slot
TYPICAL_EDGE_FALLBACK = 6.0  # assumed median pickup edge when this run
                      # suggests no moves; ~one flex-starter tier jump

# --- E6: value-gap fairness bands (see gap-analysis E6) ---
# A raw gap percentage is unanchored: is 25% "close enough"? Bands give the
# persona a calibrated read, and the trade-history section prints this
# league's largest accepted gap as the live calibration (recalibrated every
# run as trades complete — a league that accepted 59% for a QB is a market
# where STRETCH gaps are ordinary business).
def fairness_band(gap):
    """Fairness band for a value gap (fraction 0..1), from E6."""
    if gap < 0.10:
        return "EXCELLENT"
    if gap <= 0.20:
        return "FAIR"
    if gap <= 0.35:
        return "STRETCH"
    return "UNFAIR"


def fairness_gap(mine_total, theirs_total):
    """Fairness gap between two sides' RAW FantasyCalc market values.
    The gap is a market-price concept: how far apart the two sides' market
    values are. It is ALWAYS computed on raw values in every section —
    injury discounts (E5) and playoff-schedule weights (G5) belong in the
    lineup-points delta, where they already live. (#19: the 2-for-1
    section used discounted values while 1-for-1 used raw, so the same
    band label meant two different things on one page.)"""
    return abs(mine_total - theirs_total) / max(mine_total, theirs_total, 1)


def price_delta_tag(delta):
    """Row marker for a chip whose FantasyCalc value moved materially
    since the previous board run (the Oct 9 Deebo lesson: Kamara's value
    cratered between the morning board and the afternoon reprice, and
    the 30-day trend couldn't see it). Returns "" when there is no
    material move — rows print exactly as before."""
    if not delta:
        return ""
    sign = "+" if delta > 0 else ""
    return f" [PRICE {sign}{delta:.0%} vs last board]"

def wire_richness(num_teams):
    """Wire talent density: small-league wires are rich (replacement level
    is high, a better target almost always emerges); 14-team wires are a
    desert where most weeks nothing claim-worthy appears."""
    if num_teams <= 6:
        return 1.0
    if num_teams <= 10:
        return 0.6
    return 0.3

def waiver_slot(rosters, me):
    """Wesley's waiver slot from settings.waiver_position (field verified
    against live Sleeper rosters output). Falls back to roster_id order —
    Sleeper's default display order — if the field is ever absent."""
    mine = next((r for r in rosters if r.get("owner_id") == me), None)
    if mine is None:
        return None
    wp = (mine.get("settings") or {}).get("waiver_position")
    if wp:
        return int(wp)
    ordered = sorted(rosters, key=lambda r: r.get("roster_id") or 0)
    return next(i for i, r in enumerate(ordered, 1)
                if r.get("owner_id") == me)

def reset_waiver_priority(rosters, me):
    """Standings-derived waiver order for reverse-standings leagues
    (waiver_type=1, reset weekly): worst-first by wins, then lowest
    points-for (fpts + fpts_decimal/100). Sleeper's live waiver_position
    is POST-SPEND order — after Wesley spends claims it drops him to the
    back (snapusa showed 14/14 on 2026-10-27) until the weekly reset
    restores standings order — so the board prints both and Monday
    claims are priced off this reset order, not the live slot. Ties fall
    back to API order (Sleeper's exact tiebreak is unverified); returns
    None when Wesley's roster is absent."""
    mine = next((r for r in rosters if r.get("owner_id") == me), None)
    if mine is None:
        return None

    def _key(r):
        s = r.get("settings") or {}
        return ((s.get("wins") or 0),
                (s.get("fpts") or 0) + (s.get("fpts_decimal") or 0) / 100.0)

    ordered = sorted(rosters, key=_key)
    return next(i for i, r in enumerate(ordered, 1)
                if r.get("owner_id") == me)

def slot_scarcity(position, num_teams):
    """0..1: 1.0 at #1 (top of the order), ~0 at the tail (near-free)."""
    return max(0.0, 1.0 - (position - 1) / max(num_teams, 1))

def hold_value(position, num_teams, typical_edge):
    """Expected value of holding the slot: P(better target emerges before
    the league's weekly waiver run) x typical pickup edge.

    P = base emergence x slot scarcity x wire richness. Rationale: in a
    rich-wire small league a #1 slot is likely to catch a better target
    next week; in a thin-wire deep league at #7 the slot is nearly free."""
    p = (BASE_EMERGE * slot_scarcity(position, num_teams)
         * wire_richness(num_teams))
    return p, p * typical_edge

def slot_verdict(edge, drop_val, position, num_teams, forced=False):
    """NF-01 slot-cost veto: a scarce (top-3) slot burned on a marginal gain
    is flagged HOLD. Layers on top of the 1.4x CHURN_THRESHOLD — a claim that
    clears the churn gate can still be a bad spend at #1. Forced
    replacements (a hurt starter must be replaced) are never flagged."""
    if forced or edge is None or drop_val is None:
        return None
    if position is not None and position <= SCARCE_SLOT_CUTOFF:
        if edge < SCARCE_SLOT_MIN_EDGE * drop_val:
            return (f"BURNS #{position} — edge too thin, HOLD "
                    f"(scarce slot needs >={SCARCE_SLOT_MIN_EDGE:.0%} "
                    f"upgrade)")
    return None
INJURY_DISCOUNT = {  # E5: discount stale values before RANKING (ADV-FF-10)
    "Out": 0.5, "IR": 0.5, "Suspended": 0.5,
    "Doubtful": 0.7, "Questionable": 0.85,
}

WAIVER_RUN_MINUTE = {  # Tue 00:MM PT per league (ADV-FF-20 observed runs)
    "1320161122837368832": 5,   # snapusa ~12:05am Tue PT
    "1379714328738955264": 2,   # weekend warriors ~12:02am Tue PT
}


def _next_tue_run_ms(after_ms, run_minute=5):
    """First Tuesday 00:MM PT strictly after after_ms (epoch ms).

    The run that lifts a game lock is the first one after the kickoff —
    a Sunday kickoff lifts at Tue 00:MM (~38h later), a Thursday-night
    kickoff at the following Tuesday's run.
    """
    dt = datetime.fromtimestamp(after_ms / 1000,
                                tz=ZoneInfo("America/Los_Angeles"))
    days = (1 - dt.weekday()) % 7  # weekday(): Mon=0, Tue=1
    cand = dt.replace(hour=0, minute=run_minute, second=0,
                      microsecond=0) + timedelta(days=days)
    if cand.timestamp() * 1000 <= after_ms:
        cand += timedelta(days=7)
    return int(cand.timestamp() * 1000)


def game_clear_ms(team, kickoffs, now_ms, run_minute=5):
    """Next Tue run (epoch ms) after the team's kickoff, or None when no
    game lock applies — no game that week (bye), kickoff still in the
    future, or the run since kickoff already happened."""
    if not team or not kickoffs:
        return None
    try:
        k = int(kickoffs.get(team))
    except (TypeError, ValueError):
        return None
    if not k or now_ms < k:
        return None
    nxt = _next_tue_run_ms(k, run_minute)
    return nxt if now_ms < nxt else None


def game_locked(team, kickoffs, now_ms, run_minute=5):
    """True when a player's team has kicked off and the weekly waiver run
    since that kickoff has not happened yet (2026-11-16 lesson: on Monday
    evening every unowned player whose team played Sunday is waiver-locked
    — the add files as a claim and burns priority — even when the player
    was dropped weeks ago and the drop clock is long past. Four Monday
    "FA NOW" adds — Hutchinson, Perine, Meyers, Fields — all went through
    as waiver claims and burned snapusa #10 to #14). A bye-week team (no
    kickoff row) is never locked; a kickoff in the future never locks."""
    return game_clear_ms(team, kickoffs, now_ms, run_minute) is not None


def acquisition_path(pid, recent_drops, waiver_clear_days=2, now_ms=None,
                     game_kickoffs=None, team=None, run_minute=5):
    """FA NOW vs CLAIM (ADV-FF-18): two independent locks, either one
    means a claim. (1) Drop clock: a player dropped within the league's
    waiver_clear_days sits on waivers (claim: clears ~waiver_clear_days
    after the drop on his own schedule — observed in the WW league
    2026-10-15: Ja'Marr Chase dropped Tue ~12:59pm PT, cleared Thu
    ~12:02pm PT, ~47h, never waiting for a weekly run; snapusa cases:
    Chase McLaughlin dropped Wed 10/21 ~10:19am PT, added as a free
    agent Fri 10/23 6:05pm PT; Jordan Addison dropped Sun 11/15 9:53am
    PT, a free agent Tue 11/17 9:55am PT). (2) Game lock: an unowned
    player whose team has kicked off stays locked until the next weekly
    run, whatever the drop clock says — Wesley's 9/23 ruling still
    applies: price priority only when a claim is actually required, and
    a game lock is a claim actually required."""
    pid = str(pid)
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    if game_locked(team, game_kickoffs, now_ms, run_minute):
        return "claim"
    try:
        days = int(waiver_clear_days or 2)
    except (TypeError, ValueError):
        days = 2
    dropped_at = recent_drops.get(pid)
    if dropped_at and (now_ms - int(dropped_at)) < days * 86400 * 1000:
        return "claim"
    return "fa"

# ADV-FF-20 (corrected 2026-10-16; superseded for snapusa 2026-10-20): the
# league's real waiver-run time, from live observation. snapusa: the Oct 14
# "yeah that waiver is running at wed 11pm" confirmation and Roman Wilson's
# Wed 11:00pm PT clear were superseded 2026-10-20 — Wesley's Monday-night
# claims processed Tue ~00:05 PT and his app screenshot reads "Runs at
# Tuesday 12:05am". weekend warriors: live transaction history shows
# processed claims on Tuesdays at ~12:02am PT (verified 9/22, 9/29, 10/6) —
# the 2026-10-15 ADV-FF-20 change wrongly pinned Wednesday for both leagues.
# Sleeper's waiver_day_of_week field still reads 1 (Monday), which the old
# code mapped to "clears Tue 12:00am PT" — that mapping is stale and no
# longer trusted. If a claim ever clears at a different time, update this
# table: the golden tests pin the labels, so drift trips a test instead
# of him.
WAIVER_RUN_LABEL = {
    "1320161122837368832": "clears ~12:05am Tue PT",  # snapusa
    "1379714328738955264": "clears Tue ~12:02am PT",  # weekend warriors
}


def clear_label(league):
    """Waiver-clear wording. Prefer the observed per-league run time
    (WAIVER_RUN_LABEL); fall back to the Sleeper waiver_day_of_week field
    marked unverified — that field once lied about a Tuesday clear."""
    league = league or {}
    lid = str(league.get("league_id") or "")
    if lid in WAIVER_RUN_LABEL:
        return WAIVER_RUN_LABEL[lid]
    dow = (league.get("settings") or {}).get("waiver_day_of_week")
    return f"clears (waiver day {dow} — unverified)"

def claim_eta(fapid, recent_drops, waiver_clear_days=2, weekly_lbl="",
              now_ms=None, game_kickoffs=None, team=None, run_minute=5):
    """Clear-time wording for a CLAIM tag. Two locks, effective clear is
    the LATER of the two. (1) Drop clock: a player dropped inside the
    league's waiver-clear window clears ~waiver_clear_days after the drop
    on his own schedule — NOT at the weekly run. Observed in the WW league
    2026-10-15: Ja'Marr Chase was dropped Tue ~12:59pm PT and cleared Thu
    ~12:02pm PT (~47h), never waiting for a weekly run (Wesley's 2-day
    cooldown correction); snapusa: Jordan Addison dropped Sun 11/15
    9:53am PT, a free agent Tue 11/17 9:55am PT — past the Tue 00:05 run,
    so the drop clock, not the run, freed him. (2) Game lock: a player
    whose team has kicked off clears at the next Tue run — if that run is
    later than the drop expiry, the weekly-run label is the ETA (the
    2026-11-16 case: Hutchinson's drop clock had expired Saturday, but
    his team played Sunday, so he was still locked Monday night and only
    cleared at the Tue run). Anything past both locks uses the weekly-run
    label, since the claim then sits for the next weekly process."""
    pid = str(fapid)
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    try:
        days = int(waiver_clear_days or 2)
    except (TypeError, ValueError):
        days = 2
    try:
        dropped_at = int((recent_drops or {}).get(pid))
    except (TypeError, ValueError):
        dropped_at = None
    drop_eta = None
    if dropped_at and (now_ms - dropped_at) < days * 86400 * 1000:
        drop_eta = dropped_at + days * 86400 * 1000
    game_clear = game_clear_ms(team, game_kickoffs, now_ms, run_minute)
    if drop_eta is None and game_clear is None:
        return weekly_lbl
    if game_clear is not None and (drop_eta is None
                                   or game_clear >= drop_eta):
        return weekly_lbl
    eta = datetime.fromtimestamp(drop_eta / 1000,
                                 tz=ZoneInfo("America/Los_Angeles"))
    return (f"clears ~{eta.strftime('%a')} "
            f"{eta.strftime('%I:%M%p').lower().lstrip('0')} PT "
            f"({days}d drop cooldown)")

def claim_is_stale(filed_date, today=None):
    """True when a still-FA pending claim is older than one full weekly
    waiver cycle. Both leagues run weekly (snapusa Tue ~12:05am PT, WW
    Tue ~12:02am PT) and a drop-cooldown claim clears in ~2 days, so a
    claim filed 8+ days ago that is still a free agent has necessarily
    passed a run without clearing — it lapsed, was withdrawn in-app
    (invisible to the registry), or the row was never resolved, and its
    'expected clears' ETA is stale. 8 days, not 7: a claim filed just
    after a run legitimately waits ~7 days for the next one. Fail-open
    (False) on unparsable or future dates. The board keeps suppressing
    the ADD on a stale row — the note tells chat to resolve the row;
    only chat edits the registry."""
    try:
        from datetime import date as _date
        filed = _date.fromisoformat(str(filed_date).strip())
    except (TypeError, ValueError):
        return False
    if today is None:
        today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    try:
        return (today - filed).days >= 8
    except TypeError:
        return False

def offer_age_days(sent_date, today=None):
    """Days since an offer was sent (None when the date is unparsable or
    in the future — fail-open, never a phantom age)."""
    try:
        from datetime import date as _date
        sent = _date.fromisoformat(str(sent_date).strip())
    except (TypeError, ValueError):
        return None
    if today is None:
        today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    try:
        age = (today - sent).days
    except TypeError:
        return None
    return age if age >= 0 else None

def offer_is_stale(sent_date, today=None):
    """True when a pending offer has been open 7+ days. Registry history:
    offers sent Sep 20-29 resolved within 2 days (rejected Sep 22/24,
    expired Oct 4 by confirmation) and the Nov 5 Vele feeler was
    countered the same day; the longest-lived resolved offer, the Oct 28
    Harrison counter, resolved on day 7 — so 7 is the outer edge of
    normal. A pending offer at 7+ days has almost certainly been answered
    in-app (a counter or decline is invisible to the registry) or
    forgotten, and its ON-BLOCK then blocks trades on a dead offer — the
    live case: the Nov 5 Jeanty+Vele->Lawrence counter, dead at its
    5:15pm lock that evening, still blocking Jeanty on Nov 8. Display
    only: the block stays (same as the claims STALE pattern) — the note
    tells chat to resolve the row; only chat edits the registry. Fail-open
    (False) on unparsable or future dates."""
    _age = offer_age_days(sent_date, today=today)
    return _age is not None and _age >= 7

def effective_onblock(onblock, deadline_passed):
    """ON-BLOCK map that actually gates the board (2026-12-12).

    A pending offer only commits a player while a trade can still
    process. Past the trade deadline the registry rows are moot — no
    deal can land — yet the raw map kept (a) tagging roster lines
    [ON-BLOCK], (b) printing PENDING OFFERS as "never propose", and
    worst (c) protecting bench players from the waiver DROP pool and
    the G8 DROP CANDIDATES via the shared protection set, so a stale
    row (the Dec 6 Moore/Adams deal, processed Dec 8, still
    `pending` in the registry) silently removed players from
    playoff waiver decisions. Post-deadline the effective map is
    empty; the raw rows still render in PENDING OFFERS marked MOOT
    so chat resolves the registry — the board never edits it.
    Pre-deadline the map passes through untouched."""
    return {} if deadline_passed else (onblock or {})

def slot_math(roster, rp, reserve_slots):
    """Live active/bench/IR arithmetic (E14). Sleeper double-lists IR
    occupants in `players`, so active = players minus the reserve
    overlap; a roster is FULL when active >= len(roster_positions). Every
    ADD/DROP the board emits is validated against this — the 9/23
    Rodgers advice ("no drop needed") was built on a bad roster read
    and this is the machine check that kills that class."""
    pids = [str(x) for x in ((roster or {}).get("players") or [])]
    res = {str(x) for x in ((roster or {}).get("reserve") or [])}
    reserve_ids = [p for p in pids if p in res]
    active = len(pids) - len(reserve_ids)
    bench_max = len(rp or [])
    slots, open_ = ir_capacity(reserve_slots, len(reserve_ids))
    return {"active": active, "bench_max": bench_max,
            "drop_needed": active >= bench_max,
            "reserve_ids": reserve_ids, "ir_slots": slots, "ir_open": open_}

def ir_move_valid(pid, reserve_ids, ir_open):
    """IR-move gate (E14/ADV-FF-16): any recommendation to move a player
    into the IR slot must pass this first. Catches the 9/23 no-op —
    Pacheco was already in reserve, so the "move" freed no bench slot.
    The caller must separately confirm IR eligibility from
    injury_status; this function validates occupancy only."""
    pid = str(pid)
    if pid in {str(x) for x in (reserve_ids or [])}:
        return (False, "already on IR — the move is a no-op")
    try:
        open_ = int(ir_open or 0)
    except (TypeError, ValueError):
        open_ = 0
    if open_ <= 0:
        return (False, "IR full — stashing here costs an active roster spot")
    return (True, "ok")

# E5 timing bracket: a season-ending-style injury hurts less early in the
# year (the player may return and contribute) than late (the season is
# nearly over). Applies to Out/IR/Doubtful only — Questionable and
# Suspended keep their static multipliers.
def injury_week_bracket(nfl_week):
    """Timing multiplier for season-long injury designations (E5)."""
    if nfl_week is None or nfl_week <= 6:
        return 1.0
    if nfl_week <= 12:
        return 0.85
    return 0.6


def injury_discount(status, nfl_week=None):
    """Value multiplier for an injury designation (E5).

    ADV-FF-10 applied the static status multiplier; E5 adds the season
    timing: Out/IR/Doubtful decay as the season progresses (an 8-week
    injury in Week 12 is worth far less than the same injury in Week 3).
    Pass nfl_week=None (the default) for the static behavior when the
    week is unknown."""
    base = INJURY_DISCOUNT.get(status or "", 1.0)
    if status in ("Out", "IR", "Doubtful"):
        base *= injury_week_bracket(nfl_week)
    return base


def value_range(val, trend30d):
    """E7: per-player value RANGE from 30-day trend volatility.

    Single-point FantasyCalc values overstate precision. The 30-day
    trend is the signed drift over the last month; treat half its
    magnitude as the +/- uncertainty band around the point value — a
    move inside that band isn't distinguishable from recent noise.
    Returns (lo, hi) as ints, lo clamped at 0."""
    try:
        half = abs(int(trend30d or 0)) / 2
    except (TypeError, ValueError):
        half = 0.0
    v = val or 0
    return (max(0, int(v - half)), int(v + half))


# E7: a swap is a "low-signal lateral" when FantasyCalc itself doesn't
# consider either side's 30-day move worth displaying (displayTrend False
# on both sides) AND the projected lineup gain is under this fraction of
# the larger point value. Flagged, not dropped — fit/bye reasons can
# still justify the deal.
FLAT_TREND_DELTA_FRAC = 0.10


def low_signal_lateral(mine_disp, theirs_disp, delta, mine_val, theirs_val):
    """E7: the "this move matters" filter — flag, don't drop.

    Both 30-day trends flat (FC displayTrend False on both sides) plus a
    small lineup delta relative to the point values = a lateral move the
    numbers alone can't justify. Returns a flag string, or "" when the
    move carries a real signal."""
    if mine_disp or theirs_disp:
        return ""
    try:
        big = max(float(mine_val), float(theirs_val))
    except (TypeError, ValueError):
        big = 0.0
    if big <= 0:
        return ""
    if delta < FLAT_TREND_DELTA_FRAC * big:
        return (" [LOW-SIGNAL LATERAL: both 30-day trends flat, "
                "lineup delta small]")
    return ""


def remaining_playoff_weeks(nfl_week, pstart=15, last=18):
    """Playoff weeks still ahead: pstart..last, past weeks dropped
    (2026-12-28 — in Week 17 both boards still weighted matchups by
    the already-played W15 opponent: wire DvP multiplier keyed off
    W15, G5 averaged W15-18. A played game cannot change a claim).
    Before the playoffs this is the full slate; after `last`, []."""
    return [w for w in range(pstart, last + 1) if w >= nfl_week]


def g5_active(nfl_week, pweight):
    """G5 playoff-schedule weight gate (ADV-FF-13): active from Week 5 (the
    season-clock point where playoff weeks start mattering in deals), and
    only when the nflverse fetch produced multipliers."""
    return nfl_week >= 5 and bool(pweight)


def legal_drops(bench, reserve_ids, drop_needed):
    """DROP candidates for a legal ADD/DROP pair (E14 follow-up).

    When the roster is FULL, dropping an IR/reserve occupant frees no
    ACTIVE bench slot — the ADD would have nowhere to go. So on a full
    roster the drop must come from the active roster; when slots are open,
    any bench player (including reserve occupants) is a legal drop.
    """
    res = {str(x) for x in (reserve_ids or [])}
    if drop_needed:
        return [b for b in bench if str(b.get("id")) not in res]
    return list(bench)


def waiver_drop_pool(bench, reserve_ids, drop_needed, protected_ids,
                     extra=None, adj=None, mult=None):
    """DROP pool for waiver ADD/DROP suggestions (G8 unification).

    legal_drops() answers only "is the drop legal" (E14 slot math). The
    suggestion engine must ALSO not name a G8-protected player as the
    drop: a handcuff, a backup whose starter is hurt (he'd start), a
    rising-usage player, or a player with an open offer on him — the
    G8 clog audit prints that same player as protected. Before this
    helper the two sections disagreed: suggested moves could drop a
    protected player the audit listed as protected two lines below.
    protected_ids: Sleeper player ids (str) in the G8 protection sets.
    extra: additional bench-shaped dicts to consider as drops (2026-11-15:
    duplicate K/DEF units from duplicate_kdef_drops() — the bench arg
    covers QB/RB/WR/TE only, so a second kicker never entered the pool).
    Extras pass the same legal + protected filters, and the pool is
    re-sorted by value ascending so a val-0 duplicate sorts first — it
    is the cheapest drop on the roster.
    adj: optional {str sid: ECR-implied value} from
    divergence_adjusted_value (2026-11-18). When supplied, each entry
    carries the adjusted value as "dval" and the pool sorts and gates on
    dval, so a stale-high bench player can't shield himself from being
    the drop; "val" stays the raw FantasyCalc number for display (see
    div_adjust_tag). Without adj, dval is absent and behavior is exactly
    the old one — the pool returns legal_drops' entries, in order.
    mult: optional {str sid: factor} raised-bar multipliers
    (2026-12-24 contingent bench — heir to another roster's injured
    starter, wire CONTINGENT_MULT x1.5). dval = (adj value or val) x
    factor, so the pool order and the churn gate price the option;
    still droppable when clearly cheapest, never excluded on this
    alone. The pure ECR-implied value rides as "ecr_val" so
    div_adjust_tag never prints the multiplied number as ECR-implied.
    """
    pool = legal_drops(bench, reserve_ids, drop_needed)
    prot = {str(x) for x in (protected_ids or [])}
    pool = [b for b in pool if str(b.get("id")) not in prot]
    if extra:
        res = {str(x) for x in (reserve_ids or [])}
        for b in extra:
            if str(b.get("id")) in prot:
                continue
            if drop_needed and str(b.get("id")) in res:
                continue
            pool.append(b)
    _adj = adj or {}
    _mult = mult or {}
    if _adj or _mult:
        pool = [dict(b, dval=_adj.get(str(b.get("id")),
                                      b.get("val", 0) or 0)
                     * _mult.get(str(b.get("id")), 1.0),
                     ecr_val=_adj.get(str(b.get("id"))))
                for b in pool]
    if extra or _adj or _mult:
        # The call site sorts bench by value ascending before this call,
        # so re-sorting here is a no-op without adj — but it pins the
        # extras (val 0) first even if a caller passes an unsorted bench,
        # and with adj it orders by the ECR-implied value. Without either,
        # the pool keeps the caller's order exactly (the E14 check pins
        # waiver_drop_pool == legal_drops in that case).
        pool.sort(key=lambda b: b.get("dval", b.get("val", 0) or 0))
    return pool


def div_adjust_tag(b):
    """Move-line tag for a divergence-adjusted drop (2026-11-18).

    The printed DROP value is the raw FantasyCalc number, so a drop
    chosen on its ECR-implied value says so — otherwise the Tuesday
    worker would "correct" the drop back to the stale-high player.
    """
    # ecr_val (pure ECR-implied) wins over dval: dval may carry the
    # contingent x1.5 raised bar on top (2026-12-24), and printing
    # that product as "ECR-implied" would misstate the feed.
    dval = b.get("ecr_val")
    if dval is None and "ecr_val" not in b:
        dval = b.get("dval", b.get("val", 0) or 0)
    val = b.get("val", 0) or 0
    if dval is not None and dval < val:
        return f" [CALC HIGHER: ECR-implied {int(dval)}]"
    return ""


def contingent_tag(b, contingent):
    """Move-line tag for a contingent-bench drop (2026-12-24 mirror
    of wire fmt_contingent): the DROP is the absorbed heir to an
    injured starter on another roster — his value is an option on
    that starter's status, priced with a raised bar in the pool.
    Every surface that names him as a DROP carries it."""
    label = (contingent or {}).get(str((b or {}).get("id")))
    if not label:
        return ""
    return (f" [CONTINGENT — heir to {label}; bar raised, "
            f"value tied to his status]")


def closes_coverage_gap(pos, drop_pos, gap_poses):
    """Does a waiver ADD at `pos` close a coverage gap?

    Only when the gap is at the added position AND the paired drop isn't
    at the same position — a TE-for-TE swap closes nothing, while ADD TE /
    DROP bench WR turns a forced-zero risk into a real bench option.
    FLEX-POOL gaps are excluded from the tag: a pool gap is a depth
    problem any flex-eligible add eases, not a slot a single add closes.
    """
    return pos in gap_poses and pos != "FLEX-POOL" and drop_pos != pos


def creates_coverage_gap(add_pos, drop, bypos, base_slots, flex_slots,
                         injury_of, num_teams, is_sf, cur_gap_poses):
    """Positions whose coverage gap a waiver move would CREATE.

    The mirror of closes_coverage_gap: a DROP can strand a slot the
    audit exists to protect. Recompute fi.coverage_gaps() on the
    post-move roster (drop removed, add inserted — add_pos None when
    the ADD goes to IR, as in the E15 stash hunt, so it adds no active
    cover) and return the TE/QB gaps that were not already present,
    sorted for a stable tag order. FLEX-POOL is excluded, same as the
    close tag: a pool gap is a depth problem, not a slot a single move
    creates or closes. 4-team leagues return [] — coverage_gaps() is
    silent there. The live case (2026-11-20): ADD RB/TE / DROP Jimmy
    Garoppolo drops Wesley's only QB3 in Superflex while the board
    prints no warning; ADD QB / DROP Garoppolo keeps 3 QBs and
    creates nothing.
    """
    hypo = {p: [x for x in lst if x["id"] != drop["id"]]
            for p, lst in bypos.items()}
    if add_pos is not None:
        hypo.setdefault(add_pos, []).append(
            {"id": "__new__", "name": "", "pos": add_pos, "val": 0})
    new_gaps = fi.coverage_gaps(hypo, base_slots, flex_slots, injury_of,
                                num_teams, is_sf=is_sf)
    return sorted({g["pos"] for g in new_gaps
                   if g["pos"] in ("TE", "QB")}
                  - set(cur_gap_poses or ()))


# Rising-role wire signal (2026-11-24 Ty Johnson lesson): a free agent
# whose last game shows a live role but whose FantasyCalc value is ~zero
# never surfaces as a suggested ADD — the engine only ever considers the
# top-valued FA per position — and the G1 WIRE line only catches
# usage-vs-output gaps (buy-low), not a role breakout. Johnson (BUF
# passing-down back: 9 touches, 12.7 PPR W11, season-high snaps) was
# invisible to the board while it suggested Dobbins, whose snap share had
# collapsed to 1%. This selector is the breakout half of the recent-role
# shield: same last-game window, but the touches branch only (the snap
# branch alone is blocking-TE noise on the wire) plus a last-game PPR
# floor, so empty touches (8 touches, 1.5 PPR) don't surface. The HURT
# veto mirrors G1 #28. Prints a line only — never a suggested move.
RISING_ROLE_TOUCHES = 8
RISING_ROLE_PPR = 8.0
RISING_ROLE_MAX = 3


def rising_role_wire(usage, nfl_week, sid_of, players, rostered, claims,
                     top_fa_sids):
    """Free agents with a live last-game role, ranked by last-game PPR.

    usage: fi.load_usage() rows keyed by nkey; sid_of maps nkey -> Sleeper
    id; players is the Sleeper players DB; rostered/claims/top_fa_sids
    are str-sid sets (claimed players are never re-recommended; a
    top-4 FA at his position is already surfaced, so listing him again
    adds noise). Returns up to RISING_ROLE_MAX dicts, best last-game
    PPR first. Missing last_pts (rows built before the field existed)
    reads as 0 and fails the PPR gate — never a crash, never a guess.
    """
    rows = []
    for nkey, u in (usage or {}).items():
        if u.get("pos") not in ("RB", "WR", "TE"):
            continue
        if (u.get("games") or 0) < fi.G1_MIN_GAMES:
            continue
        if (u.get("last_week") or 0) < nfl_week - fi.RECENT_ROLE_WEEKS_AGO:
            continue
        if (u.get("last_touches") or 0) < RISING_ROLE_TOUCHES:
            continue
        if (u.get("last_pts") or 0) < RISING_ROLE_PPR:
            continue
        sid = sid_of(nkey)
        if not sid:
            continue
        sid = str(sid)
        if sid in rostered or sid in claims or sid in top_fa_sids:
            continue
        p = players.get(sid, {}) or {}
        if not p.get("team"):
            continue
        if (p.get("injury_status") or "") in HURT:
            continue
        rows.append({"sid": sid, "name": u["name"], "pos": u["pos"],
                     "team": u["team"], "last_week": u["last_week"],
                     "last_touches": u["last_touches"],
                     "last_pts": u["last_pts"]})
    rows.sort(key=lambda r: (-r["last_pts"], -r["last_touches"], r["name"]))
    return rows[:RISING_ROLE_MAX]


def ir_capacity(reserve_slots, reserve_count):
    """IR-slot accounting (E13): returns (slots, open).

    Sleeper exposes IR capacity as league settings.reserve_slots and
    occupants as each roster's `reserve` list. A full IR means the next
    injury costs an active roster spot — stash value depends on this.
    """
    try:
        slots = int(reserve_slots or 0)
    except (TypeError, ValueError):
        slots = 0
    try:
        used = int(reserve_count or 0)
    except (TypeError, ValueError):
        used = 0
    return slots, max(slots - used, 0)


def invalid_ir_occupants(reserve_ids, players):
    """IR-slot misuse audit (E13 add-on): reserve occupants with NO injury
    designation on record.

    Sleeper's IR slot is for Out/IR/Doubtful/Suspended players (the HURT
    taxonomy); a healthy player squatting in reserve wastes the slot. On
    2026-10-18 Wesley's weekend-warriors roster had an ACTIVE A.J. Brown
    sitting in the IR slot on a full 16/16 roster, silently blocking all
    adds/claims until flagged by hand. Questionable occupants are NOT
    flagged (Sleeper IR eligibility for Q varies by league setup, and the
    waiver veto treats Q as playable — no false alarms). Returns the pid
    strings of the invalid occupants; the call site maps them to names.
    """
    bad = []
    for pid in (reserve_ids or []):
        if not (((players.get(str(pid), {}) or {}).get("injury_status")) or ""):
            bad.append(str(pid))
    return bad


# Sleeper reserve eligibility by designation: IR/PUP always qualify; the
# rest only when the league's reserve_allow_* setting is on. There is no
# reserve_allow_questionable — a Questionable occupant is ineligible in
# every league and locks the roster (no adds/claims/lineup moves process
# until he is activated or dropped; 2026-12-30 Charbonnet case, where the
# old "Questionable occupants are never flagged" rule hid the lock).
_IR_ALLOW = {"Out": "reserve_allow_out", "Doubtful": "reserve_allow_doubtful",
             "Sus": "reserve_allow_sus", "Suspended": "reserve_allow_sus",
             "NA": "reserve_allow_na", "DNR": "reserve_allow_dnr",
             "COV": "reserve_allow_cov"}


def ir_lock_occupants(reserve_ids, players, settings=None):
    """Reserve occupants whose designation makes them IR-ineligible.

    Returns [(pid, status)] for occupants WITH a designation that does not
    qualify (no-designation occupants are invalid_ir_occupants' job).
    Questionable/Probable never qualify. Out/Doubtful/Sus/NA/DNR/COV
    qualify only when settings carries the matching reserve_allow_* = 1
    (snapusa allows Out/Doubtful/Sus; weekend warriors allows none, so
    even an Out occupant locks there). settings=None/empty = eligibility
    unverifiable for the allow-gated statuses, so only the
    never-eligible ones flag — no false lock alarm off missing data.
    """
    locked = []
    for pid in (reserve_ids or []):
        status = ((players.get(str(pid), {}) or {}).get("injury_status")) or ""
        if not status or status in ("IR", "PUP"):
            continue
        key = _IR_ALLOW.get(status)
        if key is None:
            locked.append((str(pid), status))  # Questionable etc: never
        elif settings and not settings.get(key):
            locked.append((str(pid), status))
    return locked


def ir_line(ir_names, reserve_slots, reserve_count, invalid=(), locked=()):
    """Roster-audit IR line with capacity and a full-IR warning (E13).
    locked = [(name, status)] IR-ineligible occupants (ir_lock_occupants)."""
    slots, open_ = ir_capacity(reserve_slots, reserve_count)
    names = ", ".join(ir_names) if ir_names else "\u2014"
    s = f"  IR: {names} ({len(ir_names)}/{slots} used, {open_} open)"
    if slots and open_ == 0:
        s += (" — IR FULL: the next injury costs an ACTIVE roster spot; "
              "injured stashes can't hide here")
    if invalid:
        n = len(invalid)
        s += (f" — IR SLOT MISUSE: {', '.join(invalid)} "
              f"{'has' if n == 1 else 'have'} no injury designation on record "
              f"but {'sits' if n == 1 else 'sit'} in the IR slot — move "
              f"{'him' if n == 1 else 'them'} back to the bench so the slot is "
              f"actually available for injuries (moving alone frees no active "
              f"roster spot)")
    if locked:
        who = ", ".join(f"{name} [!{status}]" for name, status in locked)
        s += (f" — ROSTER LOCKED: {who} {'is' if len(locked) == 1 else 'are'} "
              f"not IR-eligible in this league, so no add/claim/lineup move "
              f"processes until {'he is' if len(locked) == 1 else 'they are'} "
              f"activated to the bench (drop someone if full — never a "
              f"pending-claim drop leg) or dropped")
    return s

def count_flex_slots(roster_positions):
    """Exact 'FLEX' slots only — 'SUPER_FLEX' is a QB slot in disguise.
    (ADV-FF-09: `"FLEX" in "SUPER_FLEX"` modeled 10 starters in snapusa;
    real offensive slots are 9.)"""
    return sum(1 for s in roster_positions if s == "FLEX")

def bye_group_names(bypos, fp, positions):
    """Bye-week groups for Wesley's own roster: {bye_week: [names]}.

    #22: computed ONCE, before YOUR ROSTER prints, so _btag() can carry
    the [BYE-STACK W..] warning in the at-a-glance roster view; the
    BYE WEEK AUDIT section reuses the same groups. Players with no
    FantasyPros bye data are simply absent (fp maps sid ->
    (bye_week, ecr_rank, tier))."""
    groups = {}
    for p in positions:
        for x in bypos.get(p, []):
            b = fp.get(x["id"], (None, None, None))[0]
            if b:
                groups.setdefault(b, []).append(x["name"])
    return groups

# League id -> short tag used by the pending-offers registry (gh #26:
# on-block is per-league — an open offer in one league must not block the
# same player on the other league's board).
LEAGUE_TAGS = {
    "1320161122837368832": "snapusa",
    "1379714328738955264": "ww",
}


def league_tag(lid):
    """Short registry tag for a Sleeper league id (None when unknown —
    unknown leagues fall back to legacy behavior: all pending rows block)."""
    return LEAGUE_TAGS.get(str(lid))


def load_pending_offers(path, league=None):
    """Wesley's own open trade offers. Returns {player_id: info} for
    status=pending rows. (ADV-FF-07: engine must not double-commit a player
    he has already offered.)

    league: short tag ("snapusa"/"ww") scoping on-block per league (gh #26).
    A row carrying a league tag blocks only in that league; legacy rows
    with no league column block in every league (the old behavior)."""
    onblock = {}
    try:
        fh = open(path)
    except FileNotFoundError:
        return onblock
    for line in fh:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5 or parts[4].lower() != "pending":
            continue
        # New format: ... | status | league | notes. The 6th column counts
        # as a league tag only when it is a recognized one; anything else
        # (legacy rows, typos) degrades to the safe all-leagues default.
        if len(parts) >= 7 and parts[5].lower() in ("snapusa", "ww"):
            row_league = parts[5].lower()
            notes = "|".join(parts[6:]).strip()
        else:
            row_league = None
            notes = "|".join(parts[5:]).strip()
        if league is not None and row_league is not None and row_league != league:
            continue
        onblock[parts[0]] = {"name": parts[1], "partner": parts[2],
                             "date": parts[3], "league": row_league,
                             "notes": notes}
    return onblock


def load_pending_claims(path, league=None):
    """Wesley's own pending waiver claims. Returns {player_id: info} for
    status=pending rows. (Pending claims are invisible to the Sleeper API —
    he files them manually in the app — so this chat-driven registry is the
    only record; Rumi adds a row when he says "I put in a claim for <name>".)

    league: short tag ("snapusa"/"ww") scoping per league (gh #26 logic,
    same as pending offers). A row carrying a league tag applies only in
    that league; legacy rows with no league column apply in every league."""
    claims = {}
    try:
        fh = open(path)
    except FileNotFoundError:
        return claims
    for line in fh:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5 or parts[4].lower() != "pending":
            continue
        if len(parts) >= 7 and parts[5].lower() in ("snapusa", "ww"):
            row_league = parts[5].lower()
            notes = "|".join(parts[6:]).strip()
        else:
            row_league = None
            notes = "|".join(parts[5:]).strip()
        if league is not None and row_league is not None and row_league != league:
            continue
        claims[parts[0]] = {"name": parts[1], "pos": parts[2],
                            "date": parts[3], "league": row_league,
                            "notes": notes}
    return claims


def claim_resolution(pid, my_rid, owner_of, rid2name):
    """Classify a pending claim against live rosters. Returns (state, extra):
    ("cleared", None) — the claimed player is now on his roster;
    ("failed", manager_name) — the claim lost and the player sits on another
    roster; ("pending", None) — still a free agent, claim outstanding.
    Pure: the board prints this; chat resolves the registry row."""
    pid = str(pid)
    owner = owner_of.get(pid)
    if owner is None:
        return ("pending", None)
    if str(owner) == str(my_rid):
        return ("cleared", None)
    return ("failed", rid2name.get(int(owner), "?"))


def load_planned_moves(path, league=None):
    """Wesley's chat-stated fantasy plans (e.g. "ADD Sadiq / DROP McLaughlin,
    if Judkins active" — chat 2026-10-16). Returns {add_pid: info} for
    status=open rows. Chat-driven write path like pending_claims.md: the
    engine never edits the registry; chat marks rows resolved when the
    plan settles.

    Row format:
      add_pid | add_name | add_pos | drop_pid | drop_name | drop_pos |
      date | league | condition | notes | status
    status: open (any other status is resolved history — ignored).
    league: short tag ("snapusa"/"ww") scoping per league (gh #26 logic,
    same as pending claims/offers)."""
    plans = {}
    try:
        fh = open(path)
    except FileNotFoundError:
        return plans
    for line in fh:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 11 or parts[10].lower() != "open":
            continue
        row_league = (parts[7].lower()
                      if parts[7].lower() in ("snapusa", "ww") else None)
        if league is not None and row_league is not None and row_league != league:
            continue
        plans[parts[0]] = {"add_name": parts[1], "add_pos": parts[2],
                           "drop_pid": parts[3], "drop_name": parts[4],
                           "drop_pos": parts[5], "date": parts[6],
                           "league": row_league,
                           "condition": parts[8], "notes": parts[9]}
    return plans


def load_protected_holds(path, league=None):
    """Wesley's protected holds: players he explicitly said to hold, never
    name as a waiver DROP. Returns {player_id: info} for status=hold rows.
    Chat-driven write path like pending_claims.md: the engine never edits
    the registry; chat marks rows resolved when Wesley releases the hold
    or the player leaves the roster. (2026-11-21: Wesley said Nov 18 to
    hold Garoppolo — Patriots-pickup lottery ticket — and the Nov 20
    board still suggested dropping him twice, because no registry
    recorded the correction.)

    league: short tag ("snapusa"/"ww") scoping per league (gh #26 logic,
    same as pending claims/offers). A row carrying a league tag applies
    only in that league; legacy rows with no league column apply in
    every league."""
    holds = {}
    try:
        fh = open(path)
    except FileNotFoundError:
        return holds
    for line in fh:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5 or parts[4].lower() != "hold":
            continue
        if len(parts) >= 7 and parts[5].lower() in ("snapusa", "ww"):
            row_league = parts[5].lower()
            reason = "|".join(parts[6:]).strip()
        else:
            row_league = None
            reason = "|".join(parts[5:]).strip()
        if league is not None and row_league is not None and row_league != league:
            continue
        holds[parts[0]] = {"name": parts[1], "pos": parts[2],
                           "date": parts[3], "league": row_league,
                           "reason": reason}
    return holds


def plan_status(add_pid, plan, my_ids, owner_of, my_rid, rid2name):
    """Classify an open plan against live rosters. Returns (state, extra):
    ("executed", None) — the ADD is on his roster (the move happened; chat
    settles the registry row);
    ("failed", manager) — the ADD landed on another manager's roster;
    ("stale", what) — the planned DROP is no longer on his roster, so the
    plan's drop is moot (the ADD may still be wanted — re-plan the drop);
    ("open", None) — plan still live.
    Pure: the board prints this; chat edits the registry."""
    owner = owner_of.get(str(add_pid))
    if owner is not None and str(owner) == str(my_rid):
        return ("executed", None)
    if owner is not None:
        try:
            who = rid2name.get(int(owner), "?")
        except (TypeError, ValueError):
            who = "?"
        return ("failed", who)
    if str(plan["drop_pid"]) not in my_ids:
        return ("stale", "planned DROP no longer on your roster")
    return ("open", None)


def attach_plan_note(line, add_pid, drop_pid, plans):
    """Append a deviation note to a suggested-move line when the engine's
    DROP for a planned ADD differs from Wesley's stated plan. Returns the
    line unchanged when no open plan covers the ADD or the drops match —
    the standing rule is "never switch a planned drop silently, name the
    change" (Oct 16-18 Sadiq/McLaughlin -> Perine case), so a deviation
    always names both drops and asks which to keep."""
    plan = plans.get(str(add_pid))
    if not plan or str(drop_pid) == str(plan["drop_pid"]):
        return line
    cond = f" ({plan['condition']})" if plan["condition"] else ""
    return (line + f" — PLAN NOTE: your stated plan{cond} was DROP "
            f"{plan['drop_name']} ({plan['drop_pos']}) instead; "
            f"say which to keep")


def value_divergences(bypos, fp, fval, players, eff_slots,
                      deadline_passed=False):
    """Value-divergence flags: FantasyPros ECR rank vs FantasyCalc rank.

    Returns (lines, injured_excluded): the top-10 flag strings plus a
    count of divergent players skipped by the injury veto. An Out/IR/
    Doubtful/Suspended player's two feeds reprice the same injury news
    on different schedules, so a |diff| >= 12 there is a staleness
    artifact, not a signal — the same veto G1 applies (#28, ADV-FF-19).
    The 2026-10-21 case: Davante Adams (ruptured hamstring, Sleeper Out)
    flagged CALC HIGHER on a pre-injury FantasyCalc number. Questionable
    stays flaggable (same as the waiver injury veto), and flagged lines
    carry the [!STATUS] tag (2026-11-07 mirror — the veto already
    excludes the rest, so a tag here is Questionable)."""
    divs = []
    excluded = 0
    for p in eff_slots:
        for x in bypos.get(p, []):
            _, ecr, _ = fp.get(x["id"], (None, None, None))
            fcovr = fval.get(x["id"], (0, 999, 999, 0, False))[2]
            if not ecr or fcovr >= 999:
                continue
            inj = ((players.get(str(x["id"])) or {}).get("injury_status")
                   or "")
            d = fcovr - ecr
            if abs(d) < 12:
                continue
            if inj in HURT:
                excluded += 1
                continue
            # 2026-12-11: post-deadline there is no buy-low or sell-high
            # left to execute — the divergence still matters (hold the
            # undervalued player; the overvalued one is drop-pool
            # discounted), so relabel the action, keep the signal.
            if deadline_passed:
                lbl = ("ECR HIGHER (calc undervalues: hold)"
                       if d >= 12 else
                       "CALC HIGHER (calc overvalues: drop-pool discount "
                       "applies; no sell — deadline passed)")
            else:
                lbl = ("ECR HIGHER (calc undervalues: hold / buy-low window)"
                       if d >= 12 else
                       "CALC HIGHER (sell-high candidate)")
            # 2026-11-07: divergence lines carry the same [!STATUS]
            # tag as the radar / roster lines. The veto above already
            # excludes Out/IR/Doubtful/Suspended, so a tag here can
            # only be Questionable — but a sell-high line on a player
            # who may not play reads very differently untagged.
            divs.append((abs(d),
                         f"  {x['name']}{injury_tag(inj)}: ECR {ecr} "
                         f"vs FC #{fcovr} -> {lbl}"))
    lines = [ln for _, ln in sorted(divs, reverse=True)[:10]]
    return lines, excluded


def divergence_adjusted_value(sid, fp, fval, players, rank_value):
    """ECR-implied FantasyCalc value for drop-pool ordering (2026-11-18).

    A bench player flagged CALC HIGHER in the divergence section carries
    a stale-high FantasyCalc number: FantasyCalc reprices injury/role
    news slower than FantasyPros ECR. The raw value then shields him in
    the waiver drop pool — the pool drops the cheapest bench player, so
    the inflated player is never the drop while a healthy, cheaper
    player is offered instead (the Nov 17 WW case: Drake Maye 2158, out
    indefinitely with a fractured ankle but no Sleeper designation yet,
    while healthy Patrick Mahomes 2150 was the suggested drop).
    The adjustment is the FantasyCalc value of the player at the
    ECR-implied overall rank — the same two feeds the divergence section
    already compares, so no new signal is invented and the discount
    scales with the divergence: a 12-spot gap discounts a little, a
    110-spot gap (Daniel Jones, Nov 18) discounts a lot. Same gate as
    the divergence section: |FC rank - ECR rank| >= 12, CALC HIGHER
    direction only (FC rank better than ECR), and the HURT veto — an
    Out/IR/Doubtful/Suspended player's divergence is a repricing
    artifact, not a signal (#28). Returns the adjusted value, or None
    when no adjustment applies (never more than the raw value).
    rank_value: {overallRank: value} built from fval; the nearest
    available rank stands in when no player sits exactly at the ECR
    rank. K/DEF have no FC value and no ECR in fp, so they adjust to
    nothing."""
    ecr = (fp.get(sid) or (None, None, None))[1]
    fcovr = (fval.get(sid) or (0, 999, 999, 0, False))[2]
    if not ecr or fcovr is None or fcovr >= 999:
        return None
    if fcovr - ecr > -12:  # not CALC HIGHER by >= 12 spots
        return None
    inj = ((players.get(str(sid)) or {}).get("injury_status")) or ""
    if inj in HURT:
        return None
    if not rank_value:
        return None
    raw = (fval.get(sid) or (0,))[0] or 0
    nearest = min(rank_value, key=lambda r: abs(r - ecr))
    adj = rank_value[nearest]
    if adj >= raw:
        return None
    return adj


def swappable_pool(bypos, eff_slots, cutoff, lineup):
    """1-for-1 candidate pool (2026-12-05): surplus + projected starters.

    tradable() alone is surplus-only, so starter-for-starter deals were
    invisible on both sides — the Dec 1 Henry deals (Henry/Jeanty/Shakir
    for Javonte/Moore/Hutchinson) sent and received projected starters,
    and the Dec 4 Moore -> Hampton shape is the same class. The
    lineup-delta and partner-fit gates still decide every row; the pool
    only decides what gets priced.

    Returns [(player, thins, hole)] in stable order — surplus first (the
    old tradable order and flags, untouched), then projected starters in
    lineup order, no duplicates. thins: sending leaves zero startable
    depth beyond the effective slots at the position. hole: sending
    leaves fewer startable players than effective slots — the send
    creates a hole the persona must price (tagged on the row, never a
    veto). Only the lineup's ids/positions are read, so a discounted
    lineup may be passed; the returned entries are always the raw bypos
    dicts, so displayed values and fairness gaps stay on raw FantasyCalc
    numbers. K/DEF never enter (not in eff_slots).
    """
    raw = {}
    for _lst in bypos.values():
        for _x in _lst:
            raw[_x["id"]] = _x
    out, seen = [], set()
    for _p in eff_slots:
        _pls = [x for x in bypos.get(_p, []) if x["prank"] <= cutoff[_p]]
        for _i, _x in enumerate(_pls[eff_slots[_p]:]):
            out.append((_x, _i == 0, False))
            seen.add(_x["id"])
    for _x in lineup or []:
        if _x["id"] in seen or _x["id"] not in raw:
            continue
        _p = raw[_x["id"]].get("pos") or _x.get("pos")
        if _p not in eff_slots:
            continue
        _n = sum(1 for _y in bypos.get(_p, [])
                 if _y["prank"] <= cutoff[_p])
        out.append((raw[_x["id"]], _n - 1 <= eff_slots[_p],
                    _n - 1 < eff_slots[_p]))
        seen.add(_x["id"])
    return out


def swap_delta(mine, theirs, me_bypos, dval_for, lineup_ids_fn,
               my_lineup_dval, my_lineup, my_lineup_ids, fp, inj_of=None):
    """Lineup-points delta of the 1-for-1 swap for you: who starts, who sits.

    E2: swaps are ranked by this delta, not by the FantasyCalc value gap —
    equal calc value that can't crack your projected starting lineup buys
    zero lineup gain. Values are injury-discounted (E5/ADV-FF-10); a swap
    that would push a bye week to 4+ projected starters is vetoed, 3
    starters take a 20% penalty (completes E1/ADV-FF-15).

    me_bypos: your {pos: [player dicts]}; dval_for: discounted value fn;
    lineup_ids_fn: projected-lineup fn; my_lineup_dval: current lineup
    total; my_lineup/my_lineup_ids: current lineup — caller contract (#21):
    the discounted lineup the my_lineup_dval baseline was computed from, so
    the delta number and the sits/starts text share one basis; fp: {sid:
    (bye, ecr, ...)} for the bye-cluster veto. inj_of: optional
    sid -> Sleeper injury designation ("" when healthy/unknown); when
    given, the starts/sits names carry [!STATUS] (2026-12-04 mirror of
    the 2026-11-03 swap-row tag — the row's sent/incoming names were
    tagged but the "X starts, Y sits" names were bare, so the Dec 4
    board read "Antonio Williams starts, Mac Jones sits" while Williams
    is Out for multiple weeks and Jones is Questionable). Returns (delta,
    sits, starts, bye_veto).
    #27: sits names only players Wesley still rosters who were starting and
    are now benched — the sent player is excluded (he's gone, not benched).
    """
    new_bypos = {p: [dict(x, val=dval_for(x)) for x in lst
                     if x["id"] != mine["id"]]
                 for p, lst in me_bypos.items()}
    new_bypos.setdefault(theirs["pos"], []).append(
        dict(theirs, val=dval_for(theirs)))
    new_lineup = lineup_ids_fn(new_bypos)
    new_ids = {x["id"] for x in new_lineup}
    delta = sum(x["val"] for x in new_lineup) - my_lineup_dval
    bye_veto = False
    tb = fp.get(theirs["id"], (None, None, None))[0]
    if tb:
        others = sum(1 for x in new_lineup if x["id"] != theirs["id"]
                     and fp.get(x["id"], (None, None, None))[0] == tb)
        if others >= 3:
            bye_veto = True  # would push the bye week to 4+ starters
        elif others == 2:
            delta -= 0.20 * dval_for(theirs)  # 3-starter cluster penalty
    sits = [x["name"] + (injury_tag(inj_of(x["id"])) if inj_of else "")
            for x in my_lineup  # #27: the sent player is gone,
            if x["id"] not in new_ids and x["id"] != mine["id"]]
    starts = [x["name"] + (injury_tag(inj_of(x["id"])) if inj_of else "")
              for x in new_lineup
              if x["id"] not in my_lineup_ids]
    return delta, sits, starts, bye_veto


def swap_delta_2for1_partner(pa, pb, theirs, partner_bypos, dval_for,
                             lineup_ids_fn, partner_lineup_dval,
                             partner_lineup, partner_lineup_ids, fp):
    """Partner-side lineup-points delta of a 2-for-1: they send `theirs`
    (one elite) and receive `pa` + `pb`.

    The 2026-11-14 extension of the 1-for-1 partner-fit mirror
    (2026-11-13) to the E3 section: the old gate was the coarse
    need_score flag (both pieces must be a position they need). Thin is
    not fit — and a package headlined by an IR player (the Nov 13 WW
    board's five rows all sent Puka Nacua [!IR] for Gibbs/Allen/Bowers/
    McCaffrey) reads as a huge gain for Wesley while the partner loses
    an elite for a player who scores zero until Week 15. The gate is
    now the partner's own delta on the same injury-discounted, G5
    playoff-weighted basis, so a discounted piece counts at its
    discounted value for them too. Returns (delta, sits, starts,
    bye_veto) like swap_delta; bye_veto is always False partner-side —
    the 20% 3-starter penalty is applied per incoming piece whose bye
    clusters with 2+ other starters, and their bye week is their
    problem, not a reason to hide the row.
    """
    gone = {theirs["id"]}
    new_bypos = {p: [dict(x, val=dval_for(x)) for x in lst
                     if x["id"] not in gone]
                 for p, lst in partner_bypos.items()}
    for piece in (pa, pb):
        new_bypos.setdefault(piece["pos"], []).append(
            dict(piece, val=dval_for(piece)))
    new_lineup = lineup_ids_fn(new_bypos)
    new_ids = {x["id"] for x in new_lineup}
    delta = sum(x["val"] for x in new_lineup) - partner_lineup_dval
    for piece in (pa, pb):
        tb = fp.get(piece["id"], (None, None, None))[0]
        if not tb:
            continue
        others = sum(1 for x in new_lineup if x["id"] != piece["id"]
                     and fp.get(x["id"], (None, None, None))[0] == tb)
        if others >= 2:
            delta -= 0.20 * dval_for(piece)  # 3+-starter cluster penalty
    sits = [x["name"] for x in partner_lineup
            if x["id"] not in new_ids and x["id"] != theirs["id"]]
    starts = [x["name"] for x in new_lineup
              if x["id"] not in partner_lineup_ids]
    return delta, sits, starts, False


def playoff_snapshot_lines(league_name, path=None):
    """Printed lines for the G4/G7 board section from the weekly snapshot.

    Parses the playoff-odds.md snapshot the G4 weekly job writes:
    Wesley's playoff-probability + posture line, his PF/G + playoff% +
    expected-wins row, and his schedule-luck row (actual vs expected
    wins). Raises FileNotFoundError when the snapshot is missing or
    stale (>72h) — the board catches it and prints the degraded stub.
    """
    path = path or os.path.join(fi.GOAL_DIR, "hidden_files",
                                "playoff-odds.md")
    if (time.time() - os.stat(path).st_mtime) / 3600 > 72:
        raise FileNotFoundError("stale snapshot")
    txt = open(path).read().splitlines()
    lines, _in, _shown = [], False, 0
    for ln in txt:
        if ln.startswith("## "):
            _in = (league_name in ln)
            continue
        if _in and ("Wesley playoff probability" in ln
                    or "<-- YOU" in ln):
            lines.append("  " + ln.replace(" <-- YOU", ""))
            _shown += 1
    if not _shown:
        lines.append("  (snapshot has no section for this league yet)")
    return lines


def wesley_playoff_posture(league_name, path=None):
    """(E12) (prob_pct:int|None, posture:str|None) for Wesley from the G4
    playoff-odds.md snapshot the Tuesday job writes. Raises
    FileNotFoundError when the snapshot is missing or stale (>72h) — the
    board catches it and degrades to the weeks-left countdown alone.
    Posture comes from fi.posture_for: CONTENDER / BUBBLE / LONGSHOT."""
    path = path or os.path.join(fi.GOAL_DIR, "hidden_files",
                                "playoff-odds.md")
    if (time.time() - os.stat(path).st_mtime) / 3600 > 72:
        raise FileNotFoundError("stale snapshot")
    in_league = False
    for ln in open(path).read().splitlines():
        if ln.startswith("## "):
            in_league = (league_name in ln)
            continue
        if in_league and "Wesley playoff probability" in ln:
            m = re.search(r"(\d+)%\s*[—–-]\s*(.+)$", ln)
            if m:
                return int(m.group(1)), m.group(2).strip()
            return None, None
    return None, None
def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "trade-board/1.0"})
    return json.load(urllib.request.urlopen(req, timeout=30))

def norm_name(n):
    n = (n or "").lower().replace(".", "").replace("'", "").replace("-", " ")
    n = re.sub(r"\s+(jr|sr|ii|iii|iv|v)$", "", n)
    return re.sub(r"\s+", " ", n).strip()

def fp_collision_key(p):
    """Sort key for the FantasyPros name-join on shared names.

    Team first, then active, then search_rank: a player with an NFL
    team is the one FantasyPros ranks, so he must win over a teamless
    legacy entry even when the legacy entry is active with a better
    search_rank. The old key (active, search_rank) got this wrong live:
    "josh johnson" resolved to 8222 (teamless WR, search_rank 446) over
    260 (ARI QB, search_rank 544) — the real QB's ECR/bye/tier silently
    attached to a player who never appears on any board surface, so the
    QB carried no FP signal at all (2026-11-21 Josh Johnson lesson;
    9 collisions in the live DB resolve to a teamless winner this way).
    """
    return (0 if p.get("team") else 1,
            0 if p.get("active") else 1,
            p.get("search_rank") or 9999999)


def get_fp_ecr(players, ppr):
    """FantasyPros rest-of-season ECR + bye weeks.

    Scraped from FantasyPros' actual rest-of-season ranking pages
    (embeds `var ecrData`; no auth). The old cheatsheet URLs
    (`{ppr|half}-ppr-cheatsheets.php`) 302 into the PRESEASON draft
    cheatsheet, which looks identical structurally but carries
    `ranking_type_name: "draft"` — labeling it "rest-of-season" made
    every buy-low/sell-high verdict stale by construction (#24).
    A page whose `ranking_type_name` is not "ros" is REJECTED here so
    August draft ranks can never flow into the divergence section;
    the caller degrades honestly to "unavailable this run".
    Returns (fp, fp_updated): fp maps sleeper_id -> (bye_week, ecr_rank,
    tier); fp_updated is the feed's `last_updated` stamp (the ROS pages
    leave `week` unset at 0, so last_updated is the freshness signal).
    Raises on fetch/parse failure; caller falls back to empty.
    """
    url = (f"https://www.fantasypros.com/nfl/rankings/"
           + ("ros-ppr-overall.php" if ppr >= 1.0
              else "ros-half-point-ppr-overall.php"))
    req = urllib.request.Request(url, headers={
        "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/126.0 Safari/537.36")})
    html = urllib.request.urlopen(req, timeout=30).read().decode(
        "utf-8", "replace")
    m = re.search(r"var ecrData = (\{.*?\});\s*\n", html, re.S)
    d = json.loads(m.group(1))
    if d.get("ranking_type_name") != "ros":
        raise ValueError(
            f"FantasyPros served a non-ROS page at {url} "
            f"(ranking_type_name={d.get('ranking_type_name')!r}, "
            f"type={d.get('type')!r}) — refusing to label it ROS ECR")
    name2sid = {}
    for pid, p in players.items():
        if isinstance(p, dict) and p.get("full_name"):
            k = norm_name(p["full_name"])
            cur = name2sid.get(k)
            if cur is None or fp_collision_key(p) < fp_collision_key(players[cur]):
                name2sid[k] = str(pid)
    fp = {}
    for pl in d.get("players") or []:
        sid = name2sid.get(norm_name(pl.get("player_name")))
        if not sid:
            continue
        try:
            bye = int(pl.get("player_bye_week") or 0) or None
        except (TypeError, ValueError):
            bye = None
        fp[sid] = (bye, pl.get("rank_ecr"), pl.get("tier"))
    return fp, d.get("last_updated")

def get_fp_kdef(players):
    """FantasyPros rest-of-season ECR ranks for K and DST (#20).

    FantasyCalc publishes no value feed for K/DEF, so the waiver engine
    prices them by FantasyPros ROS rank instead of the value gate.
    Scraped from ros-k.php and ros-dst.php (same `var ecrData` embed as
    the overall page; `ranking_type_name` must be "ros" or the feed is
    rejected, same as #24). Sleeper stores DEFs with full_name=None and
    the team abbrev as the player_id, so they are joined on
    "first_name last_name" (e.g. "Houston Texans"). Returns
    {sleeper_id: (ecr_rank, bye_week)} — the same pages carry
    `player_bye_week` (#30), which the bye-week forced-replacement path
    reads; bye_week is None when the page doesn't carry one (a few
    kickers). Raises on fetch/parse failure; the caller
    degrades to {} and the K/DEF waiver branch keeps only the
    forced-replacement path.
    """
    _ua = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
           "AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/126.0 Safari/537.36")
    name2sid = {}
    for pid, p in players.items():
        if not isinstance(p, dict) or p.get("position") not in ("K", "DEF"):
            continue
        nm = (p.get("full_name")
              or f"{p.get('first_name') or ''} {p.get('last_name') or ''}"
              .strip())
        if not nm:
            continue
        k = norm_name(nm)
        cur = name2sid.get(k)
        if cur is None or fp_collision_key(p) < fp_collision_key(players[cur]):
            name2sid[k] = str(pid)
    out = {}
    for slug in ("ros-k.php", "ros-dst.php"):
        url = f"https://www.fantasypros.com/nfl/rankings/{slug}"
        req = urllib.request.Request(url, headers={"User-Agent": _ua})
        html = urllib.request.urlopen(req, timeout=30).read().decode(
            "utf-8", "replace")
        m = re.search(r"var ecrData = (\{.*?\});\s*\n", html, re.S)
        d = json.loads(m.group(1))
        if d.get("ranking_type_name") != "ros":
            raise ValueError(
                f"FantasyPros served a non-ROS page at {url} "
                f"(ranking_type_name={d.get('ranking_type_name')!r}) — "
                "refusing to rank K/DEF off it")
        for pl in d.get("players") or []:
            sid = name2sid.get(norm_name(pl.get("player_name")))
            if sid and pl.get("rank_ecr"):
                try:
                    bye = int(pl.get("player_bye_week") or 0) or None
                except (TypeError, ValueError):
                    bye = None
                out[sid] = (pl["rank_ecr"], bye)
    return out

# K/DEF streaming gates (#20): only suggest a swap for a genuinely good
# unit (FP ROS rank <= KDEF_STREAM_TOP) that is decisively better than
# his current one (KDEF_RANK_GAP spots or more). Mirrors the 1.4x churn
# spirit — no rank-25-vs-rank-33 churn on a 14-team wire.
KDEF_STREAM_TOP = 12
KDEF_RANK_GAP = 8

def kdef_upgrade_suggests(fa_rank, cur_rank):
    """#20: decisive top-12 upgrade gate for K/DEF waiver suggestions.
    Ranks are FantasyPros ROS within-position ranks (lower is better);
    missing ranks on either side mean no suggestion."""
    return bool(fa_rank and cur_rank
                and fa_rank <= KDEF_STREAM_TOP
                and fa_rank + KDEF_RANK_GAP <= cur_rank)


def kdef_bye_replacement(fa_list, nfl_week, kdef_fp, kdef_byes):
    """#30: forced-replacement pick when your K/DEF is on bye this week.

    fa_list: [(value, name, inj, sid)] free agents at the position.
    Returns the best healthy FA who is NOT on bye this week, ranked by
    FantasyPros ROS rank (lowest first; unranked sort last, fa_list
    order kept). None when every healthy FA is also on bye (or none
    healthy) — the roster [ON BYE] tag still warns, but no swap is
    named, because a bye-week FA scores zero too."""
    cands = [t for t in fa_list
             if t[2] not in HURT and kdef_byes.get(t[3]) != nfl_week]
    if not cands:
        return None

    def _rank(t):
        return kdef_fp.get(t[3], (None, None))[0]

    return min(cands, key=lambda t: (_rank(t) is None, _rank(t) or 0))


def kdef_empty_slot_pick(fa_list, claims, nfl_week, kdef_fp, kdef_byes):
    """Forced pick when NO K/DEF is rostered at all (2026-12-08).

    The K/DEF waiver branch required a current unit (`if mine and
    _hfa`), so an empty slot — Wesley dropped Brandon McManus Dec 7 to
    free a waiver slot and had no kicker at all — produced no
    suggestion and no warning: a guaranteed zero that read as silence.
    An empty slot is the limiting case of the hurt (#20) and bye
    (#30) forced replacements, so the pick is the same shape: best
    healthy FA who is not on bye this week, any rank. Unlike the bye
    branch, a claim-pending top pick falls through to the next FA
    (the slot still scores zero while the claim pends). Returns
    (pick_or_None, n_claimed_skipped) — the count of claim-pending
    healthy non-bye FAs ranked ahead of the pick (all of them when
    there is no pick), mirroring pick_waiver_candidate's counting, so
    the claim-pending skip note stays truthful on a fall-through."""
    claims = claims or ()
    avail = [t for t in (fa_list or []) if t[3] not in claims]
    pick = kdef_bye_replacement(avail, nfl_week, kdef_fp, kdef_byes)

    def _rank(t):
        r = kdef_fp.get(t[3], (None, None))[0]
        return (r is None, r or 0)

    skipped = [t for t in (fa_list or [])
               if t[3] in claims and t[2] not in HURT
               and kdef_byes.get(t[3]) != nfl_week
               and (pick is None or _rank(t) < _rank(pick))]
    return pick, len(skipped)


def kdef_keeper(units, kdef_fp):
    """Best-ranked K/DEF unit on the roster (the keeper) — 2026-11-16.

    FantasyPros ROS rank, lowest first; unranked sorts last, then list
    order — the same stable fallback duplicate_kdef_drops() uses.
    K/DEF carry no FantasyCalc value, so sorting by val is a no-op and
    roster order would decide: the waiver suggestion branch compared
    the top FA against whichever unit happened to be listed first, so a
    bench unit could stand in for the keeper — an FA worse than the
    keeper could pass the upgrade gate (and churn a waiver slot for a
    bench cover that never starts), and a hurt/on-bye bench unit could
    trigger a forced replacement the healthy keeper never needed.
    Returns the unit dict, or None when units is empty.
    """
    units = list(units or [])
    if not units:
        return None

    def _sid(u):
        return str(u.get("sid") or u.get("id") or "")

    def _rank(u):
        r = (kdef_fp.get(_sid(u), (None, None)) or (None, None))[0]
        return (r is None, r if r is not None else 0)

    return min(units, key=_rank)


def kdef_cover(units, cur_id, players, kdef_byes, nfl_week):
    """Rostered cover for a hurt/on-bye K/DEF keeper (2026-12-09).

    The forced-replacement branches (#20 hurt, #30 bye) priced only
    the keeper: the Dec 8 weekend-warriors board read "ADD Ka'imi
    Fairbairn (K) / DROP Brandon Aubrey (K) — your K is on bye W14
    (scores zero)" while Tyler Bass (FP-ROS #7, bye already passed)
    was rostered precisely to cover Aubrey's bye — the slot was never
    scoring zero, and the move would have dropped the #3 ROS kicker
    (Wesley's set-and-forget) for a one-week fill he already owned.
    duplicate_kdef_drops() already knew the duplicate is the cover
    when the keeper is hurt/on bye; the suggestion branch did not.
    Returns the first other unit that can actually start this week
    (not HURT, not on bye; Questionable is playable), or None.
    """
    for u in units or []:
        uid = str(u.get("sid") or u.get("id") or "")
        if not uid or uid == str(cur_id):
            continue
        inj = ((players.get(uid, {}) or {}).get("injury_status") or "")
        if inj in HURT or kdef_byes.get(uid) == nfl_week:
            continue
        return u
    return None


def pick_waiver_candidate(cands, claims, usage, key_of, nfl_week):
    """First waiver ADD candidate at a position that passes every veto.

    cands: fa_by_pos[pos] in value order (desc). The old suggestion loop
    priced only [0] and skipped the whole position when the top FA was
    hurt, snap-collapsed, or claim-pending — hiding the #2 (2026-12-02:
    WR A.J. Brown IR blocked Brandon Aiyuk 249, +249/30d, healthy).
    The K/DEF branch already picks the top healthy FA; this is the same
    shape for QB/RB/WR/TE. key_of maps a Sleeper id to its usage key
    (the board passes nkey_of_pid — exact-nkey lookup only, so an
    LA/LAR-style team mismatch fails open with no veto rather than
    attaching another team's snaps). Returns (candidate, n_cliff,
    n_claimed) — the veto counts feed the skip notes — or (None,
    n_cliff, n_claimed) when every candidate is blocked. Value <= 0
    never qualifies; HURT skips are silent, like the old veto (only
    cliff/claim skips are counted, for the notes).
    """
    n_cliff = 0
    n_claimed = 0
    for v, n, inj, pid_s in cands or []:
        if v <= 0 or inj in HURT:
            continue  # never suggest adding an injured player
        u = usage.get(key_of(pid_s)) if usage else None
        if u and fi.snap_cliff(u, nfl_week):
            # 2026-12-01 snap-cliff avoid (Dobbins lesson): a top FA
            # whose last-game snap share collapsed after a real role is
            # a stale-value trap — the value feed hasn't repriced the
            # lost job. Same shape as the HURT veto; the player still
            # shows on the top-FA lines, just never as a suggested ADD.
            n_cliff += 1
            continue
        if pid_s in claims:
            # pending-claim registry (Oct 13-16 Chase lesson): he
            # already filed for this player — never re-recommend the ADD.
            n_claimed += 1
            continue
        return (v, n, inj, pid_s), n_cliff, n_claimed
    return None, n_cliff, n_claimed


def duplicate_kdef_drops(units, kdef_fp, players, kdef_byes, nfl_week,
                         lineup_ids=None):
    """Duplicate K/DEF units that are safe to name as drops for a
    non-K/DEF waiver ADD (2026-11-15).

    The waiver drop pool is built from the QB/RB/WR/TE bench only, and the
    G8 clog audit never names an unpriced player as a drop — so a second
    kicker (or second defense) was unnameable in both surfaces even when
    it was the cheapest, most droppable spot on the roster. Live case:
    Wesley carries Eddy Pineiro (FP-ROS #7, starting) and Chase
    McLaughlin (FP-ROS #9, bench, on bye W10) in snapusa; the Nov 14
    ADD Daniels / DROP McLaughlin call had to be hand-derived because
    the engine could not name McLaughlin anywhere.

    units: my roster's units at ONE position (K or DEF), bypos entries
    with "id" (starters included — the keeper is picked from all of
    them). Keeper = best FantasyPros ROS rank (None rank sorts last,
    then list order — the same stable fallback the K/DEF branch uses).
    A duplicate is droppable only when the keeper is healthy and not on
    bye this week: otherwise the duplicate is the cover, not dead
    weight. Starters are never returned — a drop is always a bench
    player. Returns [sid, ...] of droppable duplicates; [] when fewer
    than 2 units, or when the keeper is hurt/on bye.
    """
    units = list(units or [])
    if len(units) < 2:
        return []
    lineup = {str(x) for x in (lineup_ids or [])}

    def _sid(u):
        return str(u.get("sid") or u.get("id") or "")

    keeper = kdef_keeper(units, kdef_fp)
    kid = _sid(keeper)
    kinj = ((players.get(kid, {}) or {}).get("injury_status") or "")
    if kinj in HURT or kdef_byes.get(kid) == nfl_week:
        return []  # duplicate is the cover this week, not dead weight
    return [_sid(u) for u in units
            if _sid(u) and _sid(u) != kid and _sid(u) not in lineup]


def on_bye_this_week_tag(bye_week, nfl_week):
    """Suggested-move / trade-proposal tag when the ADD is on bye this
    week (2026-10-26 waiver moves, 2026-11-02 swap rows).

    A bye-week ADD scores zero this week. Tag only, never a veto: the
    player can still be the right claim / trade target for rest-of-season
    value — but a Monday claim for a player who can't start Sunday, or a
    trade for a player who can't start this week, must say so on the
    actionable line. The WAIVER WIRE top-FA lines already show [bye N]
    via _btag; the suggested-move lines did not, so the line Wesley
    acts on hid the one fact that changes the claim decision, and the
    same gap held on CANDIDATE SWAPS / 2-FOR-1 rows (a bare [bye N]
    needs the reader to know the current week). The K/DEF mirror of #30:
    #30 picks a non-bye replacement when HIS unit is on bye; this tags
    the case where the RECOMMENDED unit is on bye."""
    try:
        if bye_week is not None and nfl_week is not None \
                and int(bye_week) == int(nfl_week):
            return f" [ON BYE W{int(nfl_week)} — scores zero this week]"
    except (TypeError, ValueError):
        pass
    return ""


def bye_tag(bye_week, nfl_week, stack_count=0):
    """Actionable bye tag for roster / top-FA / proposal lines
    (2026-12-10).

    Only a current or future bye can change a decision. The old _btag
    printed every bye forever: in NFL Week 14 the snapusa roster read
    Gibbs [bye 6] [BYE-STACK W6], Mariota [bye 7] [BYE-STACK W7] etc.
    — a wall of dead warnings — while Dak Prescott and Javonte
    Williams, actually on bye THIS week, carried only a bare [bye 14]
    (the explicit [ON BYE] tag existed only for roster K/DEF, waiver
    ADDs, and incoming swap players). A reader scanning for who scores
    zero Sunday had to filter past noise and do the week arithmetic
    himself. Now: a past bye renders nothing; a current bye renders
    [bye N] plus the explicit scores-zero tag; a future bye renders
    [bye N]. [BYE-STACK WN] (2+ of Wesley's players share the week)
    rides along only on current/future byes. Unknown current week
    degrades to the old bare tag — never hide a bye we cannot date."""
    try:
        b = int(bye_week)
    except (TypeError, ValueError):
        return ""
    if not b:
        return ""
    try:
        wk = int(nfl_week) if nfl_week is not None else None
    except (TypeError, ValueError):
        wk = None
    if wk is not None and b < wk:
        return ""
    stack = (" [BYE-STACK W%d]" % b) if (stack_count or 0) >= 2 else ""
    on_bye = on_bye_this_week_tag(b, wk)
    return f"[bye {b}]{stack}{on_bye}"


def injury_tag(inj):
    """[!STATUS] tag for a Sleeper injury designation (2026-11-03).

    Trade-proposal rows printed clean names even for an injured player:
    the top 2026-11-03 snapusa row offered Michael Wilson (Questionable)
    and row 3 offered Carnell Tate (Questionable) with no indication,
    while top-FA and trending lines already carry [!STATUS]. Tag only,
    never a veto: Questionable is playable, and Out/IR/Doubtful/Suspended
    are already E5-discounted in the lineup delta — the tag names why
    the delta moved, and flags the game-time risk on the player the row
    says 'starts'. Mirrored 2026-11-04 onto YOUR ROSTER lines (all six
    positions) and HOLE-CREATING lines — the same clean-name gap on
    the at-a-glance view and the hole-pricing surface, which the
    persona reads before any proposal row. Mirrored 2026-11-06 onto
    the G1 usage-gap radar lines (HOLD/SHOP/TARGET/WIRE): the G1 veto
    already excludes Out/IR/Doubtful/Suspended, so a tag there can
    only be Questionable — but a buy-the-usage line on a player who
    may not play reads very differently untagged. Mirrored 2026-11-07
    onto the G8 clog-audit lines (incl. DROP CANDIDATES) and the
    value-divergence lines: the last two bare-name surfaces — a
    Questionable bench player reads as droppable/sellable either way,
    but the tag names the game-time risk on the line Wesley acts on."""
    return f"[!{inj}]" if inj else ""


def proposals_suppressed(nfl_week, trade_dl):
    """Post-deadline trade-proposal gate (ADV-FF-14 boundary, 2026-10-30).

    Same boundary as the season-clock posture: Sleeper trade_deadline=N
    means trades are legal THROUGH NFL Week N, so proposals stop when the
    state week rolls to N+1. The posture line already said 'DEADLINE
    PASSED: waivers only' while the CANDIDATE SWAPS and 2-FOR-1 sections
    kept printing deals — a trap recommendation the Tuesday worker could
    surface after Week 11. The gate suppresses the proposal sections
    (headers stay, with a suppression note, so the Tuesday parser's
    header expectations never break); history, refusal, and waiver
    sections are untouched. 2026-12-11: the same gate now also
    suppresses HOLE-CREATING OPTIONS and G1 TARGET lines and relabels
    G1 SHOP / divergence sell-high lines — the last trade-framed
    surfaces still printing after both deadlines passed."""
    try:
        return int(nfl_week) > int(trade_dl)
    except (TypeError, ValueError):
        return False


def this_week_lineup_ids(bypos, eff_slots, flex_slots, bye_of, inj_of,
                         nfl_week):
    """This week's starting lineup, by FantasyCalc redraft value.

    Same slot-fill as the projected (ROS) lineup in main()'s
    lineup_ids() — base slots first, then flex with the best remaining
    RB/WR/TE — but only over players eligible to score THIS week: not
    flagged Out/IR/Doubtful/Suspended and not on bye this week
    (FantasyPros bye). Questionable is eligible — playable, and the
    roster/radar lines already carry [!Questionable] for it.

    bypos: {pos: [{id, name, pos, val, ...}]}; eff_slots: {pos: n};
    flex_slots: int; bye_of: sid -> bye week (None when unknown — the
    player is eligible, so a missing FantasyPros feed degrades to the
    injury filter only); inj_of: sid -> Sleeper injury designation
    ("" when healthy). Returns the starter dicts in slot-fill order.
    The 2026-12-01 Ty Johnson case: a ROS bench player can still be
    this week's starter when a ROS starter is on bye or hurt, and the
    old drop pool named him as a waiver DROP — costing a starting slot
    this week for a ROS upgrade. The call site protects this week's
    starters from the drop pool (and the G8 DROP CANDIDATES)."""
    eligible = {}
    for pos, lst in (bypos or {}).items():
        if pos not in eff_slots:
            continue
        eligible[pos] = [x for x in (lst or [])
                         if (inj_of(str(x["id"])) or "") not in HURT
                         and bye_of(str(x["id"])) != nfl_week]
    used, starters = set(), []
    for pos in ("QB", "RB", "WR", "TE"):
        for x in sorted(eligible.get(pos, []),
                        key=lambda x: -x["val"])[:eff_slots[pos]]:
            used.add(x["id"])
            starters.append(x)
    pool = [x for pos in ("RB", "WR", "TE") for x in eligible.get(pos, [])
            if x["id"] not in used]
    pool.sort(key=lambda x: -x["val"])
    return starters + pool[:flex_slots]


# Insurance cover (2026-12-17 mirror of wire_board rule 8, Pacheco/Gibbs
# lesson): the Dec 16 wire fix protected Pacheco there, but this board
# still named him the lone G8 DROP CANDIDATE on Dec 17 while Gibbs was
# [!Questionable] — G6's handcuff map reads depth_chart_order (Vaki
# depth 1, Pacheco rank 3, both garbage), ahead-out only fires on HURT
# starters, and the last-game role shield needs >= 2 games in the
# nflverse usage row (Pacheco's DET row has 1). Same definition as the
# wire board, adapted to this board's data: a bench player who is the
# same-team/same-position cover for an injured projected starter ahead
# of him (search_rank, never depth order) and actually absorbed the
# role in his last game is not a drop. A Questionable starter who
# played a full role in the same-or-later week than the backup's
# absorbed game has his job back (Singletary freshness gate) — no
# insurance. Cold backup, hurt backup, other-team starter, and stale
# absorbed games earn nothing; missing usage degrades to no insurance,
# never an invented role.
INSURANCE_STATUSES = ("Questionable", "Doubtful", "Out", "IR")
INSURANCE_MIN_TOUCHES = 4     # absorbed role: last-game carries+targets
INSURANCE_MIN_SNAP = 0.40     # ...or snap share (the QB path: usage
                              # touches exclude pass attempts)
INSURANCE_MAX_WEEKS_AGO = 2   # absorbed game must be this recent
INSURANCE_STALE_TOUCHES = 6   # Q starter's full-role floor (wire gate)
INSURANCE_STALE_SNAP = 0.40   # ...and snap-share floor (2026-12-25)
INSURANCE_STALE_SNAP_FULL = 0.65  # snap share that alone is a full role


def stale_q_full_role(touches, snap,
                      touch_threshold=INSURANCE_STALE_TOUCHES):
    """Did a Questionable starter play a FULL role last game?

    Touches AND snaps (2026-12-25, Barkley/Bigsby lesson): the old
    touches-OR-snaps test read Barkley's 13 touches on 32% snaps W15
    (limited/exited, then practice DNPs) as job-back, so Bigsby
    stayed unflagged the morning he started a semi. A limited return
    piles up touches on a snap count — full role needs both, unless
    snap share alone is decisive (>= 65%: a WR/QB on the field all
    game with few touches still has his job). Missing snap data
    (None/0) falls back to touches alone, never invented. Shared by
    insurance_cover, contingent_bench, and wire_board's freshness
    gate so the three surfaces never disagree on stale."""
    touches = touches or 0
    if not snap:
        return touches >= touch_threshold
    if snap >= INSURANCE_STALE_SNAP_FULL:
        return True
    return (touches >= touch_threshold
            and snap >= INSURANCE_STALE_SNAP)


def insurance_cover(bench, lineup, players, last_role=None,
                    nfl_week=None):
    """{bench_sid: 'Starter Name [!Status]'} for insurance cover.

    bench/lineup: dicts with id + pos (main's ROS bench / projected
    lineup). players: Sleeper players DB. last_role: {sid: {'week',
    'touches', 'snap'}} from nflverse usage (snap as a fraction).
    Returns {} on empty/missing inputs — protection needs evidence."""
    out = {}
    last_role = last_role or {}
    for b in bench or []:
        pos = b.get("pos")
        if pos not in ("QB", "RB", "WR", "TE"):
            continue
        sid = str(b.get("id"))
        bp = players.get(sid) or {}
        team = bp.get("team")
        if not team or (bp.get("injury_status") or "") in HURT:
            continue
        role = last_role.get(sid) or {}
        week = role.get("week") or 0
        if nfl_week is not None and week < nfl_week - \
                INSURANCE_MAX_WEEKS_AGO:
            continue  # absorbed game too old (or no usage row at all)
        if (role.get("touches") or 0) < INSURANCE_MIN_TOUCHES and \
                (role.get("snap") or 0) < INSURANCE_MIN_SNAP:
            continue  # did not absorb the role
        my_rank = bp.get("search_rank") or 9999
        for s in lineup or []:
            if s.get("pos") != pos or str(s.get("id")) == sid:
                continue
            sp = players.get(str(s.get("id"))) or {}
            status = sp.get("injury_status") or ""
            if sp.get("team") != team or status not in \
                    INSURANCE_STATUSES:
                continue
            if (sp.get("search_rank") or 9999) >= my_rank:
                continue  # cover must sit behind the injured starter
            if status == "Questionable":
                srole = last_role.get(str(s.get("id"))) or {}
                if (srole.get("week") or 0) >= week and \
                        stale_q_full_role(srole.get("touches"),
                                          srole.get("snap")):
                    continue  # stale tag: starter played a full role
            out[sid] = f"{sp.get('full_name')} [!{status}]"
            break
    return out


# Contingent bench (2026-12-24 mirror of wire_board rule 8 contingent,
# Bigsby lesson — second board, same trap): the Dec 23 wire fix priced
# Bigsby as an option on Barkley [!Out], but this board still named
# him the bare DROP for every suggested move on Dec 24, clog contingent
# 0.0 untagged — FantasyCalc values him at 0, so he sorts as the
# cheapest drop on the roster the morning he could start a semi.
# Same absorbed-heir definition as insurance_cover, starter on
# ANOTHER roster (my own starter's heir is insurance, above): fresh
# injured starter ahead (search_rank, or depth_chart_order 1 — the
# wire beneficiary_detail "ahead" test), absorbed last game within
# 2 weeks, backup not hurt, stale-Q gate identical. Pricing differs
# from insurance: no slot of Wesley's strands, so a priced contingent
# stays droppable behind a xCONTINGENT_MULT raised bar (pool mult +
# clog contingent value) and a flag on every DROP surface — but a
# val<=0 contingent is unpriced, not droppable (the clog audit's own
# principle): x1.5 x 0 prices nothing, so main excludes him from the
# pool like insurance. Missing usage degrades to no contingent.
CONTINGENT_MULT = 1.5  # wire_board CONTINGENT_MULT — keep in sync


def contingent_bench(bench, my_ids, players, last_role=None,
                     nfl_week=None):
    """{bench_sid: 'Starter Name [!Status]'} for contingent bench.

    bench: dicts with id + pos. my_ids: Wesley's roster ids (the
    injured starter must NOT be his — that heir is insurance).
    players: Sleeper players DB. last_role: as insurance_cover.
    Returns {} on empty/missing inputs — protection needs evidence."""
    out = {}
    last_role = last_role or {}
    mine = {str(x) for x in (my_ids or set())}
    for b in bench or []:
        pos = b.get("pos")
        if pos not in ("QB", "RB", "WR", "TE"):
            continue
        sid = str(b.get("id"))
        bp = players.get(sid) or {}
        team = bp.get("team")
        if not team or (bp.get("injury_status") or "") in HURT:
            continue
        role = last_role.get(sid) or {}
        week = role.get("week") or 0
        if nfl_week is not None and week < nfl_week - \
                INSURANCE_MAX_WEEKS_AGO:
            continue  # absorbed game too old (or no usage row at all)
        if (role.get("touches") or 0) < INSURANCE_MIN_TOUCHES and \
                (role.get("snap") or 0) < INSURANCE_MIN_SNAP:
            continue  # did not absorb the role
        my_rank = bp.get("search_rank") or 9999
        best = None
        for oid, o in players.items():
            if str(oid) == sid or o.get("team") != team \
                    or o.get("position") != pos:
                continue
            status = o.get("injury_status") or ""
            if status not in INSURANCE_STATUSES:
                continue
            if o.get("depth_chart_order") != 1 and \
                    (o.get("search_rank") or 9999) >= my_rank:
                continue  # starter must sit ahead of the heir
            rank = o.get("search_rank") or 9999
            if best is None or rank < best[0]:
                best = (rank, str(oid), o, status)
        if best is None or best[1] in mine:
            continue  # no injured starter ahead, or he is mine
        _rank, starter_id, sp, status = best
        if status == "Questionable":
            srole = last_role.get(starter_id) or {}
            if (srole.get("week") or 0) >= week and \
                    stale_q_full_role(srole.get("touches"),
                                      srole.get("snap")):
                continue  # stale tag: starter played a full role
        out[sid] = f"{sp.get('full_name')} [!{status}]"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--league", required=True)
    ap.add_argument("--me", required=True)
    ap.add_argument("--players-cache",
                    default=os.path.expanduser("~/workspace/sleeper/players.json"))
    a = ap.parse_args()

    league = get(f"{SLEEPER}/league/{a.league}")
    rosters = get(f"{SLEEPER}/league/{a.league}/rosters")
    users = get(f"{SLEEPER}/league/{a.league}/users")
    players = json.load(open(a.players_cache))

    num_teams = len(rosters)
    rp = league.get("roster_positions") or []
    is_sf = "SUPER_FLEX" in rp
    _ss = league.get("scoring_settings") or {}
    _st = league.get("settings") or {}
    ppr = float(_ss["rec"] if "rec" in _ss else _st.get("rec", 1.0))
    num_qbs = 2 if is_sf else 1

    # FantasyCalc values matched to league settings
    fc = get(f"{FC}?isDynasty=false&numQbs={num_qbs}&numTeams={num_teams}&ppr={ppr}")
    fval = {}  # sleeper_id -> (value, positionRank, overallRank,
              # trend30Day, displayTrend)  # E7: FC's own "this move matters" flag
    for e in fc:
        p = e.get("player") or {}
        sid = str(p.get("sleeperId") or "")
        if sid:
            fval[sid] = (e.get("redraftValue") or e.get("value") or 0,
                         e.get("positionRank") or 999,
                         e.get("overallRank") or 999, e.get("trend30Day") or 0,
                         bool(e.get("displayTrend")))

    # FC value-delta vs the previous board run (2026-10-10: the Oct 9
    # Deebo lesson — FC reprices intraday on news, and the 30-day trend
    # can't see same-day moves). The baseline is keyed by FC settings so
    # the two leagues never cross-contaminate; it is saved AFTER the
    # delta read so this run becomes the next baseline. A degenerate
    # pull is refused by the save guard, never clobbering the baseline.
    _fc_settings_key = f"{num_qbs}qb-{num_teams}t-{ppr:g}ppr"
    _fc_now = {str(sid): v[0] for sid, v in fval.items()}
    _fc_deltas = fi.fc_value_deltas(_fc_settings_key, _fc_now)
    fi.save_fc_value_snapshot(_fc_settings_key, _fc_now)

    # --- season clock: current NFL week + trade deadline -> posture ---
    try:
        _nfl_state = get(f"{SLEEPER}/state/nfl") or {}
        nfl_week = int(_nfl_state.get("week") or 1)
        nfl_season = str(_nfl_state.get("season") or "2026")
    except Exception:
        nfl_week = 1
        nfl_season = "2026"
    trade_dl = (league.get("settings") or {}).get("trade_deadline") or 11
    ir_slots = (league.get("settings") or {}).get("reserve_slots") or 0  # E13
    # ADV-FF-14: one canonical boundary shared with fantasy-trade-deadline-stop.
    # Sleeper trade_deadline=N means trades are legal THROUGH NFL Week N;
    # the lock takes effect when the state week rolls to N+1. (Lock semantics
    # are a documented-community convention, not API-verified; if Sleeper
    # ever locks at the start of the deadline week, move the boundary to
    # `nfl_week >= trade_dl` and the stop job one week earlier.)
    trade_review_days = (league.get("settings") or {}).get(
        "trade_review_days", 0)
    deadline_passed = proposals_suppressed(nfl_week, trade_dl)
    if deadline_passed:
        posture = "DEADLINE PASSED: waivers only"
    elif nfl_week >= 9:
        posture = ("WIN NOW: maximize rest-of-season + playoff points; "
                   "pay up for certainty; label every deal RENTAL vs KEEPER")
    elif nfl_week >= 5:
        posture = ("BALANCED: fill real starting-lineup needs; start weighing "
                   "playoff-week (W15-17) value in every deal")
    else:
        posture = ("ACQUIRE TALENT: buy roles and talent, not last week's points; "
                   "slow starters with elite roles are buy-lows; "
                   "never rent a one-week wonder")

    # --- FantasyPros rest-of-season ECR + bye weeks (independent cross-check) ---
    try:
        fp, fp_updated = get_fp_ecr(players, ppr)
    except Exception:
        fp, fp_updated = {}, None

    # --- FantasyPros ROS ranks for K/DST (#20): the only price signal for
    # K/DEF, since FantasyCalc omits them. Degrades to {} — the waiver
    # branch below then keeps only the forced-replacement path. The same
    # map carries bye weeks (#30): {sid: bye_week} for the on-bye roster
    # tag and the bye-week forced-replacement suggestion.
    try:
        kdef_fp = get_fp_kdef(players)
    except Exception:
        kdef_fp = {}
    kdef_byes = {sid: bye for sid, (_, bye) in kdef_fp.items() if bye}

    # --- nflverse bulk data: powers G1 (usage gaps), G5 (playoff SOS
    # weighting) and G6 (handcuff map). Cached 24h; every consumer below
    # degrades to a marked stub when the fetch fails. Route participation
    # is unavailable in every free source — target share + air-yards
    # share + snap% are the route proxies, never synthesized.
    nfl_usage, pweight, nfl_depth, nfl_err, nvp = {}, {}, {}, None, {}
    _def_ctx = {}  # DEF streamer matchup/form tags (2026-12-31 lesson)
    _wide = False  # E12: widened below only when the nflverse fetch lands
    _pstart = (league.get("settings") or {}).get("playoff_week_start") or 15
    _pweeks = remaining_playoff_weeks(nfl_week, _pstart)
    _g5_lbl = (f"W{_pweeks[0]}-{_pweeks[-1]}" if len(_pweeks) > 1
               else f"W{_pweeks[0]}" if _pweeks
               else "no remaining playoff weeks")
    try:
        nvp = fi.nflverse_paths(keys=("stats", "snaps", "games", "depth"))
        nfl_usage = fi.load_usage(nvp["stats"], nvp["snaps"])
        _pteams = {k: (v["team"], v["pos"]) for k, v in nfl_usage.items()}
        # E12 endgame (from Week 8): the small league sends everyone to the
        # playoffs, so its rankings shift to playoff-week ceiling — the
        # playoff-SOS band widens from x0.9-1.1 to x0.7-1.3. The 14-team
        # board keeps the balanced band (regular season still matters).
        _wide = (nfl_week >= 8 and num_teams <= 6)
        pweight = fi.playoff_multipliers(nvp["games"], nvp["stats"], _pteams,
                                         tuple(_pweeks), wide=_wide)
        nfl_depth = fi.parse_depth_charts(nvp["depth"])
        # DEF streamer context (2026-12-31): opponent + recent form on
        # every DEF surface, so a streamer call is matchup analysis,
        # not ROS-rank following. Annotation only, never a gate input.
        try:
            _def_ctx = fi.def_streamer_context(
                nvp["stats"], nvp["games"], nfl_week)
        except Exception:  # noqa: BLE001 - degrade to no tag
            _def_ctx = {}
    except Exception as e:  # noqa: BLE001 - degraded paths below
        nfl_err = str(e)[:140]

    def _stream_tag(pid):
        p = players.get(str(pid), {})
        if not isinstance(p, dict) or p.get("position") != "DEF":
            return ""
        return _def_ctx.get(p.get("team") or str(pid), "")
    _g5_range = "x0.7-1.3" if _wide else "x0.9-1.1"

    nkey_to_sid = {}  # (norm name, team, pos) -> sleeper id
    for _sid, _p in players.items():
        if isinstance(_p, dict) and _p.get("full_name"):
            nkey_to_sid[(norm_name(_p["full_name"]), _p.get("team"),
                         _p.get("position"))] = str(_sid)
    _by_np = {}  # fallback: (norm name, pos) -> sleeper id (team-agnostic)
    for _nk, _sid in nkey_to_sid.items():
        _by_np.setdefault((_nk[0], _nk[2]), _sid)

    def nkey_of_pid(pid):
        _p = players.get(str(pid), {})
        if not isinstance(_p, dict):
            return ("", "", "")
        return (norm_name(_p.get("full_name")), _p.get("team"),
                _p.get("position"))

    def sid_of_nkey(nkey):
        return nkey_to_sid.get(nkey) or _by_np.get((nkey[0], nkey[2]))

    # G5: playoff-schedule value multiplier, active from Week 5 (the point
    # in the season clock where playoff weeks start mattering in deals).
    pw_active = g5_active(nfl_week, pweight)

    def pw_of(pid):
        if not pw_active:
            return 1.0
        return pweight.get(nkey_of_pid(pid), (1.0, ""))[0]

    def ptag_of(pid):
        if not pw_active:
            return ""
        return pweight.get(nkey_of_pid(pid), (1.0, ""))[1]

    def ftrend(sid):
        return fval.get(str(sid), (0, 999, 999, 0, False))[3]

    def fdisplay(sid):
        """E7: FantasyCalc's own 'this move matters' flag (True when the
        30-day trend is big enough for FC to display)."""
        return fval.get(str(sid), (0, 999, 999, 0, False))[4]

    def fstr(sid, val):
        t = ftrend(sid)
        return f"{val}({t:+.0f}/30d)" if t else f"{val}"

    uname = {u["user_id"]: u.get("display_name", "?") for u in users}
    rid2name = {r["roster_id"]: uname.get(r["owner_id"], "?") for r in rosters}
    my_rid = next((r["roster_id"] for r in rosters if r["owner_id"] == a.me), None)

    # --- Wesley's own pending offers: ON-BLOCK players (ADV-FF-07) ---
    pending_path = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "pending_offers.md"))
    onblock_raw = load_pending_offers(pending_path, league_tag(a.league))
    # 2026-12-12: past the deadline pending offers are moot — the
    # effective map gates tags/swap filters/drop protection, the raw
    # rows only render (marked MOOT) for chat to resolve.
    onblock = effective_onblock(onblock_raw, deadline_passed)
    # --- Wesley's own pending waiver claims (invisible to the Sleeper API —
    # he files them manually in the app). Claimed players are tagged
    # [CLAIM-PENDING] on FA lines and never re-recommended as ADDs.
    claims_path = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "pending_claims.md"))
    claims = load_pending_claims(claims_path, league_tag(a.league))
    # --- Wesley's chat-stated plans (invisible to the Sleeper API). The
    # engine never silently switches a planned drop: open plans print in
    # === PLANNED MOVES === with their live status, and a suggested move
    # that deviates from a plan carries a PLAN NOTE naming both drops.
    plans_path = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "planned_moves.md"))
    plans = load_planned_moves(plans_path, league_tag(a.league))
    # --- Wesley's protected holds (chat-driven protected_holds.md): a
    # player he explicitly said to hold is never named as a waiver DROP,
    # in the suggested moves or the G8 clog audit's DROP CANDIDATES.
    # Holds gate waiver drops only, never trades (see the loader docstring).
    holds_path = os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "protected_holds.md"))
    holds = load_protected_holds(holds_path, league_tag(a.league))

    def pname(pid):
        # #29: DEFs render as "San Francisco 49ers DEF", not a bare "SF"
        # abbrev or a missing-name blank (Sleeper stores them with
        # full_name=None) — a readout built on the old fallback surfaced
        # as "DEF: empty" in chat and Wesley caught it.
        return fi.def_display_name(pid, players)

    def ppos(pid):
        return (players.get(str(pid), {}).get("position") or "?")

    # startable cutoffs: positional rank that fills league starting slots + flex
    base_slots = {}
    for s in rp:
        if s in ("QB", "RB", "WR", "TE"):
            base_slots[s] = base_slots.get(s, 0) + 1
    flex_slots = count_flex_slots(rp)
    cutoff = {
        "QB": int(num_teams * (2.2 if is_sf else 1.3)),
        "RB": int(num_teams * 2.6),
        "WR": int(num_teams * 3.0),
        "TE": int(num_teams * 1.5),
    }

    teams = {}
    for r in rosters:
        rid = r["roster_id"]
        plist = []
        for pid in (r.get("players") or []):
            pos = ppos(pid)
            v, pr, ovr, _, _ = fval.get(str(pid), (0, 999, 999, 0, False))
            plist.append({"id": str(pid), "name": pname(pid), "pos": pos,
                          "val": v, "prank": pr})
        bypos = {}
        for pl in plist:
            bypos.setdefault(pl["pos"], []).append(pl)
        for v in bypos.values():
            v.sort(key=lambda x: -x["val"])
        startable = {p: sum(1 for pl in bypos.get(p, [])
                            if pl["prank"] <= cutoff[p]) for p in cutoff}
        rs = r.get("settings") or {}
        pf = (rs.get("fpts") or 0) + (rs.get("fpts_decimal") or 0) / 100
        poss = (rs.get("ppts") or 0) + (rs.get("ppts_decimal") or 0) / 100
        teams[rid] = {"name": rid2name[rid], "bypos": bypos,
                      "startable": startable,
                      "ir": [pname(x) for x in (r.get("reserve") or [])],
                      "record": (rs.get("wins") or 0, rs.get("losses") or 0,
                                 rs.get("ties") or 0),
                      "pf": pf, "poss": poss}

    # roster-wide ownership (computed once; used by G1/G3/G6/G8)
    rostered = set()
    owner_of = {}
    for r in rosters:
        _rid = str(r["roster_id"])
        for pid in (r.get("players") or []) + (r.get("reserve") or []):
            rostered.add(str(pid))
            owner_of[str(pid)] = _rid

    # --- trade history (market comps) ---
    print(f"LEAGUE: {league.get('name')} | {num_teams} teams | "
          f"{'Superflex' if is_sf else '1-QB'} | PPR {ppr}")
    print(f"FantasyCalc baseline: redraft, numQbs={num_qbs}, "
          f"numTeams={num_teams}, ppr={ppr}")
    print(f"NFL Week {nfl_week} | trade deadline Week {trade_dl} "
          f"({max(trade_dl - nfl_week, 0)} wks left) | posture: {posture}")
    print(f"Trade lock: trades legal through NFL Week {trade_dl} "
          f"(lock = start of Week {trade_dl + 1}); "
          f"trade review: {trade_review_days} day(s)")
    # E12 endgame mode (from Week 8): the stretch run changes the job.
    # snapusa: days-to-lock countdown + playoff-probability posture off the
    # G4 snapshot. The small league: everyone makes the playoffs, so the
    # only question is the playoff-week ceiling (wide band below).
    if 8 <= nfl_week <= trade_dl:
        if num_teams <= 6:
            _eg_pstart = (league.get("settings") or {}).get(
                "playoff_week_start") or 15
            print(f"ENDGAME (E12): everyone makes playoffs — swap/2-for-1 "
                  f"deltas rank by Weeks {_eg_pstart}-18 playoff ceiling "
                  f"(playoff-SOS band widened to x0.7-1.3)")
        else:
            _eg_parts = []
            try:
                _prob, _post = wesley_playoff_posture(league.get("name", ""))
                if _prob is not None:
                    _eg_parts.append(
                        "playoff {}% — {}".format(
                            _prob, (_post or "").split("—")[0].strip()))
            except Exception:  # noqa: BLE001 - degraded, never fatal
                pass
            try:
                _days, _lock, _approx = fi.trade_lock_countdown(
                    nvp.get("games"), trade_dl)
                if _days is not None:
                    _eg_parts.append(
                        f"{_days}d to trade lock (est {_lock}"
                        f"{', approx' if _approx else ''})")
            except Exception:  # noqa: BLE001 - degraded, never fatal
                pass
            if _eg_parts:
                print("ENDGAME (E12): " + " | ".join(_eg_parts))
    if nfl_week == trade_dl and trade_review_days:
        print(f"DEADLINE WEEK: deals must be ACCEPTED {trade_review_days}+ "
              f"day(s) before the Week {trade_dl + 1} lock to clear review")
    if fp:
        print(f"FantasyPros rest-of-season ECR (ROS, updated {fp_updated or '?'}, "
              f"{len(fp)} players matched)")
    else:
        print("FantasyPros ECR unavailable this run (bye/divergence skipped)")
    print()
    print("=== LEAGUE TRADE HISTORY (market comps) ===")
    ntrades = 0
    all_trades = []  # G2: mined for manager trade profiles below
    # E6: league calibration — the largest accepted value gap this season
    # is the live edge of the fairness bands (bands recalibrate every run
    # as new trades complete).
    calib_gap, calib_desc = 0.0, ""
    # ADV-FF-18: latest drop timestamp per player, from complete add/drop
    # transactions — a drop inside waiver_clear_days is waiver-locked
    # (CLAIM); anything else is an instant FA add.
    recent_drops = {}
    for rnd in range(1, 19):
        try:
            txns = get(f"{SLEEPER}/league/{a.league}/transactions/{rnd}")
        except Exception:
            continue
        for t in txns:
            if t.get("status") == "complete" and t.get("type") in (
                    "free_agent", "waiver"):
                _c = t.get("created") or 0
                if _c:
                    for _pid in (t.get("drops") or {}):
                        _pid = str(_pid)
                        if _c > recent_drops.get(_pid, 0):
                            recent_drops[_pid] = _c
            if t.get("type") != "trade" or t.get("status") != "complete":
                continue
            ntrades += 1
            adds, drops = t.get("adds") or {}, t.get("drops") or {}
            all_trades.append({
                "round": rnd,
                "adds": {str(k): str(v) for k, v in adds.items()},
                "drops": {str(k): str(v) for k, v in drops.items()}})
            # adds: player_id -> roster_id receiving
            recv = {}
            for pid, rid in adds.items():
                recv.setdefault(rid, []).append(pname(pid))
            sides = " | ".join(
                f"{rid2name.get(int(rid), rid)} gets {', '.join(v)}"
                for rid, v in sorted(recv.items(), key=lambda x: int(x[0])))
            # 2026-12-21: post-deadline the comps are dead weight on a
            # waivers-only board (queued Dec 13) — rows suppressed,
            # header + count kept. The fetch loop itself must NOT be
            # gated: it also collects recent_drops, which prices every
            # waiver [CLAIM]/[FA NOW] tag below.
            if not deadline_passed:
                print(f"  round {rnd}: {sides}")
            # value check on the deal
            tot = {}
            for pid, rid in adds.items():
                tot[rid] = tot.get(rid, 0) + fval.get(str(pid), (0,))[0]
            if len(tot) == 2:
                rids = sorted(tot, key=int)
                v0, v1 = tot[rids[0]], tot[rids[1]]
                big = max(v0, v1) or 1
                _g = abs(v0-v1)/big  # noqa: E226 - mirrors printed gap
                if not deadline_passed:
                    print(f"    value: {v0} vs {v1} "
                          f"({_g:.0%} gap)")
                if _g > calib_gap:
                    calib_gap, calib_desc = _g, sides
    if deadline_passed:
        print(f"  ({ntrades} completed trade(s) this season — market "
              f"comps suppressed, trade deadline passed; waivers only)")
    elif not ntrades:
        print("  (no completed trades yet)")
    else:
        print(f"  league calibration: largest accepted gap this season "
              f"{calib_gap:.0%} ({calib_desc}) — fairness bands read "
              f"against this market, not a national chart")
    print()
    print("=== MANAGER TRADE PROFILES (G2: mined from this league's deals) ===")
    if deadline_passed:
        # Same 2026-12-21 stub: who buys/sells what cannot change a
        # waiver claim once no trade can land.
        print("  (profiles suppressed — trade deadline passed; "
              "waivers only)")
    else:
        try:
            _profs = fi.trade_profiles(
                all_trades, ppos,
                lambda pid: fval.get(str(pid), (0,))[0],
                {str(k): v for k, v in rid2name.items()})
            if not _profs:
                print("  (no completed trades yet — profiles appear after "
                      "the first deal)")
            for _rid in sorted(_profs,
                               key=lambda r: -_profs[r]["n_trades"])[:8]:
                print("  " + fi.profile_line(_profs[_rid]))
        except Exception as e:  # noqa: BLE001 - never break the board
            print(f"  (unavailable: {str(e)[:100]})")
    print()

    # --- team-by-team needs/surplus ---
    # effective starting slots: superflex means ~2 QB slots in practice
    eff_slots = {"QB": 2 if is_sf else 1, "RB": 2, "WR": 2, "TE": 1}

    def need_score(st):
        # positive = thin at the position (needs depth or a starter)
        return {p: (eff_slots[p] + 1) - st["startable"].get(p, 0)
                for p in eff_slots}

    def tradable(st):
        # Startable players beyond effective starters.
        # thins=True: trading it leaves zero depth at the position.
        out = []
        for p in eff_slots:
            pls = [x for x in st["bypos"].get(p, [])
                   if x["prank"] <= cutoff[p]]
            for i, x in enumerate(pls[eff_slots[p]:]):
                out.append((x, i == 0))
        return out

    def hole_creating(st):
        # Trading the last depth/starter at a thin position creates a hole.
        # Returns (player, position) pairs for the persona to price explicitly.
        out = []
        for p in eff_slots:
            pls = [x for x in st["bypos"].get(p, [])
                   if x["prank"] <= cutoff[p]]
            if len(pls) <= eff_slots[p] and pls:
                out.append((pls[-1], p))
        return out

    my_bye_counts = {}  # filled just below, before YOUR ROSTER prints

    def _btag(x):
        # 2026-12-10: actionable byes only (bye_tag) — past byes render
        # nothing, a current bye carries the explicit scores-zero tag
        # on every surface _btag touches (roster all positions, top-FA
        # lines, both sides of proposal rows). K/DEF bye falls back to
        # kdef_byes when the overall FP feed omits the unit.
        b = fp.get(x["id"], (None, None, None))[0] \
            or kdef_byes.get(x["id"])
        return bye_tag(b, nfl_week, my_bye_counts.get(b, 0))

    def _vtag(x):
        # 2026-10-10: chip's FantasyCalc value moved >=10% since the
        # previous board run — the fairness gap on this row may be stale
        return price_delta_tag(_fc_deltas.get(str(x["id"])))

    def _itag(x):
        # 2026-11-03: swap rows carry the same [!STATUS] tag as the
        # top-FA / trending lines, on both sides of the deal.
        return injury_tag(
            ((players.get(str(x["id"]), {}) or {}).get("injury_status")
             or ""))

    def show_swap(mine, mflag, theirs, tflag, partner, hole=False, pdelta=None):
        # #19: fairness gap on RAW market values (same basis as the
        # 2-for-1 section) — the bands are one calibrated language.
        gap = fairness_gap(mine["val"], theirs["val"])
        delta, sits, starts, _ = sd(mine, theirs)
        tag = " [CREATES YOUR %s HOLE]" % mine["pos"] if hole else ""
        thin = " (thins %s)" % ("you" if mflag else "them") if mflag or tflag else ""
        fit = ""
        if starts:
            fit = ("; " + ", ".join(starts) + " starts" +
                   (", " + ", ".join(sits) + " sits" if sits else ""))
        # E7: value range from 30-day volatility + the "this move matters"
        # filter (FC displayTrend = the flat-trend signal).
        mlo, mhi = value_range(mine["val"], ftrend(mine["id"]))
        tlo, thi = value_range(theirs["val"], ftrend(theirs["id"]))
        lsig = low_signal_lateral(fdisplay(mine["id"]),
                                  fdisplay(theirs["id"]), delta,
                                  mine["val"], theirs["val"])
        # 2026-11-02 / 2026-12-10: the incoming player's current bye
        # carries the explicit scores-zero tag via _btag (bye_tag) —
        # a bare [bye N] needs the reader to know the current week
        # (live case: Chris Olave, [bye 8] in NFL Week 8).
        return (delta, f"  you send {mine['name']} ({mine['val']}, {mlo}-{mhi}){_btag(mine)}{_vtag(mine)}{_itag(mine)}"
                       f" -> {partner}; "
                       f"you get {theirs['name']} ({theirs['val']}, {tlo}-{thi}){_btag(theirs)}{_vtag(theirs)}{_itag(theirs)} "
                       f"[lineup {delta:+.0f}{fit}]"
                       f"{f'[their lineup {pdelta:+.0f}]' if pdelta is not None else ''}[gap {gap:.0%}|"
                       f"{fairness_band(gap)}]{thin}{tag}{lsig}")

    print("=== TEAM NEEDS (startable vs effective slots) ===")
    print(f"  effective slots: {eff_slots} (+{flex_slots} flex) | "
          f"startable cutoffs (pos rank): {cutoff}")
    order = sorted(teams, key=lambda rid: sum(need_score(teams[rid]).values()))
    for rid in order:
        st = teams[rid]
        ns = need_score(st)
        tag = "  <-- YOU" if rid == my_rid else ""
        line = ", ".join(f"{p}:{st['startable'].get(p,0)}"
                         f"({'!' if ns[p] > 0 else ''})" for p in eff_slots)
        w, l, t = st["record"]
        print(f"  {st['name']}: {line} | {w}-{l}"
              + (f"-{t}" if t else "") +
              f" PF {st['pf']:.0f} poss {st['poss']:.0f}{tag}")
    print("  (!) = thin: no startable depth behind the starters")
    print()
    print("=== PLAYOFF ODDS + SCHEDULE LUCK (G4/G7: weekly snapshot) ===")
    try:
        for _ln in playoff_snapshot_lines(league.get("name", "")):
            print(_ln)
    except Exception:  # noqa: BLE001 - degraded, never fatal
        print("  (snapshot missing/stale — run: python3 "
              "bin/fantasy_insights.py playoff-odds --league <id> "
              "--me <you> --out <goal>/hidden_files/playoff-odds.md)")
    print()

    # --- your chips & needs ---
    me = teams[my_rid]

    # Bye-stack counts must be filled BEFORE "YOUR ROSTER" prints (#22):
    # _btag() reads my_bye_counts, so computing here lets the at-a-glance
    # roster view carry the [BYE-STACK W..] warnings the BYE WEEK AUDIT
    # section prints later. The audit reuses the same groups.
    bye_groups = bye_group_names(me["bypos"], fp, eff_slots)
    my_bye_counts = {b: len(v) for b, v in bye_groups.items()}

    def lineup_ids(bypos):
        """Your projected starting lineup, by FantasyCalc redraft value:
        fill base slots first, then flex slots with the best remaining
        RB/WR/TE (superflex is covered by the 2 QB base slots)."""
        used, starters = set(), []
        for pos in ("QB", "RB", "WR", "TE"):
            for x in sorted(bypos.get(pos, []),
                            key=lambda x: -x["val"])[:eff_slots[pos]]:
                used.add(x["id"])
                starters.append(x)
        pool = [x for pos in ("RB", "WR", "TE") for x in bypos.get(pos, [])
                if x["id"] not in used]
        pool.sort(key=lambda x: -x["val"])
        return starters + pool[:flex_slots]

    my_lineup = lineup_ids(me["bypos"])
    my_lineup_val = sum(x["val"] for x in my_lineup)
    my_lineup_ids = {x["id"] for x in my_lineup}
    print("=== YOUR ROSTER (by value) ===")
    if pw_active:
        print(f"  [P+]/[P-]: playoff-weeks ({_g5_lbl}) schedule soft/brutal — "
              f"swap deltas below use playoff-weighted values ({_g5_range}"
              + (", E12 endgame ceiling mode" if _wide else "")
              + "; waiver ADDs carry the same tag)")
    for p in ("QB", "RB", "WR", "TE"):
        pls = me["bypos"].get(p, [])
        print(f"  {p}: " + ", ".join(
            f"{x['name']}({x['val']}){_btag(x)}{_itag(x)}{ptag_of(x['id'])}"
            + ("[ON-BLOCK: pending offer to %s]" % onblock[x["id"]]["partner"]
               if x["id"] in onblock else "")
            for x in pls))
    # #29: K/DEF roster lines — the old roster print skipped these
    # positions entirely, so a rostered DEF read as "empty" downstream
    # (2026-10-06, Wesley caught it). Priced by FantasyPros ROS rank,
    # the same #20 signal as the waiver lines — never a bare (0).
    for p in ("K", "DEF"):
        pls = me["bypos"].get(p, [])
        def _kd_fmt(x):
            _r = kdef_fp.get(x["id"], (None, None))[0]
            # #30 / 2026-12-10: a rostered K/DEF on bye this week
            # scores zero — _btag (bye_tag, kdef_byes fallback) tags
            # it at a glance, same as every other roster position.
            return (f"{x['name']}({'FP-ROS #' + str(_r) if _r else 'unpriced'})"
                    f"{_btag(x)}{_itag(x)}{ptag_of(x['id'])}"
                    f"{_stream_tag(x['id'])}"
                    + ("[ON-BLOCK: pending offer to %s]"
                       % onblock[x["id"]]["partner"]
                       if x["id"] in onblock else ""))
        print(f"  {p}: " + (", ".join(_kd_fmt(x) for x in pls)
                            or "(none rostered)"))
    # Coverage-gap audit: starting-slot positions with no eligible backup
    # beyond the projected starters. TE is the live one — a late scratch
    # at an uncovered TE is a forced zero (flagged by hand twice,
    # 2026-10-16/17, before this was mechanized). In Superflex, QB is
    # the same audit: no QB3 behind the QB + SUPER_FLEX slots means a
    # QB scratch drops SUPER_FLEX to a flex player (the Drew Lock
    # lesson position — live in snapusa from the Cousins trade on, Dak
    # + Jones only). Skipped in wire-rich leagues (<=6 teams): the wire
    # replaces a scratch the same morning. Rendered inside YOUR ROSTER
    # — no new section header (the Tuesday worker parses headers).
    _inj_of = (lambda sid: ((players.get(str(sid), {}) or {})
                            .get("injury_status") or ""))
    _cov_gaps = fi.coverage_gaps(me["bypos"], base_slots, flex_slots,
                                 _inj_of, num_teams, is_sf=is_sf)
    _cov_gap_poses = {g["pos"] for g in _cov_gaps}  # closes_coverage_gap
    # owns the FLEX-POOL exclusion for the waiver tag below
    for _g in _cov_gaps:
        if _g["pos"] == "TE":
            _who = _g["starter"] or "NO TE ROSTERED"
            _exp = f" [EXPOSED: {_g['inj']}]" if _g["inj"] else ""
            print(f"  coverage gap: TE — no backup behind {_who} "
                  f"(a late scratch is a forced zero){_exp}")
        elif _g["pos"] == "QB":
            _exp = f" [EXPOSED: {_g['inj']}]" if _g["inj"] else ""
            print(f"  coverage gap: QB — {_g['detail']}{_exp}")
        else:
            print(f"  coverage gap: {_g['detail']} "
                  f"(any RB/WR/TE injury forces a zero)")
    if me["ir"] or ir_slots:
        # E13 add-on (2026-10-23): IR-slot misuse audit. Sleeper's IR slot is
        # for Out/IR/Doubtful/Suspended players; a healthy occupant squats
        # illegally in the slot — the 2026-10-18 weekend-warriors case (an
        # ACTIVE A.J. Brown on a full 16/16 roster) silently blocked every
        # add until flagged by hand. Same line, no new section header.
        _my_roster = next((r for r in rosters
                           if r.get("roster_id") == my_rid), None) or {}
        _res_ids = [str(x) for x in (_my_roster.get("reserve") or [])]
        _bad_ir = invalid_ir_occupants(_res_ids, players)
        _lock_ir = ir_lock_occupants(_res_ids, players,
                                     league.get("settings") or {})
        print(ir_line(me["ir"], ir_slots, len(me["ir"]),
                      invalid=[pname(p) for p in _bad_ir],
                      locked=[(pname(pid), st) for pid, st in _lock_ir]))
    print()
    if onblock_raw:
        print("=== PENDING OFFERS (your open offers — ON-BLOCK: never propose) ===")
        for pid, info in onblock_raw.items():
            _age = offer_age_days(info["date"])
            _stale = offer_is_stale(info["date"])
            print(f"  {info['name']}: offered to {info['partner']} "
                  f"on {info['date']}"
                  + (f" [{info['league']}]" if info["league"] else "")
                  + (f" ({info['notes']})" if info["notes"] else "")
                  + (f"  <-- STALE (open {_age}d — verify still open "
                     "in-app; only chat resolves the row)" if _stale else "")
                  + ("  <-- MOOT (trade deadline passed — no ON-BLOCK, "
                     "no drop protection; only chat resolves the row)"
                     if deadline_passed else ""))
        print()

    print("=== BYE WEEK AUDIT (FantasyPros) ===")
    if not fp:
        print("  (skipped: no FantasyPros data)")
    else:
        # 2026-12-10: upcoming byes only — a past cluster cannot be
        # avoided and only buries the current/future weeks (Week 14
        # boards listed W5/W6/W11 clusters as CLUSTER warnings).
        _upcoming = {b: n for b, n in bye_groups.items()
                     if isinstance(b, int)
                     and (not nfl_week or b >= nfl_week)}
        for b in sorted(_upcoming):
            names = _upcoming[b]
            flag = "  <-- CLUSTER (avoid adding more)" if len(names) >= 3 else ""
            print(f"  Week {b}: {', '.join(names)}{flag}")
        if not bye_groups:
            print("  (no bye data matched)")
        elif not _upcoming:
            print("  (no upcoming byes)")
    print()
    print("=== BYE-CRATER FORECAST (G9: next 4 weeks) ===")
    try:
        if not fp:
            raise RuntimeError("no FantasyPros data")
        _byes = {sid: v[0] for sid, v in fp.items() if v[0]}
        _my_ids = [x["id"] for lst in me["bypos"].values() for x in lst]
        _sid2name = {x["id"]: x["name"] for lst in me["bypos"].values()
                     for x in lst}
        _craters = fi.bye_craters(_byes, _my_ids, my_lineup_ids, nfl_week)
        for _wk in sorted(_craters):
            _c = _craters[_wk]
            _sn = [_sid2name.get(s, s) for s in _c["starters"]]
            _flag = "  <-- CRATER (2+ starters out)" if _c["crater"] else ""
            _who = f": {', '.join(_sn)}" if _sn else ""
            _sl = "starter" if len(_sn) == 1 else "starters"
            print(f"  W{_wk}: {_c['total']} of yours on bye "
                  f"({len(_sn)} {_sl}{_who}){_flag}")
    except Exception as e:  # noqa: BLE001
        print(f"  (unavailable: {str(e)[:100]})")
    print()
    print("=== VALUE DIVERGENCE (FantasyPros ECR rank vs FantasyCalc rank) ===")
    print("  [!STATUS] = Sleeper injury designation (Questionable is "
          "playable; Out/IR/Doubtful/Suspended are already excluded "
          "from this section)")
    if fp:
        _div_lines, _div_excl = value_divergences(
            me["bypos"], fp, fval, players, eff_slots,
            deadline_passed=deadline_passed)
        for _ln in _div_lines:
            print(_ln)
        if not _div_lines:
            print("  (no major divergences on your roster)")
        if _div_excl:
            print(f"  ({_div_excl} divergent player(s) excluded: injured — "
                  "divergence on injury news is a repricing artifact, "
                  "not a signal)")
    else:
        print("  (skipped: no FantasyPros data)")
    print()
    # ADV-FF-18 acquisition-path helpers, hoisted above the G1 radar
    # (2026-12-13): the radar's WIRE line ("buy the usage") is a
    # recommendation surface like the top-FA lines, but it printed
    # free agents with no [FA NOW]/[CLAIM] tag — on a Monday board a
    # game-locked or freshly dropped WIRE name read as an instant add
    # (the Pineiro trap, one surface later). Every suggested ADD is
    # labeled FA NOW (instant add, no priority cost) or CLAIM
    # (waiver-locked: burns his slot) from the recent-drop timestamps
    # AND the game lock — a player is a claim when either lock
    # applies: dropped within waiver_clear_days, or his team has
    # kicked off and the next Tue run has not happened (2026-11-16:
    # four Monday "FA NOW" adds were really claims because their
    # teams had played Sunday). ADV-FF-20: the run time is the
    # observed per-league run (WAIVER_RUN_LABEL), not the stale
    # Sleeper field. recent_drops is complete by here (trade-history
    # loop above); the waiver section below reuses these helpers.
    _clear_days = (league.get("settings") or {}).get("waiver_clear_days", 2)
    _now_ms = int(time.time() * 1000)
    _clear_lbl = clear_label(league)
    _waiver_slot = waiver_slot(rosters, a.me)
    _run_minute = WAIVER_RUN_MINUTE.get(str(league.get("league_id") or ""), 5)
    # Game lock (2026-11-16): an unowned player whose team has kicked off
    # is waiver-locked until the next Tue run, whatever the drop clock
    # says. Kickoffs come from the cached nflverse schedule; if the file
    # is unavailable the board degrades to the drop clock alone, never a
    # crash and never a faked schedule.
    _kickoffs = {}
    try:
        _gpaths = fi.nflverse_paths(keys=["games"])
        _kickoffs = fi.load_game_kickoffs(_gpaths["games"], nfl_season,
                                          nfl_week)
    except Exception:
        _kickoffs = {}

    def _team(fapid):
        return ((players.get(str(fapid)) or {}).get("team") or "")

    def _path(fapid):
        return acquisition_path(fapid, recent_drops, _clear_days, _now_ms,
                                _kickoffs, _team(fapid), _run_minute)

    def _claimtag(fapid):
        # CLAIM-only tag (top-FA mirror of _pathtag's CLAIM branch):
        # claim_eta — the effective clear is the later of the drop-clock
        # expiry and the next Tue run after the team's kickoff (the
        # 2026-11-16 game-lock lesson); anything past both locks uses the
        # weekly-run label. Tag only, never a veto/reselection; FA NOW
        # players stay untagged (the default).
        # Semicolon, not comma, before "burns": the top-FA lines are
        # comma-joined and the pins split segments on ", " — a comma
        # inside the tag would fragment the segment (2026-11-12: the
        # first run broke the P-tag pin exactly this way).
        _eta = claim_eta(fapid, recent_drops, _clear_days, _clear_lbl,
                         _now_ms, _kickoffs, _team(fapid), _run_minute)
        return f" [CLAIM — {_eta}; burns #{_waiver_slot}]"

    def _pathtag(path, fapid):
        if path == "claim":
            return _claimtag(fapid)
        return " [FA NOW — instant add, no priority cost]"

    print("=== USAGE-GAP RADAR (G1: nflverse usage vs fantasy output) ===")
    print("  routes are unavailable in every free source — target share + "
          "air-yards share + snap% are the route proxies, never synthesized")
    print("  [!STATUS] = Sleeper injury designation (Questionable is "
          "playable; Out/IR/Doubtful/Suspended are already excluded "
          "from the radar)")
    buy_low_sids = set()  # stashed for the G8 clog audit
    recent_sids = set()   # last-game role shield, same consumer
    try:
        if nfl_err or not nfl_usage:
            raise RuntimeError(nfl_err or "no usage rows")
        _buys, _sells = fi.usage_gaps(nfl_usage)
        # #28 (ADV-FF-19): usage_gaps() is injury-blind — apply the same
        # HURT veto the waiver engine uses before any HOLD/SHOP/TARGET/WIRE
        # line emits, so a dead player can't surface as buy-the-usage bait.
        _buys, _sells, _g1vetoed = g1_veto_injured(
            _buys, _sells,
            lambda _nk: ((players.get(str(sid_of_nkey(_nk)), {}) or {})
                         .get("injury_status") or ""))
        if _g1vetoed:
            print(f"  ({_g1vetoed} usage-gap player(s) excluded: injured)")
        _my = {x["id"] for lst in me["bypos"].values() for x in lst}
        buy_low_sids = {sid_of_nkey(b["nkey"]) for b in _buys}
        buy_low_sids.discard(None)
        # Last-game role shield (2026-10-19 Perine post-mortem): G1's buy-low
        # role floor is a season average (10 carries/game for RBs), so a
        # one-game timeshare breakout on a ~zero-value bench player fell
        # through every protection and the board named him as a waiver drop
        # twice. recent_role_shield catches that case on last-game usage;
        # the same injured-player veto as G1 keeps it off dead players.
        _rec_kept, _, _ = g1_veto_injured(
            [{"nkey": _nk}
             for _nk in fi.recent_role_shield(nfl_usage, nfl_week)],
            [],
            lambda _nk: ((players.get(str(sid_of_nkey(_nk)), {}) or {})
                         .get("injury_status") or ""))
        recent_sids = {sid_of_nkey(_r["nkey"]) for _r in _rec_kept}
        recent_sids.discard(None)
        _hold = [b for b in _buys if sid_of_nkey(b["nkey"]) in _my][:4]
        _shop = [s for s in _sells if sid_of_nkey(s["nkey"]) in _my][:4]
        _tgt, _wire = [], []
        for b in _buys:
            _sid = sid_of_nkey(b["nkey"])
            if _sid in _my or not _sid:
                continue
            (_tgt if _sid in rostered else _wire).append(b)
        def _u1(b, wire=False):
            # 2026-11-06: radar lines carry the same [!STATUS] tag as the
            # swap / roster / top-FA lines. The G1 veto already excludes
            # Out/IR/Doubtful/Suspended, so a tag here can only be
            # Questionable — but a buy-the-usage line on a player who may
            # not play reads very differently untagged (live case: A.J.
            # Brown, Questionable, missed Week 8, on both boards today).
            # Tag only, never a veto or a reselection.
            # 2026-12-13: WIRE entries (free agents) also carry the
            # acquisition-path tag + [CLAIM-PENDING], same as the
            # top-FA / rising-role lines — "buy the usage" with no path
            # reads as an instant add on a Monday board even when the
            # player is game-locked or freshly dropped. HOLD/SHOP/
            # TARGET name rostered players, so they stay untagged.
            _sid = sid_of_nkey(b["nkey"])
            _it = injury_tag(
                ((players.get(str(_sid), {}) or {}).get("injury_status")
                 or "") if _sid else "")
            _pt = ""
            if wire and _sid:
                _pt = (("[CLAIM-PENDING]" if _sid in claims else "")
                       + _pathtag(_path(_sid), _sid))
            return (f"{b['name']} ({b['pos']},{b['team']}){_it} "
                    f"usage-implied {b['exp']} vs actual {b['ppg']} "
                    f"(gap {b['gap']:+.1f}, {b['note']}){_pt}")
        if _hold:
            print("  HOLD (yours, positive regression due): "
                  + "; ".join(_u1(b) for b in _hold))
        if _shop and deadline_passed:
            # 2026-12-11: post-deadline he can't sell the TD luck; the
            # regression signal still matters for start/sit, so relabel
            # instead of dropping the line.
            print("  REGRESSION RISK (yours, TD luck — start/sit caution; "
                  "no sell, deadline passed): "
                  + "; ".join(_u1(s) for s in _shop))
        elif _shop:
            print("  SHOP (yours, sell the TD luck): "
                  + "; ".join(_u1(s) for s in _shop))
        if deadline_passed:
            # TARGET names a rostered player on another team — with
            # trades closed there is no acquisition path, so the line
            # is a trap recommendation; count it, don't print it.
            if _tgt:
                print(f"  ({min(len(_tgt), 4)} TARGET line(s) suppressed "
                      "— trade deadline passed; rostered players can't "
                      "be acquired)")
        else:
            for b in _tgt[:4]:
                _sid = sid_of_nkey(b["nkey"])
                _mgr = rid2name.get(int(owner_of.get(_sid, -1)), "?")
                print(f"  TARGET (buy the usage from {_mgr}): {_u1(b)}")
        if _wire[:3]:
            print("  WIRE (free agents, buy the usage): "
                  + "; ".join(_u1(b, wire=True) for b in _wire[:3]))
        if not (_hold or _shop or _wire
                or (_tgt and not deadline_passed)):
            print("  (no major usage gaps this week)")
    except Exception as e:  # noqa: BLE001
        print(f"  (unavailable this run: {str(e)[:110]})")
    print()
    # candidate 1-for-1s: your swappable (surplus + starters) -> their
    # need, their swappable -> your need (2026-12-05: starter-for-starter
    # deals count — surplus-only missed the live Henry deals)
    print("=== CANDIDATE SWAPS (sorted by lineup-points delta) ===")
    if deadline_passed:
        print("  (trade proposals suppressed — trade deadline "
              "passed; waivers only)")
        print()
    else:
        print("  ranked by projected lineup-points delta for you; value gap shown "
              "for fairness (bands: <10% EXCELLENT, 10-20% FAIR, 20-35% STRETCH, "
              ">35% UNFAIR); incoming must crack your projected starting lineup; "
              "sent player must crack theirs — [their lineup +N] is their "
              "lineup-points gain on the same discounted basis")
        print("  sent pool is surplus + projected starters on both sides "
              "(starter-for-starter deals count — the Dec 1 Henry deals "
              "were invisible while both sides were starters); a send "
              "that leaves fewer startables than slots carries "
              "[CREATES YOUR POS HOLE] — price the hole, don't ignore it")
        print("  value ranges: (point, lo-hi) from 30-day trend volatility "
              "(+/- half the 30d drift); [LOW-SIGNAL LATERAL] = both 30-day "
              "trends flat (FC displayTrend) with a small lineup delta")
        print("  [PRICE +/-N% vs last board] = FantasyCalc value moved since the "
              "previous board run (intraday repricing on news) — the fairness "
              "gap on that row may be stale; re-check before sending")
        print("  [!STATUS] = Sleeper injury designation on that player "
              "(Questionable is playable; Out/IR/Doubtful/Suspended are "
              "already discounted in the delta)")
        if pw_active:
            print(f"  G5: deltas use playoff-weighted values "
                  f"({_g5_lbl} SOS {_g5_range}"
                  + (", E12 endgame ceiling mode" if _wide else "") + ")")
        my_need = need_score(me)

        def dval_for(x):
            """FantasyCalc value with the E5 injury discount applied
            (ADV-FF-10 static status multiplier + E5 season-timing bracket for
            Out/IR/Doubtful, from this run's NFL week — injured-player values
            visibly decay as the season progresses) and the G5
            playoff-schedule weight (x0.9-1.1 from Week 5; x0.7-1.3 on the
            small league from Week 8, E12 endgame ceiling mode)."""
            st = (players.get(str(x["id"]), {}) or {}).get("injury_status") or ""
            return x["val"] * injury_discount(st, nfl_week) * pw_of(x["id"])

        def disc_lineup(bypos):
            return lineup_ids({p: [dict(x, val=dval_for(x)) for x in lst]
                               for p, lst in bypos.items()})

        my_lineup_dval = sum(x["val"] for x in disc_lineup(me["bypos"]))
        # #21: sits/starts must be diffed against the SAME lineup the delta
        # baseline comes from (discounted), not the raw one. The raw
        # my_lineup/my_lineup_ids stay untouched for the G8/G9 sections.
        _my_lineup_d = disc_lineup(me["bypos"])
        _my_lineup_d_ids = {x["id"] for x in _my_lineup_d}
        # 2026-12-05: the 1-for-1 pool is surplus + projected starters
        # (swappable_pool), not surplus-only — the Dec 1 Henry deals
        # were invisible while both sides were starters. Built here so
        # the starter half is the same discounted lineup the delta
        # baseline uses; on-block still filters both halves.
        _all_swappable = swappable_pool(me["bypos"], eff_slots, cutoff,
                                         _my_lineup_d)
        my_tradable = [(x, f, h) for x, f, h in _all_swappable
                       if x["id"] not in onblock]
        n_blocked = len(_all_swappable) - len(my_tradable)

        def _inj_of(sid):
            # 2026-12-04: starts/sits [!STATUS] mirror — the swap_delta
            # rows name who starts/sits after the deal, so they get the
            # same designation lookup the row's sent/incoming names use.
            return ((players.get(str(sid), {}) or {})
                    .get("injury_status") or "")

        def sd(mine, theirs):
            # board-bound E2 delta: closure context -> module-level swap_delta
            # (the golden tests hit swap_delta directly with synthetic inputs)
            return swap_delta(mine, theirs, me_bypos=me["bypos"],
                              dval_for=dval_for, lineup_ids_fn=lineup_ids,
                              my_lineup_dval=my_lineup_dval,
                              my_lineup=_my_lineup_d,
                              my_lineup_ids=_my_lineup_d_ids, fp=fp,
                              inj_of=_inj_of)
        rows = []
        dropped = 0
        p_dropped = 0
        bye_dropped = 0
        for rid, st in teams.items():
            if rid == my_rid:
                continue
            # Partner-fit mirror (2026-11-13, the Nov 10 fit-asymmetry gap):
            # the old gate was the coarse need_score — partner thin at the
            # sent player's position. Thin is not fit: the Olave holder's RB need
            # read 0 (Black patched their room) yet Henry would still start
            # for them, while a thin team can still say no to a player who
            # can't crack their lineup. The gate is now the partner's own
            # lineup-points delta — swap_delta with the roles reversed
            # (they send theirs, receive mine) on the same discounted
            # basis — and every row prints it. Their bye-cluster veto is
            # NOT applied partner-side: the 20% 3-starter penalty is
            # already inside the delta, and their bye week is their
            # problem, not a reason to hide the row.
            _p_lineup = disc_lineup(st["bypos"])
            _p_dval = sum(x["val"] for x in _p_lineup)
            _p_ids = {x["id"] for x in _p_lineup}

            def _pd(theirs, mine):
                return swap_delta(theirs, mine, me_bypos=st["bypos"],
                                  dval_for=dval_for, lineup_ids_fn=lineup_ids,
                                  my_lineup_dval=_p_dval, my_lineup=_p_lineup,
                                  my_lineup_ids=_p_ids, fp=fp,
                                  inj_of=_inj_of)

            # 2026-12-05: their pool is surplus + projected starters too
            # (swappable_pool) — a partner's starter can be the incoming
            # piece, same as yours can be the sent one. Their hole flag
            # is discarded: their depth is their problem, the partner
            # delta is the gate.
            _their_swappable = swappable_pool(st["bypos"], eff_slots,
                                               cutoff, _p_lineup)
            for mine, mflag, mhole in my_tradable:
                for theirs, tflag, _thole in _their_swappable:
                    if my_need.get(theirs["pos"], 0) <= 0:
                        continue  # you don't need it
                    pdelta, _, _, _ = _pd(theirs, mine)
                    if pdelta <= 0:
                        # P5 fit veto, partner side: the sent player can't
                        # crack their projected starting lineup, so the
                        # deal improves only your side — they say no.
                        p_dropped += 1
                        continue
                    delta, _, _, bye_veto = sd(mine, theirs)
                    if bye_veto:
                        # ADV-FF-15: incoming would push a bye week to 4+
                        # projected starters — vetoed, not just tagged
                        bye_dropped += 1
                        continue
                    if delta <= 0:
                        # P5 fit veto: incoming can't crack his starting
                        # lineup, so equal calc value buys zero lineup gain.
                        dropped += 1
                        continue
                    rows.append(show_swap(mine, mflag, theirs, tflag,
                                          st["name"], hole=mhole,
                                          pdelta=pdelta))
        for _, line in sorted(rows, reverse=True)[:12]:
            print(line)
        if not rows:
            print("  (no clean 1-for-1 fits)")
        if dropped:
            print(f"  ({dropped} lateral swap(s) dropped: incoming player "
                  f"couldn't crack your projected starting lineup)")
        if p_dropped:
            print(f"  ({p_dropped} swap(s) dropped: sent player couldn't "
                  f"crack their projected starting lineup)")
        if bye_dropped:
            print(f"  ({bye_dropped} swap(s) vetoed: incoming player would push "
                  f"a bye week to 4+ projected starters)")
        if n_blocked:
            print(f"  ({n_blocked} of your tradable player(s) ON-BLOCK: pending "
                  f"offer open, not proposed)")
        print()
    # --- E3: 2-for-1 consolidation (small leagues only) ---
    # WW's core move: two of your surplus starters for one elite. In a
    # 14-team desert depth is currency, so this section only runs where
    # num_teams <= 6. Package pieces come from tradable() surplus (so the
    # deal never creates a hole for you); targets are each partner's elite
    # core. Ranked by lineup-points delta per freed roster slot (a 2-for-1
    # always frees exactly one, which refills from the wire in a 4-team
    # league), with the value gap vs the combined package shown for
    # fairness and the same bye-cluster veto as 1-for-1s. The partner
    # gate is the same fit mirror as 1-for-1s (2026-11-14): the package
    # must gain the partner lineup-points too — swap_delta_2for1_partner
    # with the roles reversed — and every row prints their gain.
    if num_teams <= 6 and deadline_passed:
        print("=== 2-FOR-1 CONSOLIDATION (stars over depth) ===")
        print("  (trade proposals suppressed — trade deadline "
              "passed; waivers only)")
        print()
    if num_teams <= 6 and not deadline_passed:
        print("=== 2-FOR-1 CONSOLIDATION (stars over depth) ===")
        print("  two surplus pieces -> one elite; ranked by lineup-points "
              "delta per freed roster slot (freed slot refills from the "
              "wire); sent pieces must crack theirs — [their lineup +N] is "
              "their lineup-points gain on the same discounted basis")
        print("  [PRICE +/-N% vs last board] = FantasyCalc value moved since "
              "the previous board run — the fairness gap on that row may be "
              "stale; re-check before sending")
        print("  [!STATUS] = Sleeper injury designation on that player "
              "(Questionable is playable; Out/IR/Doubtful/Suspended are "
              "already discounted in the delta)")

        def swap_delta_2for1(mine_a, mine_b, theirs):
            """Lineup-points delta of sending two players for one.
            Values are injury-discounted (E5/ADV-FF-10); a swap pushing a
            bye week to 4+ projected starters is vetoed, 3 starters take
            a 20% penalty (completes E1/ADV-FF-15)."""
            gone = {mine_a["id"], mine_b["id"]}
            new_bypos = {p: [dict(x, val=dval_for(x)) for x in lst
                             if x["id"] not in gone]
                         for p, lst in me["bypos"].items()}
            new_bypos.setdefault(theirs["pos"], []).append(
                dict(theirs, val=dval_for(theirs)))
            new_lineup = lineup_ids(new_bypos)
            new_ids = {x["id"] for x in new_lineup}
            delta = sum(x["val"] for x in new_lineup) - my_lineup_dval
            bye_veto = False
            tb = fp.get(theirs["id"], (None, None, None))[0]
            if tb:
                others = sum(1 for x in new_lineup if x["id"] != theirs["id"]
                             and fp.get(x["id"], (None, None, None))[0] == tb)
                if others >= 3:
                    bye_veto = True
                elif others == 2:
                    delta -= 0.20 * dval_for(theirs)
            sits = [x["name"] + _itag(x) for x in _my_lineup_d  # #27: both sent
                    if x["id"] not in new_ids and x["id"] not in gone]
            starts = [x["name"] + _itag(x) for x in new_lineup
                      if x["id"] not in _my_lineup_d_ids]
            return delta, sits, starts, bye_veto

        def show_2for1(a, b, theirs, partner, thins_them, pdelta=None):
            # #19: fairness gap on RAW market values — the same basis the
            # 1-for-1 section uses. Injury discounts / G5 playoff weights
            # belong in the lineup delta (swap_delta_2for1, which already
            # uses them), not in the fairness read.
            gap = fairness_gap(a["val"] + b["val"], theirs["val"])
            delta, sits, _, _ = swap_delta_2for1(a, b, theirs)
            tag = " [THINS THEM]" if thins_them else ""
            fit = ("; " + theirs["name"] + _itag(theirs) + " starts"
                   + (", " + ", ".join(sits) + " sits" if sits else ""))
            # E7: value ranges from 30-day volatility, same as 1-for-1s.
            alo, ahi = value_range(a["val"], ftrend(a["id"]))
            blo, bhi = value_range(b["val"], ftrend(b["id"]))
            tlo, thi = value_range(theirs["val"], ftrend(theirs["id"]))
            # 2026-11-02 / 2026-12-10: same incoming-on-bye tag as
            # 1-for-1s, via _btag (bye_tag).
            return (delta,
                    f"  you send {a['name']} ({a['val']}, {alo}-{ahi}){_itag(a)} + "
                    f"{b['name']} ({b['val']}, {blo}-{bhi}){_itag(b)}{_btag(a)}{_vtag(a)}{_btag(b)}{_vtag(b)} -> "
                    f"{partner}; you get {theirs['name']} "
                    f"({theirs['val']}, {tlo}-{thi}){_btag(theirs)}{_vtag(theirs)}{_itag(theirs)} "
                    f"[lineup {delta:+.0f}{fit}]"
                    f"{f'[their lineup {pdelta:+.0f}]' if pdelta is not None else ''}[gap vs combined "
                    f"{gap:.0%}|{fairness_band(gap)}][frees 1 slot]{tag}")

        package = sorted(my_tradable, key=lambda t: -t[0]["val"])[:12]
        rows2, bye_dropped2, p_dropped2 = [], 0, 0
        # Partner baselines for the fit mirror, computed once per partner
        # (same disc_lineup basis as the 1-for-1 section).
        _p2base = {}
        for _rid, _st in teams.items():
            if _rid == my_rid:
                continue
            _pl = disc_lineup(_st["bypos"])
            _p2base[_rid] = (_pl, sum(x["val"] for x in _pl),
                             {x["id"] for x in _pl})
        for i in range(len(package)):
            for j in range(i + 1, len(package)):
                (pa, _), (pb, _) = package[i], package[j]
                for rid, st in teams.items():
                    if rid == my_rid:
                        continue
                    _p2_lineup, _p2_dval, _p2_ids = _p2base[rid]
                    elite = sorted(
                        [x for p in eff_slots for x in st["bypos"].get(p, [])
                         if x["prank"] <= cutoff[p]],
                        key=lambda x: -dval_for(x))[:6]
                    thin_ids = {x["id"] for x, _ in hole_creating(st)}
                    da, db = dval_for(pa), dval_for(pb)
                    for theirs in elite:
                        dt = dval_for(theirs)
                        if dt <= 0 or dt < max(da, db) * 1.15:
                            continue  # not a tier-break upgrade
                        pdelta2, _, _, _ = swap_delta_2for1_partner(
                            pa, pb, theirs, st["bypos"], dval_for,
                            lineup_ids, _p2_dval, _p2_lineup, _p2_ids,
                            fp)
                        if pdelta2 <= 0:
                            # Partner-fit mirror: the package can't crack
                            # their projected starting lineup after losing
                            # the elite, so the deal improves only your
                            # side — they say no.
                            p_dropped2 += 1
                            continue
                        delta, _, _, veto = swap_delta_2for1(pa, pb, theirs)
                        if veto:
                            bye_dropped2 += 1
                            continue
                        if delta <= 0:
                            continue  # fit veto: no lineup gain
                        rows2.append(show_2for1(
                            pa, pb, theirs, st["name"],
                            theirs["id"] in thin_ids, pdelta=pdelta2))
        for _, line in sorted(rows2, reverse=True)[:5]:
            print(line)
        if not rows2:
            print("  (no 2-for-1 consolidation fits: your surplus doesn't "
                  "buy an elite's lineup gain)")
        if bye_dropped2:
            print(f"  ({bye_dropped2} 2-for-1(s) vetoed: incoming elite "
                  f"would push a bye week to 4+ projected starters)")
        if p_dropped2:
            print(f"  ({p_dropped2} 2-for-1(s) dropped: package couldn't "
                  f"crack their projected starting lineup)")
        print()
    print("=== HOLE-CREATING OPTIONS (persona must price the roster cost) ===")
    if deadline_passed:
        # 2026-12-11: this section only ever priced trades ("trading
        # him leaves you with..."); post-deadline it is the same trap
        # CANDIDATE SWAPS was — header kept, rows suppressed.
        print("  (trade proposals suppressed — trade deadline "
              "passed; waivers only)")
    for mine, mp in ([] if deadline_passed else hole_creating(me)):
        if mine["id"] in onblock:
            continue  # committed to a pending offer; not shoppable
        suitors = [st["name"] for rid, st in teams.items()
                   if rid != my_rid and need_score(st).get(mp, 0) > 0]
        if suitors:
            print(f"  {mine['name']} ({mine['val']}){_itag(mine)} -> "
                  f"{', '.join(suitors)} need {mp}; "
                  f"trading him leaves you with "
                  f"{me['startable'].get(mp, 0) - 1} startable {mp}")
    print()
    # E8 weekly handcuff audit: RB-only by design (see fi.handcuff_map
    # docstring) — the handcuff is a contingent-value concept; only RB
    # backups inherit a full workload. Header text below is byte-frozen
    # (a downstream Tuesday worker parses it); the per-line rendering
    # lives in fi.render_handcuff_lines so the free->UNPROTECTED flag
    # logic is unit-testable.
    print("=== HANDCUFF LEVERAGE MAP (G6: each of your RBs' direct backup) ===")
    hm_cache = []  # stashed for the G8 clog audit
    try:
        if not nfl_depth:
            raise RuntimeError(nfl_err or "empty depth chart")
        _my_rbs = [x["id"] for x in me["bypos"].get("RB", [])]
        _rids = {str(k): v for k, v in rid2name.items()}
        _rost_ids = {str(r["roster_id"]):
                     [str(p) for p in (r.get("players") or [])]
                     for r in rosters}
        hm_cache = fi.handcuff_map(nfl_depth, _my_rbs, _rost_ids, players,
                                   _rids, my_rid)
        if not hm_cache:
            print("  (no RBs on your roster)")
        for _line in fi.render_handcuff_lines(hm_cache):
            print(_line)
    except Exception as e:  # noqa: BLE001 - snap-share fallback, then stub
        _fb = []
        try:
            for _x in me["bypos"].get("RB", [])[:6]:
                _t = (players.get(_x["id"], {}) or {}).get("team")
                if _t and nvp.get("snaps"):
                    _fb.append((_x["name"], _t,
                                fi.infer_backups_from_snaps(nvp["snaps"],
                                                            _t)))
        except Exception:  # noqa: BLE001
            _fb = []
        if _fb:
            print("  (depth-chart source thin — backups INFERRED from "
                  "snap share, not a real depth chart)")
            for _nm, _t, _backs in _fb:
                print(f"  {_nm} ({_t}): "
                      + ", ".join(f"{n} ({s} snaps/g)" for n, s, _ in _backs))
        else:
            print(f"  (unavailable: {str(e)[:100]})")
    print()
    # --- waiver wire ---
    # Free agents ranked by settings-matched FantasyCalc value, because the
    # wire is a different game by league size: an ocean in 4-team leagues
    # (replacement level is high, stream freely) and a desert in 14-team
    # leagues (only startable FAs at thin positions matter).
    # WPOS (incl. K/DEF) and HURT live at module level (ADV-FF-06).
    print("=== WAIVER WIRE ===")
    if num_teams <= 6:
        print("  small league: wire is rich — stream QB/TE/K/DEF, drop freely, "
              "never pay trade value for depth")
    else:
        print("  deep league: wire is thin — only startable FAs at thin "
              "positions matter; never drop a startable asset")
    # ADV-FF-18 helpers (_path/_pathtag/_claimtag, kickoffs, waiver
    # slot) are defined above the G1 radar (2026-12-13 hoist) — the
    # WIRE line, top-FA lines, and suggested moves share one rendering.
    fa_by_pos = {}
    for pid, p in players.items():
        if not isinstance(p, dict):
            continue
        pos = p.get("position")
        if pos not in WPOS or not p.get("active"):
            continue
        if not p.get("team"):
            continue  # no NFL team (2026-11-10: Younghoe Koo, cut
            # 2026-06-03, still `active` with team=None — and the Nov 10
            # board recommended him as a K add). A teamless player cannot
            # score, so he is never a waiver add, a top-FA line, or a
            # K/DEF bye replacement. Every waiver surface below draws
            # from this pool, so the one filter covers them all.
        if str(pid) in rostered:
            continue
        pid_s = str(pid)
        v = fval.get(pid_s, (0, 999, 999, 0, False))[0]
        inj = p.get("injury_status") or ""
        fa_by_pos.setdefault(pos, []).append(
            (v, fi.def_display_name(pid_s, players), inj, pid_s))
    for pos in WPOS:
        fa_by_pos.setdefault(pos, []).sort(reverse=True)
        def _fa_fmt(v, n, inj, pid_s):
            # K/DEF have no value feed (FantasyCalc omits them) — price by
            # FantasyPros ROS rank instead (#20); "unpriced" only when the
            # FP feed is unavailable this run.
            if pos in ("K", "DEF"):
                _r = kdef_fp.get(pid_s, (None, None))[0]
                val = f"FP-ROS #{_r}" if _r else "unpriced"
            else:
                val = fstr(pid_s, v)
            return (f"{n}({val}){_btag({'id': pid_s})}"
                    + (f"[!{inj}]" if inj else "")
                    + ("[CLAIM-PENDING]" if pid_s in claims else "")
                    + (_claimtag(pid_s) if _path(pid_s) == "claim" else "")
                    + ptag_of(pid_s) + _stream_tag(pid_s))
        top = ", ".join(_fa_fmt(v, n, inj, pid_s)
                        for v, n, inj, pid_s in fa_by_pos[pos][:4])
        print(f"  top FA {pos}: {top or '(none)'}")
    # Rising-role wire (2026-11-24 Ty Johnson lesson): free agents whose
    # last game shows a live role the value feeds haven't priced in.
    # Line only — never a suggested move, never a veto. The top-4 FAs at
    # each position are already surfaced above, so they are excluded
    # here (top-1 only was the first cut — the Nov 25 live pin caught
    # Ja'Kobi Lane, a top-4 FA WR, duplicating onto the line).
    _top_fa_sids = {pid_s for _p in WPOS
                    for (_, _, _, pid_s) in fa_by_pos.get(_p, [])[:4]}
    _rising = rising_role_wire(nfl_usage, nfl_week, sid_of_nkey, players,
                               rostered, claims, _top_fa_sids)
    if _rising:
        def _rr_fmt(r):
            _v = fval.get(r["sid"], (0, 999, 999, 0, False))[0]
            _inj = ((players.get(r["sid"], {}) or {})
                    .get("injury_status") or "")
            return (f"{r['name']} ({r['pos']},{r['team']}) "
                    f"{r['last_touches']:.0f} touches, "
                    f"{r['last_pts']:.1f} PPR W{r['last_week']} — "
                    f"FC {fstr(r['sid'], _v)}"
                    + (f"[!{_inj}]" if _inj else "")
                    + _pathtag(_path(r["sid"]), r["sid"])
                    + ptag_of(r["sid"]))
        print("  rising role (last game ≥8 touches and ≥8 PPR — role the "
              "value feeds haven't priced in): "
              + "; ".join(_rr_fmt(r) for r in _rising))
    # G3: trending velocity — exactly ONE Sleeper call per scan; velocity
    # is derived from our own timestamped snapshot history (this scan's
    # 24h adds vs adds over the gap since the previous scan).
    _vel_rows = []
    try:
        _counts = {str(t.get("player_id")): t.get("count") or 0
                   for t in fi.fetch_trending()}
        _snaps = fi.load_trend_snapshots()
        _prev = _snaps[-1] if _snaps else None
        fi.save_trend_snapshot(_counts)
        _vel_rows = fi.trending_velocity(_counts, _prev, players, rostered)
    except Exception:
        pass
    tfa = []
    for _row in _vel_rows:
        if _row["pos"] not in WPOS:
            continue
        _pid = _row["sid"]
        v = fval.get(_pid, (0, 999, 999, 0, False))[0]
        inj = (players.get(_pid, {}) or {}).get("injury_status") or ""
        _vel = (f"x{_row['accel']} vs {_row['base']} {_row['tag']}"
                if _row["accel"] is not None else "NEW")
        tfa.append(
            f"{_row['name']}({fstr(_pid, v)},+{_row['c24']}/24h,{_vel})"
            + (f"[!{inj}]" if inj in HURT else "")
            + ("[CLAIM-PENDING]" if _pid in claims else ""))
        if len(tfa) >= 8:
            break
    print(f"  trending velocity (Sleeper-wide adds, 24h vs previous scan): "
          f"{', '.join(tfa) if tfa else '(unavailable this run)'}")
    bench = []
    for p in eff_slots:
        bench.extend(me["bypos"].get(p, [])[eff_slots[p]:])
    bench.sort(key=lambda x: x["val"])
    # (ADV-FF-18 helpers _path/_pathtag/_claimtag are defined above the
    # G1 radar — the WIRE line, top-FA lines, and moves share them.)

    # Pending waiver claims (chat-driven pending_claims.md — pending claims
    # are invisible to the Sleeper API, so without this the board
    # re-recommends players he already filed for, as it did with Chase
    # 2026-10-13..16). Claimed players are never re-recommended as ADDs
    # below; each claim's live resolution prints here so chat can settle
    # the registry row (the board never edits the registry itself).
    if claims:
        print("=== PENDING CLAIMS (your open claims — already filed, never re-recommended) ===")
        for _cid, _c in claims.items():
            _res, _who = claim_resolution(_cid, my_rid, owner_of, rid2name)
            _lg = f" [{_c['league']}]" if _c["league"] else ""
            if _res == "cleared":
                print(f"  {_c['name']} ({_c['pos']}): claim CLEARED — "
                      f"on your roster{_lg}")
            elif _res == "failed":
                print(f"  {_c['name']} ({_c['pos']}): claim FAILED — "
                      f"now on {_who}'s roster{_lg}")
            else:
                if claim_is_stale(
                        _c["date"],
                        datetime.now(ZoneInfo("America/Los_Angeles")).date()):
                    print(f"  {_c['name']} ({_c['pos']}): filed {_c['date']} — "
                          f"STALE (past a full waiver cycle, still a free "
                          f"agent): the claim likely lapsed or was withdrawn "
                          f"— resolve the registry row; the ADD stays "
                          f"suppressed until then"
                          + (_lg if _lg else "")
                          + (f" ({_c['notes']})" if _c["notes"] else ""))
                    continue
                _eta = claim_eta(_cid, recent_drops, _clear_days, _clear_lbl,
                                 _now_ms, _kickoffs, _team(_cid),
                                 _run_minute)
                print(f"  {_c['name']} ({_c['pos']}): filed {_c['date']} — "
                      f"expected {_eta}, burns #{_waiver_slot}"
                      + (_lg if _lg else "")
                      + (f" ({_c['notes']})" if _c["notes"] else ""))
        print()

    # Wesley's chat-stated plans (chat-driven planned_moves.md). The board
    # never edits the registry — chat marks rows resolved — and it never
    # silently switches a planned drop: each open plan prints with its live
    # status, and a suggested move that deviates from a plan carries a
    # PLAN NOTE on the move line (Oct 16-18 Sadiq lesson: the plan was DROP
    # McLaughlin, the board suggested DROP Perine without saying so).
    if plans:
        print("=== PLANNED MOVES (your stated plans — engine notes deviations, never edits) ===")
        _my_ids = set()
        for _r in rosters:
            if str(_r.get("owner_id")) == str(a.me):
                _my_ids = {str(p) for p in (_r.get("players") or [])}
                _my_ids |= {str(p) for p in (_r.get("reserve") or [])}
                break
        for _aid, _p in plans.items():
            _st, _ex = plan_status(_aid, _p, _my_ids, owner_of, my_rid,
                                   rid2name)
            _lg = f" [{_p['league']}]" if _p["league"] else ""
            _cond = f" — if: {_p['condition']}" if _p["condition"] else ""
            if _st == "executed":
                _st_txt = "EXECUTED (ADD on your roster — chat can resolve)"
            elif _st == "failed":
                _st_txt = f"FAILED — ADD now on {_ex}'s roster"
            elif _st == "stale":
                _st_txt = f"STALE — {_ex} (re-plan the drop)"
            else:
                _st_txt = "OPEN"
            print(f"  ADD {_p['add_name']} ({_p['add_pos']}) / "
                  f"DROP {_p['drop_name']} ({_p['drop_pos']}) — "
                  f"planned {_p['date']}{_cond}: {_st_txt}"
                  + (_lg if _lg else "")
                  + (f" ({_p['notes']})" if _p["notes"] else ""))
        print()

    # Wesley's protected holds (chat-driven protected_holds.md). A held
    # player is never named as a waiver DROP — the G8 protected set
    # below already excludes him from the drop pool and DROP CANDIDATES.
    # The section prints the live status so chat can settle the row when
    # the hold is released or the player leaves the roster (the board
    # never edits the registry itself).
    if holds:
        print("=== PROTECTED HOLDS (your stated holds — never named as a waiver DROP) ===")
        for _hid, _h in holds.items():
            _howner = owner_of.get(str(_hid))
            _hlg = f" [{_h['league']}]" if _h["league"] else ""
            if _howner is None:
                _hst = "GONE — no longer on any roster (resolve the registry row)"
            elif str(_howner) == str(my_rid):
                _hst = "HOLDING — on your roster"
            else:
                _hst = (f"GONE — now on "
                        f"{rid2name.get(int(_howner), '?')}'s roster "
                        f"(resolve the registry row)")
            print(f"  {_h['name']} ({_h['pos']}): held since {_h['date']} — {_hst}"
                  + (_hlg if _hlg else "")
                  + (f" ({_h['reason']})" if _h["reason"] else ""))
        print()

    # E14 follow-up: slot math must be known BEFORE suggestions emit — on a
    # FULL roster the DROP must be an active player, since dropping an
    # IR/reserve occupant frees no active bench slot.
    _my = next((r for r in rosters if r.get("owner_id") == a.me), None)
    _sm = slot_math(_my, rp, ir_slots)
    # G8 unification: the waiver suggestion engine must not name as a
    # DROP the same players the G8 clog audit protects (handcuff /
    # hurt-starter backup / rising usage / on-block). The audit
    # recomputes these sets for display below; this is the same
    # membership, applied to the drop pool before suggestions emit.
    # The last-game role shield (G1 add-on) is included: a bench player
    # whose most recent game shows a live role (touches/snap) is not a
    # safe drop even when his season average and FC value are ~zero
    # (2026-10-19 Perine post-mortem).
    # K/DEF keep their own pool (G6 is RB-only, G1 never flags K/DEF).
    # 2026-12-03: week-aware drop protection — a ROS bench player can
    # still be THIS week's starter when a ROS starter is on bye or hurt
    # (Dec 1: Ty Johnson was the W13 RB2 only because Henry/Jeanty were
    # on bye, and the board named him as a waiver DROP). This week's
    # starters are protected from the drop pool, so no suggested move,
    # stash move, or G8 DROP CANDIDATE costs a starting slot this week.
    # The ADD at the same position would refill the slot in theory, but
    # the pool is shared across positions and the ADD may himself be on
    # bye — protect first; the next-cheapest drop is the safe spend.
    # ROS starters are excluded: they were never droppable bench, and
    # this set is only the bench players who start this week.
    try:
        _tw_lineup = this_week_lineup_ids(
            me["bypos"], eff_slots, flex_slots,
            lambda sid: (fp.get(str(sid)) or (None,))[0],
            _inj_of, nfl_week)
        _tw_starters = {str(x["id"]) for x in _tw_lineup
                        if str(x["id"]) not in my_lineup_ids}
    except Exception:  # noqa: BLE001 — degrade to no week protection
        _tw_starters = set()
    # 2026-12-17: insurance cover (wire rule 8 mirror) — bench cover
    # for my own injured projected starter who absorbed the role.
    # Last-game role from nflverse usage, keyed to Sleeper ids; no
    # games floor here (Pacheco's DET usage row has 1 game, which is
    # exactly why the recent-role shield missed him).
    _insurance = {}
    _contingent = {}
    try:
        _last_role = {}
        for _nk, _u in (nfl_usage or {}).items():
            _sid = sid_of_nkey(_nk)
            if _sid:
                _last_role[str(_sid)] = {
                    "week": _u.get("last_week") or 0,
                    "touches": _u.get("last_touches") or 0,
                    "snap": _u.get("last_snap") or 0}
        _insurance = insurance_cover(bench, my_lineup, players,
                                     _last_role, nfl_week)
        # 2026-12-24: contingent bench (wire rule 8 mirror) — same
        # absorbed-heir evidence, injured starter on another roster.
        _my_roster_ids = set()
        for _r in rosters:
            if _r.get("owner_id") == a.me:
                _my_roster_ids = {str(p) for p in
                                  (_r.get("players") or [])}
                _my_roster_ids |= {str(p) for p in
                                   (_r.get("reserve") or [])}
                break
        _contingent = contingent_bench(bench, _my_roster_ids, players,
                                       _last_role, nfl_week)
    except Exception:  # noqa: BLE001 — degrade to no insurance set
        _insurance = {}
        _contingent = {}
    try:
        _prot = {b["sid"] for h in hm_cache for b in h["backups"]
                 if b.get("status") == "mine" and b.get("sid")}
        for _b in bench:
            for _s in my_lineup:
                if (_s["pos"] == _b["pos"] and _s["val"] > _b["val"]
                        and ((players.get(_s["id"], {}) or {})
                             .get("injury_status") or "") in HURT):
                    _prot.add(str(_b["id"]))
                    break
        _prot |= {str(s) for s in buy_low_sids}
        _prot |= {str(s) for s in recent_sids}
        _prot |= {str(s) for s in onblock}
        # 2026-11-21: a held player (chat-driven protected_holds.md) is
        # never a waiver DROP — same protection as on-block, same set,
        # so the suggested moves and the clog audit below still agree.
        _prot |= set(holds)
        # 2026-12-03: this week's starters (bye/injury cover) — same set,
        # same agreement with the clog audit below.
        _prot |= _tw_starters
        # 2026-12-17: insurance cover — dropping him strands the
        # injured starter's slot and hands the heir to the opponent
        # (Dec 13 Johnston shape, self-inflicted). Same set, same
        # agreement with the clog audit below.
        _prot |= set(_insurance)
        # 2026-12-24: an UNPRICED contingent (val<=0 — Bigsby at FC 0
        # Dec 24) is excluded like insurance: the x1.5 raised bar
        # prices nothing at zero, and unpriced is not droppable. A
        # priced contingent stays in the pool behind the raised bar
        # (mult below) and the flag, same as the wire board.
        _bench_val = {str(_b["id"]): (_b.get("val") or 0)
                      for _b in bench}
        _prot |= {s for s in _contingent
                  if _bench_val.get(s, 0) <= 0}
    except Exception:  # noqa: BLE001 — degrade to the old legal-only pool
        _prot = set()
    # 2026-11-15: a duplicate K/DEF is the cheapest drop on the roster,
    # but the pool above is built from the QB/RB/WR/TE bench only — a
    # second kicker could never be named as a DROP. The same set feeds
    # the G8 clog audit below, so the two sections still agree on who
    # is droppable.
    _dup_kdef = set()
    for _pos in ("K", "DEF"):
        _dup_kdef |= set(duplicate_kdef_drops(
            me["bypos"].get(_pos, []), kdef_fp, players, kdef_byes,
            nfl_week, lineup_ids=my_lineup_ids))
    # 2026-11-18: divergence-aware drop pool — a bench player flagged
    # CALC HIGHER carries a stale-high FantasyCalc number, so the raw
    # value shields him from being the DROP while a healthy, cheaper
    # player is offered instead (Nov 17 WW: Maye 2158, out indefinitely
    # with no Sleeper designation yet, while Mahomes 2150 was the drop).
    # The ECR-implied value (FantasyCalc value at the ECR rank) is the
    # calibrated discount — same feeds, same >=12-spot gate, same HURT
    # veto as the divergence section. K/DEF have no FC value and no ECR
    # in fp, so they adjust to nothing; an empty fp degrades to no-op.
    _rank_value = {}
    for _fv in fval.values():
        if _fv[2] and _fv[2] < 999 and _fv[0]:
            _rank_value.setdefault(_fv[2], _fv[0])
    _div_adj = {}
    for _b in bench:
        _av = divergence_adjusted_value(_b["id"], fp, fval, players,
                                        _rank_value)
        if _av is not None:
            _div_adj[str(_b["id"])] = _av
    _drop_pool = waiver_drop_pool(
        bench, _sm["reserve_ids"], _sm["drop_needed"], _prot,
        extra=[b for _pos in ("K", "DEF")
               for b in me["bypos"].get(_pos, [])
               if str(b["id"]) in _dup_kdef],
        adj=_div_adj,
        mult={s: CONTINGENT_MULT for s in _contingent})

    sug = []
    _claimed_skipped = 0  # pending-claim registry: never re-recommend an ADD
    _cliff_skipped = 0  # snap-cliff veto (2026-12-01 Dobbins lesson): never
    # suggest adding a top FA whose last-game role collapsed
    for pos in WPOS:
        if not fa_by_pos.get(pos):
            continue
        if pos in ("K", "DEF"):
            # ADV-FF-06 + #20: the natural drop for a K/DEF add is your
            # current unit at that position, not a QB/RB/WR/TE bench
            # player. K/DEF have no FantasyCalc value feed (always 0), so
            # this branch used to sit below the `fav <= 0` gate — which made
            # it unreachable forever, including the forced-replacement
            # path. It is priced by FantasyPros ROS rank instead. An injured
            # top FA must not kill the whole position, so the top HEALTHY
            # FA is the candidate. The drop pool honors the FULL-roster rule
            # (reserve occupants can't free an active slot).
            mine = legal_drops(sorted(me["bypos"].get(pos, []),
                                      key=lambda x: x["val"]),
                               _sm["reserve_ids"], _sm["drop_needed"])
            _hfa = next(((v, n, i, s) for v, n, i, s
                         in fa_by_pos[pos] if i not in HURT), None)
            if not mine:
                # 2026-12-08: no unit rostered at all — an empty slot
                # scores zero every week until filled, but the branch
                # below needs a current unit to compare against, so it
                # stayed silent (Wesley had no kicker after dropping
                # McManus Dec 7). Forced add, same pick as the bye
                # replacement; the DROP is the cheapest droppable
                # bench player when the roster is FULL.
                _rep_e, _claimed_e = kdef_empty_slot_pick(
                    fa_by_pos[pos], claims, nfl_week, kdef_fp, kdef_byes)
                _claimed_skipped += _claimed_e
                if _rep_e:
                    _, _fan_e, _, _fapid_e = _rep_e
                    _pe = _path(_fapid_e)
                    _empty = (f"you have no {pos} rostered "
                              f"(empty slot scores zero)")
                    if not _sm["drop_needed"]:
                        _ln = (f"  ADD {_fan_e} ({pos}) — {_empty}; "
                               f"no drop needed (open bench slot)"
                               + _pathtag(_pe, _fapid_e)
                               + _stream_tag(_fapid_e))
                        sug.append((0, 0, 0, True, _fapid_e, _pe,
                                    attach_plan_note(_ln, _fapid_e,
                                                     None, plans)))
                    elif _drop_pool:
                        _dp_e = _drop_pool[0]
                        _creates_e = creates_coverage_gap(
                            pos, _dp_e, me["bypos"], base_slots,
                            flex_slots, _inj_of, num_teams, is_sf,
                            _cov_gap_poses)
                        _creates_tag_e = "".join(
                            f" [CREATES {p} COVERAGE GAP]"
                            for p in _creates_e)
                        _ln = (f"  ADD {_fan_e} ({pos}) / "
                               f"DROP {_dp_e['name']} "
                               f"({_dp_e['pos']},{_dp_e['val']}) — "
                               f"{_empty}"
                               + _pathtag(_pe, _fapid_e)
                               + _stream_tag(_fapid_e)
                               + _creates_tag_e
                               + div_adjust_tag(_dp_e)
                               + contingent_tag(_dp_e, _contingent))
                        sug.append((0, 0,
                                    _dp_e.get("dval", _dp_e["val"]),
                                    True, _fapid_e, _pe,
                                    attach_plan_note(_ln, _fapid_e,
                                                     _dp_e["id"], plans)))
                    else:
                        _ln = (f"  ADD {_fan_e} ({pos}) — {_empty}; "
                               f"roster FULL and no droppable bench — "
                               f"a drop is required first"
                               + _pathtag(_pe, _fapid_e)
                               + _stream_tag(_fapid_e))
                        sug.append((0, 0, 0, True, _fapid_e, _pe,
                                    attach_plan_note(_ln, _fapid_e,
                                                     None, plans)))
            elif _hfa:
                _, _fan, _, _fapid = _hfa
                # The current unit is the keeper (best FP-ROS rank),
                # not roster order: K/DEF carry no FantasyCalc value,
                # so the val sort above is a no-op and mine[0] was
                # whichever unit happened to be listed first.
                cur = kdef_keeper(mine, kdef_fp)
                cur_inj = ((players.get(cur["id"], {}) or {})
                           .get("injury_status") or "")
                # 2026-12-09: a healthy non-bye duplicate already covers
                # a hurt/on-bye keeper (Bass for Aubrey's W14 bye) — the
                # slot is not scoring zero, so no forced replacement.
                _cover = kdef_cover(mine, cur["id"], players,
                                    kdef_byes, nfl_week)
                if _fapid in claims and not (
                        kdef_byes.get(cur["id"]) == nfl_week
                        and not _cover):
                    # pending-claim registry (Oct 13-16 Chase lesson): he
                    # already filed for this player — never re-recommend.
                    # Exempt when his current unit is on bye this week
                    # with no cover: the bye replacement is picked
                    # independently of the top FA below, and its own
                    # claim status is checked in the bye branch.
                    _claimed_skipped += 1
                    continue
                _p = _path(_fapid)
                if cur_inj in HURT and not _cover:
                    # forced replacement: a hurt starter must be replaced —
                    # edge is 0 but NF-01 never flags a forced move
                    _ln = (f"  ADD {_fan} ({pos}) / "
                           f"DROP {cur['name']} ({pos}) — "
                           f"your {pos} is {cur_inj}"
                           + _pathtag(_p, _fapid)
                           + on_bye_this_week_tag(kdef_byes.get(_fapid),
                                                  nfl_week)
                           + _stream_tag(_fapid))
                    sug.append((0, 0, cur["val"], True, _fapid, _p,
                                attach_plan_note(_ln, _fapid, cur["id"],
                                                 plans)))
                elif kdef_byes.get(cur["id"]) == nfl_week and not _cover:
                    # #30: a K/DEF on bye scores zero but is neither hurt
                    # nor a decisive-upgrade case, so the old code stayed
                    # silent (the Oct 23 JAX Week-7 bye was handled by
                    # hand). Forced replacement: the best healthy FA who
                    # is NOT on bye this week, any rank. No fall-through
                    # to the upgrade gate — a bye-week FA scores zero too.
                    _rep = kdef_bye_replacement(fa_by_pos[pos], nfl_week,
                                                kdef_fp, kdef_byes)
                    if _rep and _rep[3] not in claims:
                        _, _fan_b, _, _fapid_b = _rep
                        _pb = _path(_fapid_b)
                        _ln = (f"  ADD {_fan_b} ({pos}) / "
                               f"DROP {cur['name']} ({pos}) — "
                               f"your {pos} is on bye W{nfl_week} "
                               f"(scores zero)"
                               + _pathtag(_pb, _fapid_b)
                               + _stream_tag(_fapid_b))
                        sug.append((0, 0, cur["val"], True, _fapid_b, _pb,
                                    attach_plan_note(_ln, _fapid_b,
                                                     cur["id"], plans)))
                    elif _rep:
                        _claimed_skipped += 1
                elif cur_inj in HURT or kdef_byes.get(cur["id"]) == nfl_week:
                    # Keeper hurt/on bye but covered (2026-12-09): the
                    # duplicate starts this week. No forced move, and no
                    # fall-through to the upgrade gate either — that
                    # gate drops the keeper, the exact trap avoided.
                    pass
                else:
                    _fa_rank = kdef_fp.get(_fapid, (None, None))[0]
                    _cur_rank = kdef_fp.get(cur["id"], (None, None))[0]
                    if kdef_upgrade_suggests(_fa_rank, _cur_rank):
                        # dropv 0: unpriced on both sides, so NF-01's
                        # scarce-slot veto (edge < X * dropv) can't fire —
                        # a decisive top-12 upgrade is never a thin spend.
                        # The rank-delta edge joins the hold-vs-spend
                        # median; K/DEF upgrades are rare enough not to
                        # move it.
                        _ln = (f"  ADD {_fan} ({pos},FP-ROS #{_fa_rank}) / "
                               f"DROP {cur['name']} ({pos},FP-ROS #{_cur_rank})"
                               + _pathtag(_p, _fapid)
                               + on_bye_this_week_tag(kdef_byes.get(_fapid),
                                                      nfl_week)
                               + _stream_tag(_fapid))
                        sug.append((_cur_rank - _fa_rank, 0, 0, False,
                                    _fapid, _p,
                                    attach_plan_note(_ln, _fapid, cur["id"],
                                                     plans)))
            continue
        # 2026-12-02 fall-through: the top FA is often blocked (HURT /
        # snap-collapsed / claim-pending) while the #2 is a live add —
        # A.J. Brown IR hid Brandon Aiyuk (249, +249/30d) at WR today.
        # pick_waiver_candidate returns the first candidate that passes
        # every veto (same vetoes, same order); skip counts feed the
        # notes below.
        _cand, _n_cliff, _n_claimed = pick_waiver_candidate(
            fa_by_pos[pos], claims, nfl_usage, nkey_of_pid, nfl_week)
        _cliff_skipped += _n_cliff
        _claimed_skipped += _n_claimed
        if _cand is None:
            continue
        fav, fan, fainj, fapid = _cand
        for b in _drop_pool:
            _dv = b.get("dval", b["val"])
            if fav > _dv * CHURN_THRESHOLD:
                _p = _path(fapid)
                # Coverage-gap close: an ADD at an uncovered position is
                # worth more than the raw edge — a second TE turns a
                # forced-zero risk into a real bench option. The tag only
                # fires when the drop isn't at the same position (a TE-for-
                # TE swap closes nothing).
                _closes = (f" [closes {pos} coverage gap]"
                           if closes_coverage_gap(pos, b["pos"],
                                                  _cov_gap_poses)
                           else "")
                # Creates-gap mirror (2026-11-20): the DROP can strand
                # a slot the audit protects — tag only, never a veto.
                # The persona decides, but it must see the cost.
                _creates = creates_coverage_gap(
                    pos, b, me["bypos"], base_slots, flex_slots,
                    _inj_of, num_teams, is_sf, _cov_gap_poses)
                _creates_tag = "".join(
                    f" [CREATES {p} COVERAGE GAP]" for p in _creates)
                _ln = (f"  ADD {fan} ({pos},{fstr(fapid, fav)})"
                       f"{ptag_of(fapid)} / "
                       f"DROP {b['name']} ({b['pos']},{b['val']})"
                       + _pathtag(_p, fapid) + _closes + _creates_tag
                       + on_bye_this_week_tag(
                           fp.get(fapid, (None, None, None))[0], nfl_week)
                       + div_adjust_tag(b)
                       + contingent_tag(b, _contingent))
                sug.append((fav - _dv, fav, _dv, False, fapid,
                            _p,
                            attach_plan_note(_ln, fapid, b["id"], plans)))
                break
    # Forced moves (hurt / bye / empty-slot K/DEF) sort first: they
    # carry edge 0, and edge-desc alone could push a zero-scoring slot
    # off the printed top-5 behind ordinary value churn.
    sug.sort(key=lambda t: (t[3], t[0]), reverse=True)
    # E14: validate slot arithmetic before emitting — the 9/23 Rodgers
    # "no drop needed" advice was built on a bad roster read (Pacheco was
    # already in reserve; the roster was full). Live counts, not memory.
    # (_sm computed above, before suggestion generation.)
    _res_names = ", ".join(pname(p) for p in _sm["reserve_ids"]) or "—"
    _slot_state = ("FULL: every ADD needs a DROP" if _sm["drop_needed"]
                   else (f"{_sm['bench_max'] - _sm['active']} open bench "
                         "slot(s): adds need no drop"))
    print(f"  slot check: active {_sm['active']}/{_sm['bench_max']} — "
          f"{_slot_state} | IR: {_res_names} ({len(_sm['reserve_ids'])}/"
          f"{_sm['ir_slots']} used, {_sm['ir_open']} open)")
    print("  suggested moves:")
    for _, _, _, _, _, _, line in sug[:5]:
        print(line)
    if _claimed_skipped:
        print(f"  ({_claimed_skipped} claim-pending player(s) skipped: "
              f"already claimed)")
    if _cliff_skipped:
        print(f"  ({_cliff_skipped} snap-collapsed FA(s) skipped: role "
              f"gone last game)")
    if _tw_starters:
        _tw_names = ", ".join(pname(s) for s in sorted(
            _tw_starters, key=lambda s: pname(s)))
        print(f"  ({len(_tw_starters)} this-week starter(s) protected "
              f"from DROP: {_tw_names} — they start this week on "
              f"bye/injury cover)")
    if not sug:
        print("  (no FA beats your droppable bench)")
    print("  roster-clog audit (G8: bench by contingent value, low = droppable):")
    try:
        _ball = []
        for _pos, _lst in me["bypos"].items():
            if _pos not in ("QB", "RB", "WR", "TE", "K", "DEF"):
                continue
            for _b in _lst:
                if _b["id"] in my_lineup_ids:
                    continue  # starters aren't clog
                _bp = players.get(_b["id"], {}) or {}
                _ball.append({"sid": _b["id"], "name": _b["name"],
                              "pos": _b["pos"], "val": _b["val"],
                              "inj": _bp.get("injury_status") or ""})
        _hcuff = {b["sid"] for h in hm_cache for b in h["backups"]
                  if b.get("status") == "mine" and b.get("sid")}
        _ahead = {}
        for _b in _ball:
            for _s in my_lineup:
                if _s["pos"] == _b["pos"] and _s["val"] > _b["val"]:
                    _si = ((players.get(_s["id"], {}) or {})
                           .get("injury_status") or "")
                    if _si in HURT:
                        _ahead[_b["sid"]] = True
                        break
        _ranked, _drops = fi.clog_audit(
            _ball, handcuff_of=_hcuff, ahead_out=_ahead,
            rising={s: True for s in (buy_low_sids | recent_sids)},
            onblock=set(onblock) | set(holds) | set(_insurance),
            droppable_unpriced=_dup_kdef, this_week=_tw_starters,
            contingent=set(_contingent))
        # Print the FULL ranking, not the cheapest 6 (2026-12-17):
        # the DROP CANDIDATE / held player can rank below six val-0
        # bench lines (Pacheco did), and a named drop with no clog
        # line above it hides why he is droppable — or protected.
        for _r in _ranked:
            _tags = ("[handcuff]" if _r["sid"] in _hcuff else "") + \
                    ("[ahead-out]" if _r["sid"] in _ahead else "") + \
                    ("[rising]" if _r["sid"] in buy_low_sids else "") + \
                    ("[recent-role]" if _r["sid"] in recent_sids else "") + \
                    ("[hold]" if _r["sid"] in holds else "") + \
                    (f"[insurance: cover for {_insurance[_r['sid']]}]"
                     if _r["sid"] in _insurance else "") + \
                    (f"[contingent: heir to {_contingent[_r['sid']]}]"
                     if _r["sid"] in _contingent else "") + \
                    ("[starts-this-week]" if _r.get("this_week") else "")
            # 2026-11-07: clog lines carry the same [!STATUS] tag as
            # the roster / radar lines — the ranked dicts already carry
            # each player's designation in "inj". Tag only, never a
            # veto or a reselection.
            _it = injury_tag(_r.get("inj") or "")
            print(f"    {_r['name']} ({_r['pos']},{_r['val']} -> "
                  f"contingent {_r['contingent']}){_it}{_tags}")
        if _drops:
            _drop_txt = ", ".join(
                f"{_r['name']}{injury_tag(_r.get('inj') or '')}"
                + (f" [CONTINGENT — heir to {_contingent[_r['sid']]}]"
                   if _r["sid"] in _contingent else "")
                for _r in _ranked if _r["name"] in _drops)
            print(f"    DROP CANDIDATES: {_drop_txt}")
    except Exception as e:  # noqa: BLE001
        print(f"    (unavailable: {str(e)[:100]})")
    # --- NF-01: waiver priority cost ---
    slot = _waiver_slot  # computed above (ADV-FF-18 needs it for CLAIM tags)
    print()
    print("=== WAIVER PRIORITY COST ===")
    if slot is None:
        print("  (waiver slot unknown: Wesley's roster not found)")
    else:
        scarce = slot <= SCARCE_SLOT_CUTOFF
        print(f"  {league.get('name')} waiver slot: {slot} of {num_teams}"
              + (" — SCARCE" if scarce else ""))
        # Oct 27 lesson: the live slot above is post-spend order, not
        # the order Monday claims run under. Both leagues run
        # waiver_type=1 (reverse standings, reset weekly), so print the
        # standings-derived reset order alongside when it differs —
        # the Oct 27 board's bare "14/14" was cited as his priority
        # before the standings correction (11/14) caught it.
        if (league.get("settings") or {}).get("waiver_type") == 1:
            _reset = reset_waiver_priority(rosters, a.me)
            if _reset is not None and _reset != slot:
                print(f"  weekly reset order (reverse standings): "
                      f"#{_reset} of {num_teams} — live #{slot} is "
                      f"post-spend order, reset weekly")
        v_edges = [e for e, _, _, forced, _, _, _ in sug if not forced]
        typical = (sorted(v_edges)[len(v_edges) // 2] if v_edges
                   else TYPICAL_EDGE_FALLBACK)
        p, hv = hold_value(slot, num_teams, typical)
        print(f"  hold-vs-spend: P(better target emerges before the weekly "
              f"run ({_clear_lbl})) = {p:.2f} x typical edge {typical:.1f} "
              f"-> hold value {hv:.1f}")
        print(f"    (P = {BASE_EMERGE} base x "
              f"{slot_scarcity(slot, num_teams):.2f} slot scarcity x "
              f"{wire_richness(num_teams):.1f} wire richness)")
        if not sug:
            print("  (no suggested moves to price)")
        for edge, _, dropv, forced, _, path, line in sug[:5]:
            if path == "fa":
                # Wesley's 9/23 ruling: price priority only when a claim
                # is actually required — FA-now adds cost nothing.
                print(f"{line}\n    -> FA NOW: no priority cost")
                continue
            verdict = slot_verdict(edge, dropv, slot, num_teams, forced)
            if verdict:
                print(f"{line}\n    -> {verdict}")
            elif forced:
                print(f"{line} (forced replacement: spend regardless)")
            else:
                print(f"{line} (edge {edge:.1f} vs hold {hv:.1f}: "
                      "spend justified)")
    # --- E15: IR stash hunt — scan the wire for IR-return candidates ---
    # Deliberate exception to the injury veto: these players are added
    # PRECISELY because they're injured, to stash in the IR slot.
    # Gating: suppressed in the 4-team league and after the trade
    # deadline; watchlist-only when IR is full; ADD/DROP when a slot is
    # open. The DROP draws from the same G8-protected pool as the waiver
    # suggestions, so the sections never disagree on who is droppable.
    _stash_mode = fi.ir_stash_mode(num_teams, nfl_week, trade_dl,
                                    _sm["ir_open"], _sm["ir_slots"])
    if _stash_mode != "suppress":
        print()
        print("=== IR STASH HUNT (E15: injured free agents worth stashing) ===")
        _stashes = fi.ir_stash_candidates(players, fval, rostered)
        if not _stashes:
            print("  (no IR/Out free agent clears the value bar this week)")
        if _stash_mode == "watchlist":
            print("  IR full — stash needs a player to return first "
                  "(watchlist only)")
        for _c in _stashes:
            _tc = _c.get("trend_class") or ""
            if _tc == "cratering":
                # Engine-enforced trend discipline (layer 10): the market
                # is moving away — watchlist only, never an ADD/DROP.
                print(f"  {_c['name']} ({_c['pos']},{_c['team']}) "
                      f"[!{_c['flag']}] — priced "
                      f"{fstr(_c['sid'], _c['value'])} but 30-day trend "
                      f"{int(_c['trend']):+} (cratering — market is moving "
                      f"away; watchlist only, no ADD)")
            else:
                print(f"  {_c['name']} ({_c['pos']},{_c['team']}) "
                      f"[!{_c['flag']}] — priced "
                      f"{fstr(_c['sid'], _c['value'])} despite {_c['flag']} — "
                      f"market still prices a return; verify timeline in "
                      f"beat reports before adding")
            if not fi.stash_emit_add(_c, _stash_mode):
                continue
            _sp = _path(_c["sid"])
            if not _sm["drop_needed"]:
                print(f"  ADD {_c['name']} ({_c['pos']}) — IR stash, move "
                      f"to IR on add; no drop needed (open bench slot)"
                      + _pathtag(_sp, _c["sid"]))
            elif _drop_pool:
                _dp = _drop_pool[0]
                # Same creates-gap mirror as the suggested moves: the
                # stash ADD goes to IR, so it adds no active cover —
                # add_pos None. (2026-11-20)
                _creates = creates_coverage_gap(
                    None, _dp, me["bypos"], base_slots, flex_slots,
                    _inj_of, num_teams, is_sf, _cov_gap_poses)
                _creates_tag = "".join(
                    f" [CREATES {p} COVERAGE GAP]" for p in _creates)
                print(f"  ADD {_c['name']} ({_c['pos']}) / "
                      f"DROP {_dp['name']} ({_dp['pos']},{_dp['val']})"
                      f"{div_adjust_tag(_dp)}"
                      f"{contingent_tag(_dp, _contingent)}"
                      f"{_creates_tag} — "
                      f"IR stash, move to IR on add" + _pathtag(_sp, _c["sid"]))
            else:
                print("  (no droppable bench — no stash move)")
    print()
    print("(Persona applies judgment on top: roster-context vetoes, "
          "both-sides motivation, market comps above.)")
    for rid, st in teams.items():
        if rid == my_rid:
            continue
        t_need = need_score(st)
if __name__ == "__main__":
    sys.exit(main())
