"""High-level coaching tools that compose the underlying intervals.icu API.

These tools wrap the raw client methods to compute scores, summaries, and
recommendations that an endurance coach would otherwise have to compute by
hand each day. They are intentionally opinionated — every score has a
documented formula in its docstring so the user can second-guess us.
"""

import statistics
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastmcp import Context

from ..auth import ICUConfig
from ..client import ICUAPIError, ICUClient
from ..models import Wellness
from ..response_builder import ResponseBuilder
from ..schema_types import FlexFloat, FlexFloatRequired, FlexInt

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _zscore(value: float | None, baseline: list[float]) -> float | None:
    if value is None or len(baseline) < 5:
        return None
    mean = statistics.fmean(baseline)
    stdev = statistics.pstdev(baseline) or 1.0
    return (value - mean) / stdev


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


async def _wellness_window(client: ICUClient, days: int) -> list[Wellness]:
    today = datetime.now().date()
    oldest = (today - timedelta(days=days)).isoformat()
    newest = today.isoformat()
    records = await client.get_wellness(oldest=oldest, newest=newest)
    return sorted(records, key=lambda w: w.id)


def _ctl_atl_tsb(latest: Wellness) -> tuple[float | None, float | None, float | None]:
    ctl = latest.ctl
    atl = latest.atl
    tsb: float | None = None
    if ctl is not None and atl is not None:
        tsb = round(ctl - atl, 1)
    return ctl, atl, tsb


# ---------------------------------------------------------------------------
# 1. get_readiness_score
# ---------------------------------------------------------------------------


async def get_readiness_score(
    ctx: Context | None = None,
) -> str:
    """Compute a 0-100 readiness score from HRV, RHR, sleep, TSB and subjective wellness.

    Score formula (each component contributes the listed weight):
    - HRV: z-score vs the prior 60-day baseline (30%)
    - RHR: inverted z-score vs the prior 60-day baseline (20%)
    - Sleep score: raw 0-100 (20%)
    - TSB: linear map -30→0, +15→100 (20%)
    - Subjective avg of soreness/fatigue/mood inverted (10%)

    A 'GO' verdict is >=70, 'CAUTION' is 40-69, 'REST' is <40.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            window = await _wellness_window(client, 60)
            if not window:
                return ResponseBuilder.build_error_response(
                    "No wellness data in the last 60 days", error_type="no_data"
                )

            latest = window[-1]
            baseline = window[:-1]
            latest_hrv = latest.get_hrv()
            latest_rhr = latest.get_resting_hr()
            hrv_baseline = [w.get_hrv() for w in baseline if w.get_hrv() is not None]
            rhr_baseline = [
                float(w.get_resting_hr())  # type: ignore[arg-type]
                for w in baseline
                if w.get_resting_hr() is not None
            ]

            hrv_z = _zscore(latest_hrv, hrv_baseline) if latest_hrv is not None else None
            rhr_z = _zscore(float(latest_rhr), rhr_baseline) if latest_rhr is not None else None

            # Convert z to a 0-100 score (z=0 → 50, ±2 spans 0-100).
            def z_to_score(z: float | None, invert: bool = False) -> float | None:
                if z is None:
                    return None
                if invert:
                    z = -z
                return _clamp(50 + 25 * z, 0, 100)

            hrv_score = z_to_score(hrv_z)
            rhr_score = z_to_score(rhr_z, invert=True)
            sleep_score = latest.sleep_score
            ctl, atl, tsb = _ctl_atl_tsb(latest)
            tsb_score: float | None = None
            if tsb is not None:
                tsb_score = _clamp((tsb + 30) / 45 * 100, 0, 100)

            subj_values: list[int] = []
            for v in (latest.soreness, latest.fatigue, latest.mood):
                if v is not None:
                    subj_values.append(v)
            subj_score: float | None = None
            if subj_values:
                # 1 (worst) → 100, 5 (best) → 0 if it's a "negative-is-good" scale
                # intervals.icu uses 1=best, 4=worst for fatigue/soreness, but
                # 1=worst, 4=best for mood. We assume the integrated subjective
                # is "lower number = better" overall and invert here.
                subj_score = _clamp(100 - (statistics.fmean(subj_values) - 1) * 25, 0, 100)

            # Weighted aggregate; if a component is missing, redistribute its weight.
            weights = {
                "hrv": (hrv_score, 0.30),
                "rhr": (rhr_score, 0.20),
                "sleep": (sleep_score, 0.20),
                "tsb": (tsb_score, 0.20),
                "subjective": (subj_score, 0.10),
            }
            available = [(s, w) for s, w in weights.values() if s is not None]
            if not available:
                return ResponseBuilder.build_error_response(
                    "Not enough wellness signal to compute readiness", error_type="no_data"
                )
            total_w = sum(w for _, w in available)
            score = round(sum(s * w for s, w in available) / total_w, 1)

            if score >= 70:
                verdict = "GO"
            elif score >= 40:
                verdict = "CAUTION"
            else:
                verdict = "REST"

            data = {
                "date": latest.id,
                "score": score,
                "verdict": verdict,
                "components": {
                    "hrv": {"value": latest_hrv, "score": hrv_score, "z": hrv_z},
                    "rhr": {"value": latest_rhr, "score": rhr_score, "z": rhr_z},
                    "sleep_score": {"value": sleep_score, "score": sleep_score},
                    "tsb": {"value": tsb, "score": tsb_score, "ctl": ctl, "atl": atl},
                    "subjective": {
                        "soreness": latest.soreness,
                        "fatigue": latest.fatigue,
                        "mood": latest.mood,
                        "score": subj_score,
                    },
                },
            }
            return ResponseBuilder.build_response(data, query_type="readiness_score")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 2. get_training_load_trend
# ---------------------------------------------------------------------------


async def get_training_load_trend(
    days: Annotated[FlexInt, "How many days of CTL/ATL/TSB history to return"] = 42,
    ctx: Context | None = None,
) -> str:
    """Return CTL, ATL, TSB and 7-day ramp rate over the last `days` days.

    The series is built from the wellness endpoint (one row per day). The
    interpretation tag is one of: building, peaking, overreaching, tapering,
    detraining, or steady — chosen from the latest CTL slope and TSB.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            days_int = int(days) if days is not None else 42
            window = await _wellness_window(client, max(days_int, 14))
            if not window:
                return ResponseBuilder.build_error_response(
                    "No wellness data", error_type="no_data"
                )

            series = [
                {
                    "date": w.id,
                    "ctl": w.ctl,
                    "atl": w.atl,
                    "tsb": (
                        round(w.ctl - w.atl, 1) if w.ctl is not None and w.atl is not None else None
                    ),
                }
                for w in window[-days_int:]
            ]
            latest = window[-1]
            ramp_rate = latest.ramp_rate
            if (
                ramp_rate is None
                and len(window) >= 7
                and window[-7].ctl is not None
                and latest.ctl is not None
            ):
                ramp_rate = round(latest.ctl - window[-7].ctl, 1)

            tsb = (
                round(latest.ctl - latest.atl, 1)
                if latest.ctl is not None and latest.atl is not None
                else None
            )

            interpretation = "steady"
            if ramp_rate is not None and tsb is not None:
                if ramp_rate > 5 and tsb < -10:
                    interpretation = "overreaching"
                elif ramp_rate > 3:
                    interpretation = "building"
                elif ramp_rate < -3 and tsb > 5:
                    interpretation = "tapering"
                elif ramp_rate < -3:
                    interpretation = "detraining"
                elif tsb > 15:
                    interpretation = "peaking"

            data = {
                "series": series,
                "latest": {
                    "date": latest.id,
                    "ctl": latest.ctl,
                    "atl": latest.atl,
                    "tsb": tsb,
                    "ramp_rate_7d": ramp_rate,
                },
                "interpretation": interpretation,
            }
            return ResponseBuilder.build_response(data, query_type="training_load_trend")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 3. compare_workout_to_plan
