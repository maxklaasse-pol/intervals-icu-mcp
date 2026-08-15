"""Planning analysis tools: projected training load and weekly plan compliance.

These tools replace two manual coaching chores:

* ``get_planned_load_summary`` — sums planned weekly training load from the
  calendar and projects CTL/ATL/TSB day by day through the horizon so ramp
  problems are visible before they happen.
* ``get_week_compliance`` — pairs planned workouts with completed activities
  for one Mon-Sun week and scores adherence.

Note on ``GET /athlete/{id}/fitness-model-events``: per openapi-spec.json that
endpoint only lists override events (category FITNESS_DAYS, SET_FITNESS and
SET_EFTP) that influence the fitness calculation — it does NOT return a
CTL/ATL projection. The projection here is therefore computed locally with the
standard impulse-response model (ctl += (load - ctl) / 42 and
atl += (load - atl) / 7 per day) and the endpoint is only used to warn when
override events inside the horizon would invalidate the local projection.
"""

from datetime import date, datetime, timedelta
from typing import Annotated, Any

from fastmcp import Context

from ..auth import ICUConfig
from ..client import ICUAPIError, ICUClient
from ..models import ActivitySummary, Event
from ..response_builder import ResponseBuilder

# Impulse-response time constants (days) for the fitness model.
CTL_TIME_CONSTANT = 42.0
ATL_TIME_CONSTANT = 7.0

# Bounds for tool parameters.
MAX_WEEKS = 52
MAX_WEEK_OFFSET = 52

# Per-session adherence ratios are capped so one huge session cannot mask
# missed ones in the weekly average.
SESSION_RATIO_CAP = 1.2

# Sport families used to pair planned events with completed activities and to
# bucket the weekly load breakdown. Types not listed here map to themselves
# (so a planned "Yoga" still pairs with a completed "Yoga").
SPORT_FAMILIES = {
    "Ride": "Ride",
    "VirtualRide": "Ride",
    "GravelRide": "Ride",
    "Run": "Run",
    "TrailRun": "Run",
    "VirtualRun": "Run",
    "Swim": "Swim",
    "OpenWaterSwim": "Swim",
}

# Buckets reported in the weekly by-sport load breakdown.
LOAD_BUCKETS = ("Ride", "Run", "Swim")


def _sport_family(activity_type: str | None) -> str:
    """Map an activity/event type to its sport family for pairing."""
    if not activity_type:
        return "Other"
    return SPORT_FAMILIES.get(activity_type, activity_type)


def _load_bucket(activity_type: str | None) -> str:
    """Map a type to one of the Ride/Run/Swim/Other breakdown buckets."""
    family = _sport_family(activity_type)
    return family if family in LOAD_BUCKETS else "Other"


def _tsb_zone(tsb: float) -> str:
    """Classify a TSB value into the standard form zones."""
    if tsb > 5:
        return "fresh"
    if tsb >= -10:
        return "grey"
    if tsb >= -30:
        return "optimal"
    return "overload"


def _event_date(event: Event) -> date:
    """Local calendar date of an event (start_date_local is an ISO string)."""
    return datetime.fromisoformat(event.start_date_local).date()


