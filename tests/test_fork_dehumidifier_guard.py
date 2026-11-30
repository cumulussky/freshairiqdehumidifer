"""Fork: dehumidifier learning guard (dehumidifier_guard.py and its hooks)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from custom_components.freshairiq import dehumidifier_guard as guard
from custom_components.freshairiq.intervention import build_interventions

PKG = Path(__file__).resolve().parents[1] / "custom_components" / "freshairiq"
T0 = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def test_running_detection_follows_state_and_humidifier_action():
    assert guard.dehumidifier_running("on", {})
    assert guard.dehumidifier_running("on", None)
    assert guard.dehumidifier_running("on", {"action": "drying"})
    assert not guard.dehumidifier_running("on", {"action": "idle"})       # target reached, compressor off
    assert not guard.dehumidifier_running("on", {"action": "off"})
    for state in ("off", "unavailable", "unknown", None, ""):
        assert not guard.dehumidifier_running(state, {})


def test_track_records_start_refresh_and_stop():
    mem: dict = {}
    assert not guard.track(mem, False, at(0))
    assert mem == {}
    assert guard.track(mem, True, at(0))
    assert mem[guard.RUNNING_KEY] is True and mem[guard.LAST_ACTIVE_KEY] == at(0).isoformat()
    assert not guard.track(mem, True, at(0.5))                             # throttled: no write every cycle
    assert guard.track(mem, True, at(1))
    assert mem[guard.LAST_ACTIVE_KEY] == at(1).isoformat()
    assert guard.track(mem, False, at(30))                                 # stop time is the last active time
    assert mem[guard.RUNNING_KEY] is False and mem[guard.LAST_ACTIVE_KEY] == at(30).isoformat()
    assert not guard.track(mem, False, at(31))


def test_learning_pauses_while_running_and_for_the_settle_time():
    mem: dict = {}
    assert not guard.learning_paused(mem, at(0))
    guard.track(mem, True, at(0))
    assert guard.learning_paused(mem, at(0))
    guard.track(mem, False, at(30))
    assert guard.learning_paused(mem, at(30 + guard.SETTLE_MIN - 1))
    assert not guard.learning_paused(mem, at(30 + guard.SETTLE_MIN))


def test_naive_and_aware_timestamps_mix():
    mem = {guard.RUNNING_KEY: False, guard.LAST_ACTIVE_KEY: "2026-12-01T22:00:00"}
    assert guard.learning_paused(mem, at(10))
    assert not guard.learning_paused(mem, at(guard.SETTLE_MIN + 1))


def test_session_contaminated_when_running_during_or_shortly_before_airing():
    mem = {"session_physical_started": at(0).isoformat()}
    assert not guard.session_contaminated(mem)                             # never ran
    assert guard.SESSION_KEY not in mem                                    # persisted exactly as upstream
    guard.track(mem, True, at(-120)); guard.track(mem, False, at(-60))
    assert not guard.session_contaminated(mem)                             # stopped an hour before
    guard.track(mem, True, at(-40)); guard.track(mem, False, at(-20))
    assert guard.session_contaminated(mem)                                 # stopped 20 min before opening
    assert mem[guard.SESSION_KEY] is True
    guard.track(mem, True, at(5))
    assert guard.session_contaminated(mem)                                 # running now
    guard.track(mem, False, at(10))
    assert guard.session_contaminated(mem)                                 # ran during the airing
    later = {"session_physical_started": at(200).isoformat(), **{k: mem[k] for k in (guard.RUNNING_KEY, guard.LAST_ACTIVE_KEY, guard.SESSION_KEY)}}
    assert not guard.session_contaminated(later)
    assert later[guard.SESSION_KEY] is False                               # a stale flag is cleared


def test_rooms_without_a_dehumidifier_publish_nothing_extra():
    assert guard.room_payload({}, at(0)) == {}
    assert not guard.track({}, False, at(0))


def test_session_reason_names_other_causes_first():
    mem = {guard.SESSION_KEY: True}
    assert guard.session_reason(mem, False)
    assert not guard.session_reason(mem, True)
    assert not guard.session_reason({**mem, "session_moisture_source_detected": True}, False)
    assert not guard.session_reason({}, False)


def test_room_payload_is_stable_while_running():
    mem: dict = {}
    guard.track(mem, True, at(0))
    first = guard.room_payload(mem, at(0))
    guard.track(mem, True, at(5))
    assert guard.room_payload(mem, at(5)) == first == {
        guard.RUNNING_KEY: True, guard.SETTLE_UNTIL_KEY: None, guard.PAUSED_KEY: True,
    }
    guard.track(mem, False, at(30))
    payload = guard.room_payload(mem, at(31))
    assert payload[guard.SETTLE_UNTIL_KEY] == at(30 + guard.SETTLE_MIN).isoformat()
    assert payload[guard.PAUSED_KEY] is True
    assert guard.room_payload(mem, at(30 + guard.SETTLE_MIN))[guard.PAUSED_KEY] is False


def test_night_sample_blocked_by_running_or_settling_dehumidifier():
    quiet = {"key": "living"}
    assert not guard.night_sample_blocked([quiet], at(0))
    assert guard.night_sample_blocked([quiet, {guard.RUNNING_KEY: True}], at(0))
    settling = {guard.RUNNING_KEY: False, guard.SETTLE_UNTIL_KEY: at(45).isoformat()}
    assert guard.night_sample_blocked([settling], at(15))                  # settle ends inside the interval
    assert not guard.night_sample_blocked([settling], at(45))
    assert not guard.night_sample_blocked([None, "x"], at(0))


def _interventions(state: str) -> list[str]:
    return [
        item["key"]
        for item in build_interventions(
            room={"humidity": 70.0, "temperature": 20.0, "action": "Wait"},
            config={"dehumidifier": "humidifier.bedroom"},
            options={"start_rh": 62.0},
            entity_state=lambda entity_id: state,
        )
    ]


def test_dehumidify_hint_only_while_the_device_is_off():
    assert "dehumidify" in _interventions("off")
    assert "dehumidify" not in _interventions("on")


def test_hooks_are_wired():
    """The guard only works when the coordinator calls it; keep the hooks from getting lost in a merge."""
    hooks = {
        "coordinator_room.py": ("self._track_dehumidifier(cfg, mem, now)", "dehumidifier_guard.room_payload(mem, now)"),
        "coordinator_room_result.py": ("not dehumidifier_learning_paused(mem, now)",),
        "coordinator_sessions.py": ("dehumidifier_guard.session_contaminated(mem)",),
        "coordinator_session_validation.py": ("dehumidifier_guard.FEEDBACK_REASON",),
        "coordinator_session_events.py": ("source_contaminated or mem.get(\"session_dehumidifier_contaminated\")",),
        "coordinator_night.py": ("not night_sample_blocked(valid, last_dt)",),
        "intervention.py": ("not is_active([dehumidifier])",),
    }
    for name, needles in hooks.items():
        source = (PKG / name).read_text(encoding="utf-8")
        for needle in needles:
            assert needle in source, f"{name}: {needle}"