# ---------------------------------------------------------------------------


async def compare_workout_to_plan(
    activity_id: Annotated[str, "Activity ID to compare against the planned workout"],
    ctx: Context | None = None,
) -> str:
    """Find the planned workout for an activity's date and score compliance 0-100.

    Compliance is the geometric mean of (actual / planned) clamped to [0, 1.5]
    for duration, distance and training load. 100 is on-target; lower means
    you under-did the planned work; over-100 is capped to flag overshoot.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            activity = await client.get_activity(activity_id=activity_id)
            day = str(activity.start_date_local)[:10]
            events = await client.get_events(oldest=day, newest=day)
            planned = next((e for e in events if (e.category or "").upper() == "WORKOUT"), None)
            if planned is None:
                return ResponseBuilder.build_response(
                    data={"activity_id": activity_id, "planned": None},
                    metadata={"message": f"No planned workout found for {day}"},
                )

            def ratio(actual: float | None, plan: float | None) -> float | None:
                if not actual or not plan:
                    return None
                return round(actual / plan, 3)

            ratios = {
                "duration": ratio(activity.moving_time, planned.moving_time),
                "distance": ratio(activity.distance, planned.distance or planned.distance_target),
                "training_load": ratio(activity.icu_training_load, planned.icu_training_load),
            }

            valid = [r for r in ratios.values() if r is not None]
            if not valid:
                compliance: float | None = None
            else:
                clamped = [_clamp(r, 0, 1.5) for r in valid]
                geomean = statistics.fmean(clamped)
                compliance = round(min(geomean, 1.0) * 100, 1)

            data = {
                "activity_id": activity_id,
                "activity_name": activity.name,
                "date": day,
                "planned": {
                    "name": planned.name,
                    "duration_seconds": planned.moving_time,
                    "distance_meters": planned.distance or planned.distance_target,
                    "training_load": planned.icu_training_load,
                },
                "actual": {
                    "duration_seconds": activity.moving_time,
                    "distance_meters": activity.distance,
                    "training_load": activity.icu_training_load,
                },
                "ratios": ratios,
                "compliance_score": compliance,
            }
            return ResponseBuilder.build_response(data, query_type="workout_compliance")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 4. get_zone_distribution
# ---------------------------------------------------------------------------


async def get_zone_distribution(
    days_back: Annotated[FlexInt, "Days of history to aggregate"] = 28,
    activity_type: Annotated[str | None, "Filter by activity type (e.g. 'Run', 'Ride')"] = None,
    ctx: Context | None = None,
) -> str:
    """Aggregate per-zone time across recent activities and tag the distribution.

    Reads HR histograms for each matching activity, sums the per-bin seconds
    into 5 HR zones derived from the user's max HR (taken from sport settings,
    falling back to 220-age if dob is known, else 190). Returns a verdict of
    polarized / pyramidal / threshold-heavy based on the Z1+Z2 vs Z4+Z5 ratio.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            today = datetime.now().date()
            days_back_int = int(days_back) if days_back is not None else 28
            oldest = (today - timedelta(days=days_back_int)).isoformat()
            acts = await client.get_activities(oldest=oldest, limit=100)
            if activity_type:
                acts = [a for a in acts if a.type == activity_type]
            if not acts:
                return ResponseBuilder.build_error_response(
                    f"No activities in the last {days_back_int} days for filter {activity_type}",
                    error_type="no_data",
                )

            sport_settings = await client.get_sport_settings()
            max_hr = next(
                (s.max_hr for s in sport_settings if s.max_hr is not None),
                None,
            )
            if max_hr is None:
                max_hr = 190

            zone_edges = [
                (0.50, 0.60),
                (0.60, 0.70),
                (0.70, 0.80),
                (0.80, 0.90),
                (0.90, 1.10),
            ]
            zone_seconds = [0] * 5

            for a in acts:
                try:
                    hist = await client.get_hr_histogram(a.id)
                except ICUAPIError:
                    continue
                for b in hist.bins:
                    midpoint = (b.min + b.max) / 2
                    pct = midpoint / max_hr
                    for i, (lo, hi) in enumerate(zone_edges):
                        if lo <= pct < hi:
                            zone_seconds[i] += b.secs or 0
                            break

            total = sum(zone_seconds)
            distribution = []
            for i, secs in enumerate(zone_seconds):
                distribution.append(
                    {
                        "zone": i + 1,
                        "seconds": secs,
                        "minutes": round(secs / 60, 1),
                        "percent": round(secs / total * 100, 1) if total else 0.0,
                    }
                )

            z12 = (zone_seconds[0] + zone_seconds[1]) / total if total else 0
            z45 = (zone_seconds[3] + zone_seconds[4]) / total if total else 0
            z3 = zone_seconds[2] / total if total else 0
            if z12 >= 0.75 and z45 >= 0.10 and z3 < 0.15:
                verdict = "polarized"
            elif z12 >= z3 >= z45:
                verdict = "pyramidal"
            elif z3 >= 0.30:
                verdict = "threshold_heavy"
            else:
                verdict = "mixed"

            data = {
                "max_hr_used": max_hr,
                "activity_count": len(acts),
                "distribution": distribution,
                "ratios": {
                    "easy_z1_z2": round(z12, 3),
                    "moderate_z3": round(z3, 3),
                    "hard_z4_z5": round(z45, 3),
                },
                "verdict": verdict,
            }
            return ResponseBuilder.build_response(data, query_type="zone_distribution")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 5. predict_race_time
# ---------------------------------------------------------------------------


async def predict_race_time(
    distance_km: Annotated[FlexFloatRequired, "Race distance in kilometres"],
    sport: Annotated[str, "'run' or 'ride'"] = "run",
    ctx: Context | None = None,
) -> str:
    """Predict a race finish time using the Riegel formula seeded with recent best efforts.

    For run we use exponent 1.06 (Riegel default). We anchor on the best
    pace effort with the longest available duration in the last 90 days.
    For ride we use the 20-min power × 0.95 → FTP and project a sustainable
    pace at FTP for the requested distance.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    distance_km = float(distance_km)

    try:
        async with ICUClient(config) as client:
            today = datetime.now().date()
            # Use a 365-day window — pace curves often need plenty of history
            # for the longest anchor effort to be meaningful.
            oldest = (today - timedelta(days=365)).isoformat()
            if sport.lower() == "run":
                curve = await client.get_pace_curves(oldest=oldest, type="Run")
                points = [p for p in curve.data if p.pace and p.secs]
                if not points:
                    return ResponseBuilder.build_error_response(
                        "No pace data in the last 365 days", error_type="no_data"
                    )
                # Pick the longest-duration anchor effort we have.
                anchor = max(points, key=lambda p: p.secs)
                # ``pace`` is min/km; convert to seconds/km, then derive the
                # anchor distance from secs/pace.
                anchor_seconds_per_km = (anchor.pace or 0) * 60
                if anchor_seconds_per_km <= 0:
                    return ResponseBuilder.build_error_response(
                        "Anchor effort has invalid pace", error_type="no_data"
                    )
                anchor_distance_km = anchor.secs / anchor_seconds_per_km
                # Riegel: T2 = T1 * (D2/D1) ** 1.06
                t1 = anchor.secs
                d1 = max(anchor_distance_km, 0.4)
                d2 = distance_km
                exponent = 1.06
                t2 = t1 * (d2 / d1) ** exponent
                pace = t2 / d2  # seconds/km
                data = {
                    "sport": "run",
                    "distance_km": distance_km,
                    "predicted_seconds": round(t2),
                    "predicted_time": _format_time(t2),
                    "predicted_pace_per_km": _format_pace(pace),
                    "anchor": {
                        "duration_seconds": anchor.secs,
                        "distance_km": round(d1, 2),
                        "pace_per_km": _format_pace(anchor_seconds_per_km),
                    },
                }
                return ResponseBuilder.build_response(data, query_type="race_prediction")

            # Ride
            power_curve = await client.get_power_curves(oldest=oldest, type="Ride")
            twenty = next(
                (p for p in power_curve.data if p.secs and abs(p.secs - 1200) < 60),
                None,
            )
            if not twenty or not twenty.watts:
                return ResponseBuilder.build_error_response(
                    "No 20-minute power effort in the last 90 days",
                    error_type="no_data",
                )
            ftp = twenty.watts * 0.95
            data = {
                "sport": "ride",
                "distance_km": distance_km,
                "estimated_ftp_watts": round(ftp, 1),
                "note": "Race-day power on the bike depends on aero/terrain; use FTP as the upper bound for sustained efforts and budget hills accordingly.",
            }
            return ResponseBuilder.build_response(data, query_type="race_prediction")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


def _format_time(seconds: float) -> str:
    seconds = int(seconds)
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _format_pace(seconds_per_km: float) -> str:
    m = int(seconds_per_km // 60)
    s = int(seconds_per_km % 60)
    return f"{m}:{s:02d} /km"


# ---------------------------------------------------------------------------
# 6. get_recovery_recommendation
# ---------------------------------------------------------------------------


async def get_recovery_recommendation(
    ctx: Context | None = None,
) -> str:
    """Combine readiness, recent load and what's planned today into a 1-line directive.

    The output is a structured ``recommendation`` plus the inputs we used so
    the coach can sanity-check the call.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            window = await _wellness_window(client, 60)
            if not window:
                return ResponseBuilder.build_error_response("No wellness data", "no_data")
            latest = window[-1]
            ctl, atl, tsb = _ctl_atl_tsb(latest)

            today = datetime.now().date().isoformat()
            events = await client.get_events(oldest=today, newest=today)
            planned = next((e for e in events if (e.category or "").upper() == "WORKOUT"), None)

            # Reuse the readiness scoring rules in a simple form here.
            latest_hrv_rec = latest.get_hrv()
            if tsb is not None and tsb < -25:
                rec = (
                    "REST: TSB is deeply negative; do an active-recovery walk or take the day off."
                )
            elif latest_hrv_rec is not None and len(window) >= 8:
                hrv_baseline = [w.get_hrv() for w in window[-30:-1] if w.get_hrv() is not None]
                z = _zscore(latest_hrv_rec, hrv_baseline)
                if z is not None and z < -1.5:
                    rec = (
                        "EASY: HRV is meaningfully suppressed; downgrade today's session to Z1-Z2."
                    )
                elif tsb is not None and tsb > 10:
                    rec = (
                        "GO HARD: form is positive and HRV is normal — execute the planned session."
                    )
                else:
                    rec = "STEADY: do today's planned session as written."
            elif tsb is not None and tsb > 10:
                rec = "GO HARD: form is positive — execute the planned session."
            else:
                rec = "STEADY: execute as planned, monitor RPE."

            data = {
                "recommendation": rec,
                "inputs": {
                    "tsb": tsb,
                    "ctl": ctl,
                    "atl": atl,
                    "hrv": latest.get_hrv(),
                    "rhr": latest.get_resting_hr(),
                    "sleep_score": latest.sleep_score,
                    "planned_today": planned.name if planned else None,
                },
            }
            return ResponseBuilder.build_response(data, query_type="recovery_recommendation")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 7. search_workouts_by_type