async def get_planned_load_summary(
    weeks: Annotated[
        int, f"Number of Mon-Sun weeks to summarize/project (1-{MAX_WEEKS}), starting this week"
    ] = 8,
    ctx: Context | None = None,
) -> str:
    """Summarize planned weekly training load and project CTL/ATL/TSB forward.

    Fetches future planned WORKOUT events, groups their training load by ISO
    week (Mon-Sun, athlete-local), and for each week reports total load, a
    per-sport breakdown (Ride/Run/Swim/Other), session count and hours. It
    then projects CTL/ATL/TSB day by day from the latest wellness record
    through the horizon using the impulse-response model and tags each week's
    end-of-week TSB with a form zone: fresh (> +5), grey (+5 to -10),
    optimal (-10 to -30), overload (< -30).

    The projection starts the day after the wellness seed record; a planned
    workout on the seed day itself is assumed to be reflected in (or
    superseded by) the current wellness values.

    Args:
        weeks: Number of weeks to include, starting with the current week.

    Returns:
        JSON string with per-week planned load, projections and analysis.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    if weeks < 1 or weeks > MAX_WEEKS:
        return ResponseBuilder.build_error_response(
            f"weeks must be between 1 and {MAX_WEEKS}.",
            error_type="validation_error",
        )

    try:
        async with ICUClient(config) as client:
            today = datetime.now().date()
            week1_monday = today - timedelta(days=today.weekday())
            horizon_end = week1_monday + timedelta(days=7 * weeks - 1)

            events = await client.get_events(
                oldest=today.isoformat(), newest=horizon_end.isoformat()
            )
            workouts = [
                e
                for e in events
                if e.category == "WORKOUT" and today <= _event_date(e) <= horizon_end
            ]

            # Seed CTL/ATL from the most recent wellness record.
            wellness = await client.get_wellness(
                oldest=(today - timedelta(days=14)).isoformat(),
                newest=today.isoformat(),
            )
            wellness = [w for w in wellness if w.ctl is not None or w.atl is not None]
            seed_ctl, seed_atl, seed_date, seeded = 0.0, 0.0, today, False
            if wellness:
                latest = max(wellness, key=lambda w: w.id)
                seed_ctl = latest.ctl or 0.0
                seed_atl = latest.atl or 0.0
                try:
                    seed_date = date.fromisoformat(latest.id[:10])
                except ValueError:
                    seed_date = today
                seeded = True

            # Probe fitness-model override events (SET_FITNESS etc.) so we can
            # warn when the local projection would be invalidated by one.
            overrides_in_horizon = 0
            fitness_probe_note: str | None = None
            try:
                fm_events = await client.get_fitness_model_events()
                overrides_in_horizon = sum(
                    1 for e in fm_events if today <= _event_date(e) <= horizon_end
                )
            except ICUAPIError:
                fitness_probe_note = (
                    "fitness-model-events endpoint unavailable; override check skipped"
                )

            # Planned load per day.
            daily_load: dict[date, int] = {}
            for e in workouts:
                d = _event_date(e)
                daily_load[d] = daily_load.get(d, 0) + (e.icu_training_load or 0)

            # Project CTL/ATL day by day. Days between an older seed and today
            # get zero load (planned load in the past is not actual load);
            # future days get the planned load.
            ctl, atl = seed_ctl, seed_atl
            end_of_week: dict[date, tuple[float, float]] = {}
            day = seed_date + timedelta(days=1)
            while day <= horizon_end:
                load = daily_load.get(day, 0) if day > today else 0
                ctl += (load - ctl) / CTL_TIME_CONSTANT
                atl += (load - atl) / ATL_TIME_CONSTANT
                if day.weekday() == 6:  # Sunday
                    end_of_week[day] = (ctl, atl)
                day += timedelta(days=1)

            week_rows: list[dict[str, Any]] = []
            for i in range(weeks):
                w_start = week1_monday + timedelta(days=7 * i)
                w_end = w_start + timedelta(days=6)
                w_events = [e for e in workouts if w_start <= _event_date(e) <= w_end]
                total_load = sum(e.icu_training_load or 0 for e in w_events)
                total_secs = sum(e.moving_time or 0 for e in w_events)
                by_sport: dict[str, int] = {}
                for e in w_events:
                    bucket = _load_bucket(e.type)
                    by_sport[bucket] = by_sport.get(bucket, 0) + (e.icu_training_load or 0)
                p_ctl, p_atl = end_of_week.get(w_end, (seed_ctl, seed_atl))
                tsb = p_ctl - p_atl
                week_rows.append(
                    {
                        "week_start": w_start.isoformat(),
                        "week_end": w_end.isoformat(),
                        "total_load": total_load,
                        "by_sport": by_sport,
                        "sessions": len(w_events),
                        "hours": round(total_secs / 3600, 2),
                        "projected_end_of_week": {
                            "ctl": round(p_ctl, 1),
                            "atl": round(p_atl, 1),
                            "tsb": round(tsb, 1),
                            "zone": _tsb_zone(tsb),
                        },
                    }
                )

            total_planned = sum(int(r["total_load"]) for r in week_rows)
            peak = max(week_rows, key=lambda r: int(r["total_load"]), default=None)
            analysis: dict[str, Any] = {
                "total_planned_load": total_planned,
                "average_weekly_load": round(total_planned / weeks, 1),
                "peak_week": (
                    {"week_start": peak["week_start"], "total_load": peak["total_load"]}
                    if peak is not None and peak["total_load"]
                    else None
                ),
            }

            metadata: dict[str, Any] = {
                "weeks": weeks,
                "horizon": {"oldest": today.isoformat(), "newest": horizon_end.isoformat()},
                "projection_source": "computed_impulse_response",
                "projection_note": (
                    "CTL/ATL projected daily via ctl += (load-ctl)/42, atl += (load-atl)/7 "
                    "from the latest wellness record. GET /fitness-model-events only lists "
                    "FITNESS_DAYS/SET_FITNESS/SET_EFTP override events (no CTL/ATL "
                    "projection per openapi-spec), so the projection is computed locally."
                ),
            }
            if not seeded:
                metadata["seed_warning"] = (
                    "No wellness record with CTL/ATL found in the last 14 days; "
                    "projection seeded from 0/0."
                )
            if overrides_in_horizon:
                metadata["projection_caveat"] = (
                    f"{overrides_in_horizon} fitness override event(s) "
                    "(FITNESS_DAYS/SET_FITNESS/SET_EFTP) fall inside the horizon; "
                    "the computed projection ignores them."
                )
            if fitness_probe_note:
                metadata["fitness_model_events"] = fitness_probe_note

            data: dict[str, Any] = {
                "weeks": week_rows,
                "projection_start": {
                    "date": seed_date.isoformat(),
                    "ctl": round(seed_ctl, 1),
                    "atl": round(seed_atl, 1),
                    "tsb": round(seed_ctl - seed_atl, 1),
                },
            }
            return ResponseBuilder.build_response(
                data=data,
                analysis=analysis,
                metadata=metadata,
                query_type="planned_load_summary",
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


def _pair_greedy(
    planned: list[Event],
    actual: list[ActivitySummary],
) -> list[tuple[Event, ActivitySummary]]:
    """Greedy nearest-duration pairing within one (date, sport-family) group.

    Repeatedly pairs the planned/actual combination with the smallest absolute
    duration difference until one side is exhausted. Ties break on planned
    order, then actual order, so results are deterministic.
    """
    candidates = sorted(
        (abs((p.moving_time or 0) - (a.moving_time or 0)), pi, ai)
        for pi, p in enumerate(planned)
        for ai, a in enumerate(actual)
    )
    used_planned: set[int] = set()
    used_actual: set[int] = set()
    pairs: list[tuple[Event, ActivitySummary]] = []
    for _diff, pi, ai in candidates:
        if pi in used_planned or ai in used_actual:
            continue
        used_planned.add(pi)
        used_actual.add(ai)
        pairs.append((planned[pi], actual[ai]))
    return pairs


async def get_week_compliance(
    week_offset: Annotated[
        int, f"0 = this week, -1 = last week, +1 = next week (max ±{MAX_WEEK_OFFSET})"
    ] = 0,
    ctx: Context | None = None,
) -> str:
    """Compare planned workouts vs completed activities for one Mon-Sun week.

    Pairs planned WORKOUT events with completed activities by (date,
    sport-family) where Ride ~ VirtualRide ~ GravelRide, Run ~ TrailRun ~
    VirtualRun and Swim ~ OpenWaterSwim. Multiple same-day same-sport items
    are paired greedily by nearest duration. Each paired session gets an
    adherence ratio (actual/planned training load, falling back to duration
    when no load was planned) capped at 1.2; missed planned sessions count as
    0. The weekly adherence percent is the average across all planned
    sessions. Unplanned extra activities are listed separately.

    Args:
        week_offset: Which week to score relative to the current one.

    Returns:
        JSON string with paired sessions, missed/unplanned lists and adherence.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    if abs(week_offset) > MAX_WEEK_OFFSET:
        return ResponseBuilder.build_error_response(
            f"week_offset must be between -{MAX_WEEK_OFFSET} and +{MAX_WEEK_OFFSET}.",
            error_type="validation_error",
        )

    try:
        async with ICUClient(config) as client:
            today = datetime.now().date()
            monday = today - timedelta(days=today.weekday()) + timedelta(days=7 * week_offset)
            sunday = monday + timedelta(days=6)

            events = await client.get_events(oldest=monday.isoformat(), newest=sunday.isoformat())
            planned = [
                e for e in events if e.category == "WORKOUT" and monday <= _event_date(e) <= sunday
            ]
            activities = await client.get_activities(
                oldest=monday.isoformat(), newest=sunday.isoformat(), limit=200
            )
            activities = [a for a in activities if monday <= a.start_date_local.date() <= sunday]

            # Group both sides by (date, sport family), then pair greedily.
            planned_groups: dict[tuple[date, str], list[Event]] = {}
            for e in planned:
                planned_groups.setdefault((_event_date(e), _sport_family(e.type)), []).append(e)
            actual_groups: dict[tuple[date, str], list[ActivitySummary]] = {}
            for a in activities:
                key = (a.start_date_local.date(), _sport_family(a.type))
                actual_groups.setdefault(key, []).append(a)

            pairs: list[tuple[Event, ActivitySummary]] = []
            for key, group in planned_groups.items():
                pairs.extend(_pair_greedy(group, actual_groups.get(key, [])))
            pairs.sort(key=lambda pa: (_event_date(pa[0]), pa[0].id))

            paired_event_ids = {p.id for p, _ in pairs}
            paired_activity_ids = {a.id for _, a in pairs}

            sessions: list[dict[str, Any]] = []
            adherence_sum = 0.0
            for p, a in pairs:
                p_secs = p.moving_time or 0
                a_secs = a.moving_time or 0
                p_load = p.icu_training_load or 0
                a_load = a.icu_training_load or 0
                duration_ratio = a_secs / p_secs if p_secs else None
                load_ratio = a_load / p_load if p_load else None
                raw = load_ratio if load_ratio is not None else duration_ratio
                # A pair with no measurable planned target still counts as done.
                adherence = min(raw, SESSION_RATIO_CAP) if raw is not None else 1.0
                adherence_sum += adherence
                sessions.append(
                    {
                        "date": _event_date(p).isoformat(),
                        "sport": _sport_family(p.type),
                        "planned": {
                            "event_id": p.id,
                            "name": p.name,
                            "duration_seconds": p.moving_time,
                            "training_load": p.icu_training_load,
                        },
                        "actual": {
                            "activity_id": a.id,
                            "name": a.name,
                            "type": a.type,
                            "duration_seconds": a.moving_time,
                            "training_load": a.icu_training_load,
                        },
                        "duration_ratio": (
                            round(duration_ratio, 3) if duration_ratio is not None else None
                        ),
                        "load_ratio": round(load_ratio, 3) if load_ratio is not None else None,
                        "adherence": round(adherence, 3),
                    }
                )

            missed = [
                {
                    "event_id": e.id,
                    "name": e.name,
                    "date": _event_date(e).isoformat(),
                    "sport": _sport_family(e.type),
                    "duration_seconds": e.moving_time,
                    "training_load": e.icu_training_load,
                }
                for e in sorted(planned, key=lambda e: (_event_date(e), e.id))
                if e.id not in paired_event_ids
            ]
            unplanned = [
                {
                    "activity_id": a.id,
                    "name": a.name,
                    "date": a.start_date_local.date().isoformat(),
                    "type": a.type,
                    "duration_seconds": a.moving_time,
                    "training_load": a.icu_training_load,
                }
                for a in sorted(activities, key=lambda a: (a.start_date_local, a.id))
                if a.id not in paired_activity_ids
            ]

            planned_count = len(planned)
            adherence_percent = (
                round(100 * adherence_sum / planned_count, 1) if planned_count else None
            )

            planned_load = sum(e.icu_training_load or 0 for e in planned)
            actual_load = sum(a.icu_training_load or 0 for a in activities)
            planned_seconds = sum(e.moving_time or 0 for e in planned)
            actual_seconds = sum(a.moving_time or 0 for a in activities)

            data: dict[str, Any] = {
                "week": {
                    "start": monday.isoformat(),
                    "end": sunday.isoformat(),
                    "offset": week_offset,
                },
                "adherence_percent": adherence_percent,
                "planned_count": planned_count,
                "completed_count": len(pairs),
                "missed_count": len(missed),
                "unplanned_count": len(unplanned),
                "sessions": sessions,
                "missed": missed,
                "unplanned": unplanned,
                "totals": {
                    "planned_load": planned_load,
                    "actual_load": actual_load,
                    "planned_seconds": planned_seconds,
                    "actual_seconds": actual_seconds,
                },
            }
            # Gross week-level completion (unplanned activities included).
            analysis: dict[str, Any] = {
                "load_completion_percent": (
                    round(100 * actual_load / planned_load, 1) if planned_load else None
                ),
                "duration_completion_percent": (
                    round(100 * actual_seconds / planned_seconds, 1) if planned_seconds else None
                ),
            }
            return ResponseBuilder.build_response(
                data=data,
                analysis=analysis,
                query_type="week_compliance",
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )
