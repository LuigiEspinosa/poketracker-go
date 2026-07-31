"""Parser-drought alarm fixtures for bot/parser.py (story 2.5, PARSE-02).

Offline and DB-free like the rest of the suite. The clock is injected the same
way received_at is, so every window assertion here is deterministic - no sleep,
no wall-clock, no flake.

Scope note, stated once for the whole file: 02.5 owns the constants and the
decision logic. Turning the WARNING this emits into a Sentry event is Epic 4 -
04.1 initialises sentry_sdk with its logging integration and supplies the
service: bot tag, and 04.5 re-asserts the alarm path against a running bot. The
epic's dev-session verification (feed 11 messages to the live bot, watch Sentry)
is not executable here and is not claimed.
"""

import logging
from datetime import datetime, timedelta, timezone

from parser import (
    DROUGHT_MIN_ELAPSED_SECONDS,
    DROUGHT_MIN_MESSAGES,
    DROUGHT_WINDOW_SECONDS,
    ParserDroughtTracker,
    parse_message,
)

POKEMON_MAP = {"gastly": 92, "raichu": 26, "pikachu": 25, "medicham": 308}

T0 = datetime(2026, 7, 31, 12, 0, 0, tzinfo=timezone.utc)

# One message a minute, so DROUGHT_MIN_MESSAGES + 1 of them span exactly
# DROUGHT_MIN_ELAPSED_SECONDS and clear the elapsed floor on the last one. The
# floor is measured from the start of the failing streak, so this is the
# slowest cadence that still alarms on the 11th message rather than later.
STEP = timedelta(seconds=DROUGHT_MIN_ELAPSED_SECONDS // DROUGHT_MIN_MESSAGES)


def droughts_in(caplog):
    """The parser_drought records, matched structurally on event_name rather
    than by substring-matching the message text (house style, 2.4)."""
    return [r for r in caplog.records if getattr(r, "event_name", None) == "parser_drought"]


def feed_unparsed(tracker, count, start=T0, step=STEP):
    """Record `count` unparsed messages, one step apart. Returns every result."""
    return [tracker.record(parsed=False, now=start + step * i) for i in range(count)]


# --- (a) the strict threshold -------------------------------------------


def test_a_exactly_min_messages_does_not_alarm(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    results = feed_unparsed(tracker, DROUGHT_MIN_MESSAGES)

    # The comparison is a strict >, so exactly ten unparsed messages is a quiet
    # hour, not a drought. NEGCTRL-4 flips it to >= and reddens this.
    assert results == [False] * DROUGHT_MIN_MESSAGES
    assert droughts_in(caplog) == []


def test_a_one_past_the_threshold_alarms(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    results = feed_unparsed(tracker, DROUGHT_MIN_MESSAGES + 1)

    # Exactly one True, and it is the last one: the 11th message is the first
    # that can alarm.
    assert results[:-1] == [False] * DROUGHT_MIN_MESSAGES
    assert results[-1] is True
    assert len(droughts_in(caplog)) == 1


# --- (b) the structured record ------------------------------------------


def test_b_alarm_record_is_structured_and_complete(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    feed_unparsed(tracker, DROUGHT_MIN_MESSAGES + 1)

    records = droughts_in(caplog)
    assert len(records) == 1
    record = records[0]
    # Every key the alarm requires is asserted: 2.4's review found four
    # under-assertions where a key could be deleted from extra= with the suite
    # staying green.
    assert record.levelno == logging.WARNING
    assert record.event_name == "parser_drought"
    assert record.messages_seen == DROUGHT_MIN_MESSAGES + 1
    assert record.window_seconds == DROUGHT_WINDOW_SECONDS
    assert record.name == "bot.parser"


# --- (c) a parse inside the window suppresses ---------------------------


def test_c_a_parse_in_the_window_suppresses_the_alarm(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # The condition is no successful parse in the window, not this message
    # failed. One good parse and a hundred failures after it is a noisy hour,
    # not a format drift.
    assert tracker.record(parsed=True, now=T0) is False
    results = feed_unparsed(tracker, 30, start=T0 + timedelta(seconds=1))

    assert results == [False] * 30
    assert droughts_in(caplog) == []


def test_c_the_alarm_returns_once_the_parse_ages_out(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()
    tracker.record(parsed=True, now=T0)

    # Same tracker, but now every unparsed message lands more than a window
    # after the last successful parse - a genuine drought.
    later = T0 + timedelta(seconds=DROUGHT_WINDOW_SECONDS + 1)
    results = feed_unparsed(tracker, DROUGHT_MIN_MESSAGES + 1, start=later)

    assert results[-1] is True
    assert len(droughts_in(caplog)) == 1


# --- (d) the once-per-episode latch -------------------------------------


def test_d_alarms_once_per_episode(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    feed_unparsed(tracker, DROUGHT_MIN_MESSAGES + 1)
    caplog.clear()
    # A drought means every SUBSEQUENT message also fails. Without the latch the
    # operator gets one Sentry event per message - 2.4's anti-noise lesson, and
    # NEGCTRL-5 removes the latch to redden this.
    more = feed_unparsed(tracker, 20, start=T0 + timedelta(seconds=100))

    assert more == [False] * 20
    assert droughts_in(caplog) == []


def test_d_latch_re_arms_only_on_a_successful_parse(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()
    feed_unparsed(tracker, DROUGHT_MIN_MESSAGES + 1)
    caplog.clear()

    # The format was fixed: one message parses. That is what re-arms the latch,
    # and nothing else does.
    recovery = T0 + timedelta(seconds=200)
    assert tracker.record(parsed=True, now=recovery) is False
    assert droughts_in(caplog) == []

    # A second, separate drought episode after that parse ages out.
    second = recovery + timedelta(seconds=DROUGHT_WINDOW_SECONDS + 1)
    results = feed_unparsed(tracker, DROUGHT_MIN_MESSAGES + 1, start=second)

    assert results[-1] is True
    assert len(droughts_in(caplog)) == 1


# --- (e) the rolling window ---------------------------------------------


def test_e_messages_age_out_of_the_window(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # Ten unparsed messages, then a long silence, then one more. The ten are
    # older than the window, so the eleventh message is alone in it and cannot
    # alarm. NEGCTRL-6 drops the eviction and reddens this.
    feed_unparsed(tracker, DROUGHT_MIN_MESSAGES)
    late = tracker.record(parsed=False, now=T0 + timedelta(seconds=DROUGHT_WINDOW_SECONDS * 2))

    assert late is False
    assert droughts_in(caplog) == []


def test_e_a_message_exactly_one_window_old_is_out(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # Boundary pinned deliberately: the eviction is inclusive, so an entry
    # exactly DROUGHT_WINDOW_SECONDS old has left the window. Eleven messages
    # spread so that the oldest is exactly at the boundary leaves ten in-window.
    window = timedelta(seconds=DROUGHT_WINDOW_SECONDS)
    for i in range(DROUGHT_MIN_MESSAGES):
        tracker.record(parsed=False, now=T0 + timedelta(seconds=i))
    boundary = tracker.record(parsed=False, now=T0 + window)

    assert boundary is False
    assert droughts_in(caplog) == []


# --- (f) bounded memory --------------------------------------------------


def test_f_timestamp_store_is_bounded():
    tracker = ParserDroughtTracker()

    feed_unparsed(tracker, 500)

    # 2.4's review found an unbounded quadratic loop in this module; this store
    # is bounded by construction. The private attribute is read on purpose -
    # the bound IS the requirement (AC 4), and no public surface exposes it.
    assert tracker._seen.maxlen == DROUGHT_MIN_MESSAGES + 1
    assert len(tracker._seen) <= DROUGHT_MIN_MESSAGES + 1


# --- (g) never raises ----------------------------------------------------


def test_g_backwards_clock_jump_neither_raises_nor_alarms(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # A VPS NTP correction can move the clock backwards. Stale entries then sit
    # in the future; they must age out normally rather than crash the bot or
    # fabricate a drought.
    #
    # 02.5 review: this used to feed THREE messages against a threshold of
    # eleven, so the count check short-circuited every call and the assertions
    # held even with the eviction deleted outright - it proved only the no-raise
    # half. It now runs past the threshold so the ordering logic is actually
    # exercised.
    assert tracker.record(parsed=False, now=T0 + timedelta(hours=2)) is False
    assert tracker.record(parsed=False, now=T0) is False
    assert tracker.record(parsed=True, now=T0 - timedelta(hours=5)) is False
    results = feed_unparsed(tracker, DROUGHT_MIN_MESSAGES * 2, start=T0 - timedelta(hours=1))
    assert results.count(True) <= 1
    assert len(droughts_in(caplog)) <= 1


def test_g_the_timestamp_store_stays_ordered_under_a_skewed_clock():
    tracker = ParserDroughtTracker()

    # This is the invariant the whole eviction loop rests on. It walks the HEAD
    # only, which is correct exactly while _seen is sorted, and record() cannot
    # stop a caller handing it a skewed clock - datetime.now() is explicitly
    # non-monotonic. Asserted directly on the store because the end-to-end
    # symptom is also blocked by the elapsed floor, so an alarm-level assertion
    # cannot tell the two apart: its negative control reddened nothing.
    tracker.record(parsed=False, now=T0 + timedelta(hours=6))
    tracker.record(parsed=False, now=T0)
    tracker.record(parsed=False, now=T0 + timedelta(hours=1))

    seen = list(tracker._seen)
    assert seen == sorted(seen)


def test_g_out_of_order_timestamps_do_not_fabricate_a_drought(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # The regression this pins, measured before the fix: one skewed entry parked
    # at the head of the deque and the head-only eviction loop stopped on it, so
    # every genuinely expired entry behind it survived. An alarm then fired on a
    # single failed parse that immediately followed NINE SUCCESSFUL ones - the
    # opposite of what the alarm means. Clamping to the newest entry already
    # seen keeps the deque ordered and the loop valid.
    tracker.record(parsed=False, now=T0 + timedelta(hours=6))
    for i in range(9):
        tracker.record(parsed=True, now=T0 + timedelta(minutes=30 * i))

    assert tracker.record(parsed=False, now=T0 + timedelta(hours=5)) is False
    assert droughts_in(caplog) == []


def test_g_a_parse_timestamp_never_moves_backwards():
    tracker = ParserDroughtTracker()

    # A late-arriving backwards timestamp must not discard the knowledge that a
    # parse succeeded more recently: that used to make a working parser look
    # five hours dry and fire a false drought. The clamp is what delivers this -
    # there is deliberately no separate forward-only guard, because one was
    # written, found unreachable by its negative control, and removed.
    tracker.record(parsed=True, now=T0)
    tracker.record(parsed=True, now=T0 - timedelta(hours=5))

    assert tracker._last_parsed_at == T0


def test_g_a_naive_datetime_does_not_raise(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # Mixing a naive datetime with the aware default used to raise TypeError:
    # can't compare offset-naive and offset-aware datetimes, out through
    # on_message. A naive value is read as UTC, which is the only clock this
    # class ever generates for itself.
    tracker.record(parsed=True, now=T0)
    assert tracker.record(parsed=False, now=datetime(2026, 7, 31, 13, 0)) is False
    assert tracker.record(parsed=True, now=datetime(2026, 7, 31, 14, 0)) is False
    assert tracker._last_parsed_at == datetime(2026, 7, 31, 14, 0, tzinfo=timezone.utc)


def test_g_default_clock_is_accepted():
    # now is optional, exactly like received_at: production calls record(parsed=)
    # with no clock at all.
    tracker = ParserDroughtTracker()

    assert tracker.record(parsed=False) is False
    assert tracker.record(parsed=True) is False


# --- (i) the elapsed floor (02.5 review) ---------------------------------


def test_i_a_burst_inside_the_floor_does_not_alarm(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # Eleven messages spanning eleven MILLISECONDS satisfied the count and fired
    # an alarm whose text claims an empty window. A cold-start burst - a
    # multi-part mod announcement, a raid flurry, a backlog replay - is exactly
    # that shape, and the false alarm then burned the latch so a real drift
    # minutes later stayed silent.
    results = feed_unparsed(
        tracker, DROUGHT_MIN_MESSAGES + 1, step=timedelta(milliseconds=1)
    )

    assert results == [False] * (DROUGHT_MIN_MESSAGES + 1)
    assert droughts_in(caplog) == []


def test_i_the_same_burst_alarms_once_the_floor_elapses(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # The floor delays the alarm, it must not cancel it: the same burst followed
    # by one more failure past DROUGHT_MIN_ELAPSED_SECONDS does alarm.
    feed_unparsed(tracker, DROUGHT_MIN_MESSAGES + 1, step=timedelta(milliseconds=1))
    late = tracker.record(
        parsed=False, now=T0 + timedelta(seconds=DROUGHT_MIN_ELAPSED_SECONDS + 1)
    )

    assert late is True
    assert len(droughts_in(caplog)) == 1


def test_i_the_floor_is_measured_from_the_start_of_the_streak(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # Measured across the deque instead, the floor would be unreachable on any
    # channel busier than one message a minute: the deque holds only the last
    # DROUGHT_MIN_MESSAGES + 1 entries, so on a busy channel its span sits
    # permanently under the floor and the alarm could never fire at all. This is
    # that channel - a steady 30s cadence keeps the deque span at 300s, half the
    # floor, while the streak itself runs far past it. The alarm must still fire.
    results = feed_unparsed(tracker, 40, step=timedelta(seconds=30))

    assert (tracker._seen[-1] - tracker._seen[0]).total_seconds() < DROUGHT_MIN_ELAPSED_SECONDS
    assert results.count(True) >= 1


def test_i_a_parse_resets_the_streak_clock(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # The streak clock is the drought's age, so a successful parse must restart
    # it - otherwise an old streak start would let a fresh burst alarm instantly.
    feed_unparsed(tracker, DROUGHT_MIN_MESSAGES, step=timedelta(seconds=120))
    tracker.record(parsed=True, now=T0 + timedelta(seconds=1300))
    caplog.clear()

    results = feed_unparsed(
        tracker,
        DROUGHT_MIN_MESSAGES + 1,
        start=T0 + timedelta(seconds=1301),
        step=timedelta(milliseconds=1),
    )

    assert results == [False] * (DROUGHT_MIN_MESSAGES + 1)
    assert droughts_in(caplog) == []


# --- (j) the latch re-arms per window (02.5 review) -----------------------


def test_j_a_permanent_drought_keeps_reporting_once_per_window(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # The original latch re-armed only on a successful parse, which during a real
    # format drift never comes: a permanently broken parser alarmed exactly ONCE
    # for the life of the process. If that single event was lost - Sentry rate
    # limit, or Sentry not yet initialised, since 04.1 owns init - the operator
    # was back to noticing three quiet days later, the failure this whole
    # feature exists to prevent.
    feed_unparsed(tracker, 200, step=timedelta(minutes=5))

    records = droughts_in(caplog)
    assert len(records) > 1
    # One an hour is a heartbeat, not noise: 200 messages five minutes apart is
    # a little under 17 hours, so the count must stay in that order rather than
    # approaching one per message.
    assert len(records) <= 20


def test_j_the_latch_still_suppresses_within_one_window(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # 2.4's anti-noise lesson is unchanged inside a single window: the alarm
    # fires on the crossing message and stays quiet for the rest of the hour.
    results = feed_unparsed(tracker, 40, step=timedelta(seconds=60))

    assert results.count(True) == 1
    assert len(droughts_in(caplog)) == 1


# --- (k) messages_seen reports a real count (02.5 review) ----------------


def test_k_messages_seen_is_the_true_streak_not_a_pinned_constant(caplog):
    caplog.set_level(logging.INFO)
    tracker = ParserDroughtTracker()

    # messages_seen used to report len(self._seen), which the maxlen pins at
    # exactly DROUGHT_MIN_MESSAGES + 1 at the only point it is ever read - so the
    # field restated a constant and the test asserting it was a tautology that
    # would pass against a hardcoded 11. Two alarms with DIFFERENT counts is what
    # proves it now carries information.
    feed_unparsed(tracker, 200, step=timedelta(minutes=5))

    counts = [record.messages_seen for record in droughts_in(caplog)]
    assert counts[0] == DROUGHT_MIN_MESSAGES + 1
    assert len(set(counts)) > 1
    assert counts == sorted(counts)
    assert counts[-1] > DROUGHT_MIN_MESSAGES + 1


# --- (h) the tracker is not wired into parse_message ---------------------


def test_h_parse_message_does_not_drive_the_tracker(caplog):
    caplog.set_level(logging.INFO)

    # parse_message is per-message and pure; the tracker is per-bot-session
    # state that Epic 4's on_message owns. Wiring it in would give every test in
    # this suite an implicit shared counter, and the alarm would depend on test
    # ordering. Far more non-spawn messages than the threshold, and silence.
    for _ in range(DROUGHT_MIN_MESSAGES * 3):
        assert parse_message("just chatting about the weather", POKEMON_MAP) is None

    assert droughts_in(caplog) == []


def test_h_two_trackers_do_not_share_state(caplog):
    caplog.set_level(logging.INFO)
    # Per-session state means per-instance state: the deque and the latch must
    # be instance attributes, not class-level ones shared by every tracker.
    first = ParserDroughtTracker()
    second = ParserDroughtTracker()

    feed_unparsed(first, DROUGHT_MIN_MESSAGES)
    assert second.record(parsed=False, now=T0 + timedelta(seconds=50)) is False
    assert droughts_in(caplog) == []