# ---------------------------------------------------------------------------


async def search_workouts_by_type(
    query: Annotated[str, "Substring to match against workout name/description"],
    ctx: Context | None = None,
) -> str:
    """Substring-search the athlete's workout library by name/description.

    Useful when you know what kind of session you want ("threshold",
    "vo2max", "long run") but not which folder it lives in.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            workouts = await client.list_workouts(query=query)
            data = {
                "query": query,
                "count": len(workouts),
                "workouts": [
                    {
                        "id": w.id,
                        "name": w.name,
                        "description": w.description,
                        "type": w.type,
                        "duration_seconds": w.moving_time,
                        "training_load": w.icu_training_load,
                    }
                    for w in workouts
                ],
            }
            return ResponseBuilder.build_response(data, query_type="workout_search")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 8. get_wellness_trends
# ---------------------------------------------------------------------------


async def get_wellness_trends(
    metric: Annotated[str, "Metric: 'hrv', 'rhr', 'weight', or 'sleep_score'"],
    days: Annotated[FlexInt, "How many days to include"] = 60,
    ctx: Context | None = None,
) -> str:
    """Time series + 7d/28d rolling averages + linear trend + anomaly flags.

    Anomalies are points more than 2 standard deviations from the 28-day
    rolling mean.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    metric_map = {
        "hrv": lambda w: w.get_hrv(),
        "rhr": lambda w: float(w.get_resting_hr()) if w.get_resting_hr() is not None else None,
        "weight": lambda w: w.weight,
        "sleep_score": lambda w: w.sleep_score,
    }
    if metric not in metric_map:
        return ResponseBuilder.build_error_response(
            f"Unknown metric '{metric}'. Choose from {list(metric_map)}.",
            error_type="validation_error",
        )

    try:
        async with ICUClient(config) as client:
            days_int = int(days) if days is not None else 60
            window = await _wellness_window(client, days_int)
            getter = metric_map[metric]
            series: list[dict[str, Any]] = []
            values: list[float] = []
            for w in window:
                v = getter(w)
                series.append({"date": w.id, "value": v})
                if v is not None:
                    values.append(float(v))

            if not values:
                return ResponseBuilder.build_error_response(
                    f"No '{metric}' data in window", error_type="no_data"
                )

            def rolling(window_size: int) -> list[float | None]:
                out: list[float | None] = []
                buf: list[float] = []
                for entry in series:
                    if entry["value"] is not None:
                        buf.append(float(entry["value"]))
                        if len(buf) > window_size:
                            buf.pop(0)
                        out.append(round(statistics.fmean(buf), 2) if buf else None)
                    else:
                        out.append(round(statistics.fmean(buf), 2) if buf else None)
                return out

            r7 = rolling(7)
            r28 = rolling(28)

            # Linear trend (least-squares slope per day) over indices.
            n = len(values)
            xs = list(range(n))
            mean_x = statistics.fmean(xs)
            mean_y = statistics.fmean(values)
            num = sum((xs[i] - mean_x) * (values[i] - mean_y) for i in range(n))
            den = sum((xs[i] - mean_x) ** 2 for i in range(n)) or 1.0
            slope_per_step = num / den

            stdev = statistics.pstdev(values) or 0.0
            anomalies: list[str] = []
            for i, entry in enumerate(series):
                v = entry["value"]
                base = r28[i]
                if v is not None and base is not None and stdev > 0:
                    if abs(float(v) - base) > 2 * stdev:
                        anomalies.append(entry["date"])

            data = {
                "metric": metric,
                "series": [
                    {**entry, "rolling_7": r7[i], "rolling_28": r28[i]}
                    for i, entry in enumerate(series)
                ],
                "trend": {
                    "slope_per_day": round(slope_per_step, 4),
                    "direction": (
                        "rising"
                        if slope_per_step > 0
                        else ("falling" if slope_per_step < 0 else "flat")
                    ),
                },
                "anomalies": anomalies,
            }
            return ResponseBuilder.build_response(data, query_type="wellness_trend")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 9. bulk_update_workouts_in_range
# ---------------------------------------------------------------------------


