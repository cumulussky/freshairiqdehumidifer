"""Dehumidifier learning guard (fork addition, not part of upstream FreshAirIQ).

FreshAirIQ learns room physics from what the humidity sensors show: the closed-room
moisture generation per weekday/weekend hour and season, the household night rate
and the air exchange of window airings. A running dehumidifier removes water that
none of these models knows about, so its drying would be learned as the room's own
behaviour (negative generation, a window that seems to dry faster than it does).

This module decides *when* learning must not take a sample; it never changes forecasts,
recommendations or values that were already learned. It also decides when the
dehumidifier is offered for a high mould risk and what the mould warning says about it
(see "prompts" below). While the room's
configured dehumidifier runs – and for a settle time afterwards, until the room has
recovered and the closed-room estimate has forgotten the drying – no closed-room or
night samples are taken, and a window airing that overlaps it counts as contaminated
(no exchange-rate, IQ2, shadow or outcome learning), like an airing with a detected
moisture source.

Pure logic: no Home Assistant imports.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping

RUNNING_KEY = "dehumidifier_running"
LAST_ACTIVE_KEY = "dehumidifier_last_active_at"
SETTLE_UNTIL_KEY = "dehumidifier_settle_until"
PAUSED_KEY = "dehumidifier_learning_paused"
SESSION_KEY = "session_dehumidifier_contaminated"

# Closed-room samples come from an exponential average of the measured water change
# (weight 0.22 per 5–30 min observation): after an hour the drying weighs below ~5 %.
SETTLE_MIN = 60.0
# A window airing that starts shortly after the dehumidifier stopped still sees the
# room recovering from it (moisture coming back out of walls and furniture).
SESSION_LEAD_MIN = 30.0
# How often the stored "last active" time is refreshed while the device keeps running.
REFRESH_S = 60.0

SESSION_DIAGNOSIS = "Lernmessung übersprungen: Entfeuchter lief während oder kurz vor der Lüftung"
FEEDBACK_REASON = "Lernanpassung übersprungen, weil der Entfeuchter während oder kurz vor der Lüftung lief."


def session_reason(mem: Mapping[str, Any], reference_reversal: bool) -> bool:
    """True when the dehumidifier is the reason a contaminated airing was skipped (others are named first)."""
    return bool(mem.get(SESSION_KEY)) and not reference_reversal and not mem.get("session_moisture_source_detected")

_ON_STATES = frozenset({"on", "drying", "running", "dehumidifying"})


def dehumidifier_running(state: Any, attributes: Any) -> bool:
    """True while the device actually removes water.

    A ``humidifier`` entity that reports ``action`` runs only while ``drying``
    (``idle`` means the target is reached and the compressor is off). A switch or fan
    without that attribute counts as running while it is on.
    """
    if str(state or "").strip().lower() not in _ON_STATES:
        return False
    action = attributes.get("action") if isinstance(attributes, Mapping) else None
    if action is None:
        return True
    return str(action).strip().lower() == "drying"


def _dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _minutes(earlier: datetime, later: datetime) -> float:
    """``later - earlier`` in minutes across naive/aware timestamp mixes."""
    if earlier.tzinfo is None and later.tzinfo is not None:
        earlier = earlier.replace(tzinfo=later.tzinfo)
    elif earlier.tzinfo is not None and later.tzinfo is None:
        later = later.replace(tzinfo=earlier.tzinfo)
    return (later - earlier).total_seconds() / 60.0


def track(mem: dict[str, Any], running: bool, now: datetime) -> bool:
    """Remember whether the device runs and when it last ran. True when ``mem`` changed."""
    was_running = bool(mem.get(RUNNING_KEY))
    changed = was_running != running
    if changed:
        mem[RUNNING_KEY] = running
    last = _dt(mem.get(LAST_ACTIVE_KEY))
    if changed or (running and (last is None or _minutes(last, now) * 60.0 >= REFRESH_S)):
        if running or was_running:
            mem[LAST_ACTIVE_KEY] = now.isoformat()
            changed = True
    return changed


def learning_paused(mem: Mapping[str, Any], now: datetime, settle_min: float = SETTLE_MIN) -> bool:
    """True while the device runs or ran less than ``settle_min`` minutes ago."""
    if mem.get(RUNNING_KEY):
        return True
    last = _dt(mem.get(LAST_ACTIVE_KEY))
    return last is not None and _minutes(last, now) < settle_min


def session_contaminated(mem: dict[str, Any], lead_min: float = SESSION_LEAD_MIN) -> bool:
    """Whether the device ran during the ending airing (or ``lead_min`` before it); stored for the diagnosis."""
    contaminated = bool(mem.get(RUNNING_KEY))
    if not contaminated:
        last = _dt(mem.get(LAST_ACTIVE_KEY))
        start = _dt(mem.get("session_physical_started") or mem.get("session_started"))
        contaminated = last is not None and start is not None and _minutes(last, start) < lead_min
    if contaminated or SESSION_KEY in mem:  # rooms that never had a running dehumidifier persist exactly as upstream
        mem[SESSION_KEY] = contaminated
    return contaminated


def room_payload(mem: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """Room result fields. Stable while the device runs, so the room entity does not write a recorder row a minute.

    Empty until the room's dehumidifier has run once: other rooms publish exactly as upstream."""
    if RUNNING_KEY not in mem and LAST_ACTIVE_KEY not in mem:
        return {}
    running = bool(mem.get(RUNNING_KEY))
    last = _dt(mem.get(LAST_ACTIVE_KEY))
    settle_until = None if running or last is None else (last + timedelta(minutes=SETTLE_MIN)).isoformat()
    return {RUNNING_KEY: running, SETTLE_UNTIL_KEY: settle_until, PAUSED_KEY: learning_paused(mem, now)}