async def bulk_update_workouts_in_range(
    start_date: Annotated[str, "ISO date YYYY-MM-DD (inclusive)"],
    end_date: Annotated[str, "ISO date YYYY-MM-DD (inclusive)"],
    new_description: Annotated[
        str | None, "Replacement description; pass null to leave description alone"
    ] = None,
    new_name_prefix: Annotated[
        str | None, "If set, prepend this string to every workout's name"
    ] = None,
    ctx: Context | None = None,
) -> str:
    """Apply the same field updates to every WORKOUT event in a date range.

    Returns the IDs of updated events. This loops over the events one at a
    time because intervals.icu has no batch-update endpoint, but it bundles
    the work into a single tool call so the coach doesn't have to iterate.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            events = await client.get_events(oldest=start_date, newest=end_date)
            workouts = [e for e in events if (e.category or "").upper() == "WORKOUT"]
            updated: list[dict[str, Any]] = []
            for ev in workouts:
                payload: dict[str, Any] = {}
                if new_description is not None:
                    payload["description"] = new_description
                if new_name_prefix is not None and ev.name:
                    payload["name"] = new_name_prefix + ev.name
                if not payload:
                    continue
                try:
                    new_ev = await client.update_event(ev.id, payload)
                    updated.append({"id": new_ev.id, "name": new_ev.name})
                except ICUAPIError as e:
                    updated.append({"id": ev.id, "error": e.message[:200]})

            data = {
                "matched": len(workouts),
                "updated": updated,
                "fields_changed": list(
                    {
                        k
                        for k in ("description", "name")
                        if (k == "description" and new_description is not None)
                        or (k == "name" and new_name_prefix is not None)
                    }
                ),
            }
            return ResponseBuilder.build_response(data, query_type="bulk_update_workouts")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 10. get_weekly_summary
# ---------------------------------------------------------------------------


async def get_weekly_summary(
    week_offset: Annotated[int, "0 = this week, -1 = last week, +1 = next week"] = 0,
    ctx: Context | None = None,
) -> str:
    """Single-call weekly review: hours, TSS, by-sport breakdown, biggest workout, CTL change.

    'This week' is Monday-Sunday in the athlete's local calendar (we use
    server local time as a proxy).
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            today = datetime.now().date()
            monday = today - timedelta(days=today.weekday())
            monday = monday + timedelta(days=7 * week_offset)
            sunday = monday + timedelta(days=6)
            acts = await client.get_activities(
                oldest=monday.isoformat(), newest=sunday.isoformat(), limit=100
            )
            acts = [a for a in acts if monday <= a.start_date_local.date() <= sunday]

            total_seconds = sum(a.moving_time or 0 for a in acts)
            total_distance = sum(a.distance or 0 for a in acts)
            total_load = sum(a.icu_training_load or 0 for a in acts)

            by_sport: dict[str, dict[str, Any]] = {}
            for a in acts:
                key = a.type or "Unknown"
                d = by_sport.setdefault(
                    key,
                    {"count": 0, "seconds": 0, "distance_meters": 0, "training_load": 0},
                )
                d["count"] += 1
                d["seconds"] += a.moving_time or 0
                d["distance_meters"] += a.distance or 0
                d["training_load"] += a.icu_training_load or 0

            biggest = max(acts, key=lambda a: a.icu_training_load or 0, default=None)

            # CTL change across the week from wellness.
            wellness = await client.get_wellness(
                oldest=(monday - timedelta(days=1)).isoformat(),
                newest=sunday.isoformat(),
            )
            wellness = sorted([w for w in wellness if w.ctl is not None], key=lambda w: w.id)
            ctl_change: float | None = None
            if len(wellness) >= 2 and wellness[0].ctl is not None and wellness[-1].ctl is not None:
                ctl_change = round(wellness[-1].ctl - wellness[0].ctl, 1)

            data = {
                "week": {"start": monday.isoformat(), "end": sunday.isoformat()},
                "totals": {
                    "activities": len(acts),
                    "moving_seconds": total_seconds,
                    "moving_hours": round(total_seconds / 3600, 1),
                    "distance_km": round(total_distance / 1000, 1),
                    "training_load": total_load,
                },
                "by_sport": by_sport,
                "biggest_workout": (
                    {
                        "id": biggest.id,
                        "name": biggest.name,
                        "type": biggest.type,
                        "training_load": biggest.icu_training_load,
                    }
                    if biggest is not None
                    else None
                ),
                "ctl_change": ctl_change,
            }
            return ResponseBuilder.build_response(data, query_type="weekly_summary")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 11. get_event_by_name_and_date
# ---------------------------------------------------------------------------


async def get_event_by_name_and_date(
    name_contains: Annotated[str, "Partial name to match (case-insensitive)"],
    date: Annotated[str, "Date in YYYY-MM-DD format"],
    ctx: Context | None = None,
) -> str:
    """Lookup helper: find a calendar event by partial name match + date.

    Returns the event ID and full details. Useful when you know
    "the Long Run on Wednesday" but don't have the event ID.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            events = await client.get_events(oldest=date, newest=date)
            needle = name_contains.lower()
            matches = [e for e in events if e.name and needle in e.name.lower()]
            if not matches:
                return ResponseBuilder.build_error_response(
                    f"No event matching '{name_contains}' on {date}",
                    error_type="no_data",
                )
            results: list[dict[str, Any]] = []
            for e in matches:
                results.append(
                    {
                        "id": e.id,
                        "event_id": e.id,
                        "name": e.name,
                        "category": e.category,
                        "type": e.type,
                        "date": e.start_date_local,
                        "duration_seconds": e.moving_time,
                        "distance_meters": e.distance or e.distance_target,
                        "training_load": e.icu_training_load,
                        "description": e.description,
                    }
                )
            data = {"matches": results, "count": len(results)}
            return ResponseBuilder.build_response(data, query_type="event_lookup")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 12. get_interval_paces
# ---------------------------------------------------------------------------


async def get_interval_paces(
    activity_id: Annotated[str, "Activity ID to analyze"],
    only_work: Annotated[
        str | None, "If 'true' (default), filter out REST/recovery intervals"
    ] = "true",
    ctx: Context | None = None,
) -> str:
    """Wrapper around get_activity_intervals that returns a clean pace table.

    Each row includes: interval #, type (WORK/REST/etc.), duration, distance,
    pace (min/km), HR avg, HR max. Recovery intervals are hidden by default
    for a cleaner coaching view.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            resp = await client.get_activity_intervals(activity_id)
            intervals = resp.intervals

            if not intervals:
                return ResponseBuilder.build_error_response(
                    f"No intervals found for activity {activity_id}",
                    error_type="no_data",
                )

            filter_work = only_work is None or only_work.lower() in ("true", "1", "yes")
            rows: list[dict[str, Any]] = []
            idx = 0
            for iv in intervals:
                iv_type = (iv.type or "UNKNOWN").upper()
                if filter_work and iv_type in ("REST", "RECOVERY"):
                    continue
                idx += 1
                duration_s = iv.duration or iv.moving_time or 0
                dist_m = iv.distance or 0
                pace: str | None = None
                if dist_m > 0 and duration_s > 0:
                    secs_per_km = duration_s / (dist_m / 1000)
                    pace = _format_pace(secs_per_km)
                rows.append(
                    {
                        "interval": idx,
                        "type": iv_type,
                        "label": iv.label,
                        "duration_seconds": duration_s,
                        "distance_meters": round(dist_m, 1) if dist_m else None,
                        "pace_per_km": pace,
                        "avg_hr": round(iv.average_heartrate) if iv.average_heartrate else None,
                        "max_hr": round(iv.max_heartrate) if iv.max_heartrate else None,
                        "avg_watts": round(iv.average_watts) if iv.average_watts else None,
                        "avg_cadence": round(iv.average_cadence, 1) if iv.average_cadence else None,
                    }
                )

            data = {
                "activity_id": activity_id,
                "intervals": rows,
                "count": len(rows),
                "filter": "work_only" if filter_work else "all",
            }
            return ResponseBuilder.build_response(data, query_type="interval_paces")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 13. replace_workout_with_race
# ---------------------------------------------------------------------------


async def replace_workout_with_race(
    event_id: Annotated[int, "Event ID of the workout to replace"],
    race_name: Annotated[str, "Name of the race (e.g. 'Parkrun 5K')"],
    race_distance_km: Annotated[FlexFloatRequired, "Race distance in kilometres"],
    race_duration_seconds: Annotated[FlexInt, "Expected race duration in seconds"] = None,
    warmup_km: Annotated[FlexFloat, "Warm-up distance in km (default 2.5)"] = 2.5,
    cooldown_km: Annotated[FlexFloat, "Cool-down distance in km (default 2.5)"] = 2.5,
    race_start_time: Annotated[str, "Race start time HH:MM (default 09:00)"] = "09:00",
    ctx: Context | None = None,
) -> str:
    """Replace a planned workout with a 3-event race block (warmup → race → cooldown).

    Creates three properly-timed events on the same date as the original event:
    1. Warm-up run (easy pace, ~6:00/km assumed for duration calc)
    2. Race event (RACE category)
    3. Cool-down run (easy pace)

    The original workout event is updated to become the warm-up.
    Returns all three event IDs.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    race_distance_km = float(race_distance_km)
    warmup_km_f = float(warmup_km) if warmup_km is not None else 2.5
    cooldown_km_f = float(cooldown_km) if cooldown_km is not None else 2.5

    # Estimate durations at easy pace (~6:00/km) for warmup/cooldown
    easy_pace_secs_per_km = 360  # 6:00/km
    warmup_secs = int(warmup_km_f * easy_pace_secs_per_km)
    cooldown_secs = int(cooldown_km_f * easy_pace_secs_per_km)
    race_secs = (
        int(race_duration_seconds)
        if race_duration_seconds is not None
        else int(race_distance_km * 300)
    )

    try:
        async with ICUClient(config) as client:
            # Get the original event to find its date
            original = await client.get_event(event_id)
            date_str = original.start_date_local[:10]

            # Parse the race start time
            h, m = (race_start_time.split(":") + ["00"])[:2]
            warmup_start = f"{date_str}T{int(h):02d}:{max(0, int(m) - 30):02d}:00"
            race_start = f"{date_str}T{int(h):02d}:{int(m):02d}:00"

            # 1. Update original event → warmup
            warmup_data: dict[str, Any] = {
                "name": f"WU: {race_name}",
                "description": f"Easy warm-up before {race_name}. {warmup_km_f}km at comfortable pace.",
                "start_date_local": warmup_start,
                "moving_time": warmup_secs,
                "distance": int(warmup_km_f * 1000),
                "category": "WORKOUT",
                "type": "Run",
            }
            warmup_ev = await client.update_event(event_id, warmup_data)

            # 2. Create race event
            race_data: dict[str, Any] = {
                "start_date_local": race_start,
                "name": race_name,
                "category": "RACE",
                "type": "Run",
                "moving_time": race_secs,
                "distance": int(race_distance_km * 1000),
            }
            race_ev = await client.create_event(race_data)

            # 3. Create cooldown event
            cd_data: dict[str, Any] = {
                "start_date_local": race_start,  # same time-slot, intervals.icu sorts
                "name": f"CD: {race_name}",
                "category": "WORKOUT",
                "type": "Run",
                "description": f"Easy cool-down after {race_name}. {cooldown_km_f}km easy.",
                "moving_time": cooldown_secs,
                "distance": int(cooldown_km_f * 1000),
            }
            cd_ev = await client.create_event(cd_data)

            data = {
                "date": date_str,
                "race_name": race_name,
                "events": {
                    "warmup": {
                        "id": warmup_ev.id,
                        "name": warmup_ev.name,
                        "duration_seconds": warmup_secs,
                        "distance_km": warmup_km_f,
                    },
                    "race": {
                        "id": race_ev.id,
                        "name": race_ev.name,
                        "duration_seconds": race_secs,
                        "distance_km": race_distance_km,
                    },
                    "cooldown": {
                        "id": cd_ev.id,
                        "name": cd_ev.name,
                        "duration_seconds": cooldown_secs,
                        "distance_km": cooldown_km_f,
                    },
                },
                "total_distance_km": round(warmup_km_f + race_distance_km + cooldown_km_f, 1),
                "total_duration_seconds": warmup_secs + race_secs + cooldown_secs,
            }
            return ResponseBuilder.build_response(data, query_type="race_block")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 14. estimate_current_fitness
# ---------------------------------------------------------------------------


async def estimate_current_fitness(
    ctx: Context | None = None,
) -> str:
    """Comprehensive fitness snapshot combining multiple data sources.

    Returns a coach-ready JSON with:
    - Current CTL/ATL/TSB
    - Readiness score
    - Peak efforts from last 30 days (pace curves)
    - Zone distribution last 28 days
    - Estimated threshold pace (from best 20-30min tempo effort)
    - Recent hard-effort interval paces (top 3 recent structured sessions)

    Single call that replaces 6+ individual tool calls.
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            today = datetime.now().date()
            oldest_30 = (today - timedelta(days=30)).isoformat()
            oldest_90 = (today - timedelta(days=90)).isoformat()

            # --- CTL/ATL/TSB from wellness ---
            window = await _wellness_window(client, 60)
            fitness_block: dict[str, Any] = {}
            readiness_block: dict[str, Any] = {}
            if window:
                latest = window[-1]
                ctl, atl, tsb = _ctl_atl_tsb(latest)
                fitness_block = {
                    "date": latest.id,
                    "ctl": ctl,
                    "atl": atl,
                    "tsb": tsb,
                    "ramp_rate": latest.ramp_rate,
                }
                # Simple readiness
                latest_hrv = latest.get_hrv()
                readiness_block = {
                    "hrv": latest_hrv,
                    "rhr": latest.get_resting_hr(),
                    "sleep_score": latest.sleep_score,
                }

            # --- Pace curves (last 90 days) ---
            pace_block: dict[str, Any] = {}
            threshold_pace: str | None = None
            try:
                pace_curve = await client.get_pace_curves(oldest=oldest_90, type="Run")
                points = [p for p in pace_curve.data if p.pace and p.secs]
                if points:
                    # Key efforts: ~5K, ~10K, ~HM equivalent distances by duration
                    key_efforts: list[dict[str, Any]] = []
                    for target_s, label in [
                        (300, "5min"),
                        (600, "10min"),
                        (1200, "20min"),
                        (1800, "30min"),
                        (3600, "60min"),
                    ]:
                        closest = min(points, key=lambda p: abs(p.secs - target_s))
                        if closest.pace:
                            key_efforts.append(
                                {
                                    "duration_label": label,
                                    "duration_seconds": closest.secs,
                                    "pace_per_km": _format_pace(closest.pace * 60),
                                }
                            )
                    pace_block["key_efforts"] = key_efforts

                    # Estimate threshold pace from best 20-30min effort
                    tempo_points = [p for p in points if 1200 <= p.secs <= 1800 and p.pace]
                    if tempo_points:
                        best_tempo = min(tempo_points, key=lambda p: p.pace or 999)
                        if best_tempo.pace:
                            threshold_pace = _format_pace(best_tempo.pace * 60)
                            pace_block["estimated_threshold_pace"] = threshold_pace
            except ICUAPIError:
                pass

            # --- Zone distribution (last 28 days) ---
            zone_block: dict[str, Any] = {}
            try:
                acts = await client.get_activities(oldest=oldest_30, limit=100)
                run_acts = [a for a in acts if a.type == "Run"]
                if run_acts:
                    sport_settings = await client.get_sport_settings()
                    max_hr = next((s.max_hr for s in sport_settings if s.max_hr is not None), 190)
                    zone_edges = [
                        (0.50, 0.60),
                        (0.60, 0.70),
                        (0.70, 0.80),
                        (0.80, 0.90),
                        (0.90, 1.10),
                    ]
                    zone_seconds = [0] * 5
                    for a in run_acts:
                        try:
                            hist = await client.get_hr_histogram(a.id)
                            for b in hist.bins:
                                midpoint = (b.min + b.max) / 2
                                pct = midpoint / max_hr
                                for i, (lo, hi) in enumerate(zone_edges):
                                    if lo <= pct < hi:
                                        zone_seconds[i] += b.secs or 0
                                        break
                        except ICUAPIError:
                            continue
                    total = sum(zone_seconds)
                    if total:
                        zone_block = {
                            f"Z{i + 1}_minutes": round(s / 60, 1)
                            for i, s in enumerate(zone_seconds)
                        }
                        zone_block["total_minutes"] = round(total / 60, 1)
            except ICUAPIError:
                pass

            # --- Recent structured sessions (top 3 with intervals) ---
            recent_intervals: list[dict[str, Any]] = []
            try:
                recent_acts = await client.get_activities(oldest=oldest_30, limit=30)
                structured_count = 0
                for a in recent_acts:
                    if structured_count >= 3:
                        break
                    try:
                        ivs = await client.get_activity_intervals(a.id)
                        work_ivs = [iv for iv in ivs.intervals if (iv.type or "").upper() == "WORK"]
                        if not work_ivs:
                            continue
                        structured_count += 1
                        session_rows: list[dict[str, Any]] = []
                        for iv in work_ivs[:6]:  # Max 6 intervals per session
                            dur = iv.duration or iv.moving_time or 0
                            dist = iv.distance or 0
                            pace_str = None
                            if dist > 0 and dur > 0:
                                pace_str = _format_pace(dur / (dist / 1000))
                            session_rows.append(
                                {
                                    "duration_s": dur,
                                    "distance_m": round(dist, 1) if dist else None,
                                    "pace": pace_str,
                                    "avg_hr": round(iv.average_heartrate)
                                    if iv.average_heartrate
                                    else None,
                                }
                            )
                        recent_intervals.append(
                            {
                                "activity_id": a.id,
                                "name": a.name,
                                "date": str(a.start_date_local)[:10],
                                "type": a.type,
                                "work_intervals": session_rows,
                            }
                        )
                    except ICUAPIError:
                        continue
            except ICUAPIError:
                pass

            # --- VDOT estimate ---
            vdot: float | None = None
            if threshold_pace:
                # Rough VDOT from threshold pace: VDOT ≈ 210 / (threshold_min_per_km)
                # where threshold is in minutes. Very rough but directionally useful.
                try:
                    parts = threshold_pace.replace(" /km", "").split(":")
                    t_min = int(parts[0]) + int(parts[1]) / 60
                    if t_min > 0:
                        vdot = round(210 / t_min, 1)
                except (ValueError, IndexError):
                    pass

            data = {
                "fitness": fitness_block,
                "readiness": readiness_block,
                "pace_curves": pace_block,
                "zone_distribution": zone_block,
                "recent_structured_sessions": recent_intervals,
                "estimated_vdot": vdot,
                "estimated_threshold_pace": threshold_pace,
            }
            return ResponseBuilder.build_response(data, query_type="fitness_snapshot")

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")