# --------------------------------------------------------------------------- prompts
# Upstream offers the dehumidifier only from the airing start humidity (``start_rh``, 62 %) and never names it in
# the mould warning. A high mould risk occurs well below that at cold walls, and when airing cannot lower the
# moisture right now the dehumidifier is the measure that is left.

AIRING_BLOCKED_ACTIONS = frozenset({"Do not ventilate", "Wait"})
MOULD_LEVELS_HIGH = frozenset({"High", "Very high"})
MOULD_REASON = "Hohes Schimmelrisiko und Lüften senkt die Feuchte derzeit nicht; technische Entfeuchtung ist verfügbar."
PUSH_BLOCKED = " Lüften hilft gerade nicht – Entfeuchter einschalten."
PUSH_ALTERNATIVE = " Alternativ den Entfeuchter einschalten."


def airing_blocked(room: Mapping[str, Any]) -> bool:
    """The room decision does not air now (outdoor air adds moisture, threshold not reached, pollen/fine dust veto)."""
    return (
        str(room.get("action") or "") in AIRING_BLOCKED_ACTIONS
        or bool(room.get("pollen_blocked") or room.get("outdoor_pm25_blocked"))
    )


def mould_high(room: Mapping[str, Any], options: Mapping[str, Any]) -> bool:
    """Estimated surface humidity at or above the mould warning limit (default 80 %)."""
    try:
        surface = float(room.get("surface_rh"))
    except (TypeError, ValueError):
        return str(room.get("mould_level") or "") in MOULD_LEVELS_HIGH
    try:
        warn = float(options.get("mould_warn_surface_rh", 80.0))
    except (TypeError, ValueError):
        warn = 80.0
    return surface == surface and surface >= warn


def mould_needs_dehumidifier(room: Mapping[str, Any], options: Mapping[str, Any]) -> bool:
    """High mould risk that airing cannot lower right now – offered even below ``start_rh``."""
    return mould_high(room, options) and airing_blocked(room)


def push_hint(room: Mapping[str, Any]) -> str:
    """Sentence for the mould warning while FreshAirIQ offers the (switched-off) dehumidifier, else ''."""
    offered = any(isinstance(item, Mapping) and item.get("key") == "dehumidify" for item in room.get("interventions") or [])
    if not offered:
        return ""
    return PUSH_BLOCKED if airing_blocked(room) else PUSH_ALTERNATIVE


def night_sample_blocked(rooms: Iterable[Any], since: datetime) -> bool:
    """True when a dehumidifier ran in the night interval that started at ``since`` (or settled after it)."""
    for room in rooms:
        if not isinstance(room, Mapping):
            continue
        if room.get(RUNNING_KEY):
            return True
        settle_until = _dt(room.get(SETTLE_UNTIL_KEY))
        if settle_until is not None and _minutes(since, settle_until) > 0:
            return True
    return False