# ---------------------------------------------------------------------------
# 15. plan_week_from_ics
# ---------------------------------------------------------------------------


async def plan_week_from_ics(
    ics_url: Annotated[str, "URL to an .ics calendar feed (e.g. from Runna)"],
    week_offset: Annotated[FlexInt, "0 = this week, 1 = next week, -1 = last week"] = 0,
    ctx: Context | None = None,
) -> str:
    """Sync planned run workouts from an ICS feed into intervals.icu for a given week.

    1. Fetches the ICS file via HTTP
    2. Parses VEVENT blocks for the target week (Monday-Sunday)
    3. For each ICS event, finds an existing intervals.icu event on the same day
       with type=="Run" and updates name+description+duration to match
    4. If no existing event, creates a new one
    5. Existing run events without an ICS match are left untouched

    Returns a summary: {matched, created, updated, untouched, conflicts}
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    import re

    import httpx as httpx_lib

    week_offset_int = int(week_offset) if week_offset is not None else 0

    # Calculate target week (Mon-Sun)
    today = datetime.now().date()
    monday = today - timedelta(days=today.weekday()) + timedelta(weeks=week_offset_int)
    sunday = monday + timedelta(days=6)

    try:
        # 1. Fetch ICS
        async with httpx_lib.AsyncClient(timeout=30.0) as http:
            resp = await http.get(ics_url)
            resp.raise_for_status()
            ics_text = resp.text

        # 2. Parse VEVENT blocks (simple regex parser — no icalendar dependency)
        ics_events: list[dict[str, str]] = []
        for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", ics_text, re.DOTALL):
            ev: dict[str, str] = {}
            for line in block.strip().splitlines():
                line = line.strip()
                if line.startswith("DTSTART"):
                    # Handle DTSTART;VALUE=DATE:20260418 or DTSTART:20260418T090000
                    val = line.split(":", 1)[-1].strip()
                    ev["dtstart"] = val
                elif line.startswith("SUMMARY"):
                    ev["summary"] = line.split(":", 1)[-1].strip()
                elif line.startswith("DESCRIPTION"):
                    ev["description"] = line.split(":", 1)[-1].strip().replace("\\n", "\n")
                elif line.startswith("DURATION"):
                    ev["duration"] = line.split(":", 1)[-1].strip()

            if "dtstart" in ev:
                # Parse date from dtstart
                dt_str = ev["dtstart"][:8]  # YYYYMMDD
                try:
                    dt = datetime.strptime(dt_str, "%Y%m%d").date()
                except ValueError:
                    continue
                if monday <= dt <= sunday:
                    ev["date"] = dt.isoformat()
                    ics_events.append(ev)

        # 3. Get existing intervals.icu events for the week
        async with ICUClient(config) as client:
            existing = await client.get_events(oldest=monday.isoformat(), newest=sunday.isoformat())
            existing_runs: dict[str, list[Any]] = {}  # date -> list of run events
            for e in existing:
                if e.type and e.type.lower() == "run":
                    d = e.start_date_local[:10]
                    existing_runs.setdefault(d, []).append(e)

            # 4. Match and sync
            matched = 0
            created = 0
            updated = 0
            untouched = 0
            conflicts: list[dict[str, Any]] = []
            used_event_ids: set[int] = set()

            # Parse ICS duration (PT30M, PT1H30M, etc.)
            def parse_ics_duration(dur_str: str) -> int | None:
                m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur_str)
                if not m:
                    return None
                hours = int(m.group(1) or 0)
                mins = int(m.group(2) or 0)
                secs = int(m.group(3) or 0)
                return hours * 3600 + mins * 60 + secs

            for ics_ev in ics_events:
                date = ics_ev.get("date", "")
                name = ics_ev.get("summary", "Run")
                desc = ics_ev.get("description", "")
                dur_secs: int | None = None
                if "duration" in ics_ev:
                    dur_secs = parse_ics_duration(ics_ev["duration"])

                day_runs = existing_runs.get(date, [])
                available = [r for r in day_runs if r.id not in used_event_ids]

                if available:
                    # Update the first available run event
                    target = available[0]
                    used_event_ids.add(target.id)
                    payload: dict[str, Any] = {
                        "name": name,
                        "description": desc,
                    }
                    if dur_secs:
                        payload["moving_time"] = dur_secs
                    await client.update_event(target.id, payload)
                    updated += 1
                    matched += 1
                else:
                    # Create new event
                    new_ev: dict[str, Any] = {
                        "start_date_local": f"{date}T10:00:00",
                        "name": name,
                        "category": "WORKOUT",
                        "type": "Run",
                    }
                    if desc:
                        new_ev["description"] = desc
                    if dur_secs:
                        new_ev["moving_time"] = dur_secs
                    await client.create_event(new_ev)
                    created += 1

            # Count untouched
            for _date, runs in existing_runs.items():
                for r in runs:
                    if r.id not in used_event_ids:
                        untouched += 1

            data = {
                "week": {"start": monday.isoformat(), "end": sunday.isoformat()},
                "ics_events_in_week": len(ics_events),
                "matched": matched,
                "created": created,
                "updated": updated,
                "untouched": untouched,
                "conflicts": conflicts,
            }
            return ResponseBuilder.build_response(data, query_type="ics_sync")

    except httpx_lib.HTTPError as e:
        return ResponseBuilder.build_error_response(
            f"Failed to fetch ICS: {e}", error_type="http_error"
        )
    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
