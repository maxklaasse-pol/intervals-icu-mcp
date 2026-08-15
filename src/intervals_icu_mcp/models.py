"""Pydantic models for Intervals.icu API responses."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# Type aliases for common enums
ActivityType = Literal["Ride", "Run", "Swim", "Walk", "Hike", "VirtualRide", "VirtualRun", "Other"]
EventCategory = Literal["WORKOUT", "NOTE", "RACE", "GOAL"]


# ==================== Athlete Models ====================


class SportSettings(BaseModel):
    """Sport-specific settings for an athlete.

    The intervals.icu API returns one entry per sport-group; each entry has a
    ``types`` array (e.g. ``["Ride", "VirtualRide"]``) of activity types it
    applies to, and threshold/zone fields. We expose ``type`` as a convenience
    alias that returns the first entry of ``types``.
    """

    id: int
    athlete_id: str | None = None
    types: list[str] = Field(default_factory=list[str])
    ftp: int | None = None
    indoor_ftp: int | None = None
    lthr: int | None = None
    max_hr: int | None = None
    threshold_pace: float | None = None  # Run/swim threshold pace (per sport-specific units)
    pace_units: str | None = None
    power_zones: list[float] | None = None
    power_zone_names: list[str] | None = None
    hr_zones: list[float] | None = None
    hr_zone_names: list[str] | None = None
    pace_zones: list[float] | None = None
    pace_zone_names: list[str] | None = None
    best_effort_distances: list[float] | None = None
    sweet_spot_min: int | None = None
    sweet_spot_max: int | None = None
    warmup_time: int | None = None
    cooldown_time: int | None = None

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    @property
    def type(self) -> str | None:
        """Convenience: first activity type this entry applies to."""
        return self.types[0] if self.types else None

    # Backwards-compat alias for older callers expecting ``fthr``.
    @property
    def fthr(self) -> int | None:
        return self.lthr

    @property
    def pace_threshold(self) -> float | None:
        return self.threshold_pace

    @property
    def swim_threshold(self) -> float | None:
        # Swim threshold uses the same threshold_pace field (units differ).
        if self.types and any(t.lower().endswith("swim") for t in self.types):
            return self.threshold_pace
        return None


class AthleteBike(BaseModel):
    """Bike entry on the athlete profile."""

    id: str | None = None
    name: str | None = None
    distance: float | None = None
    primary: bool | None = None

    model_config = ConfigDict(extra="allow")


class AthleteShoe(BaseModel):
    """Shoe entry on the athlete profile."""

    id: str | None = None
    name: str | None = None
    distance: float | None = None
    primary: bool | None = None

    model_config = ConfigDict(extra="allow")


class Athlete(BaseModel):
    """Full athlete profile information.

    NOTE: ``ctl`` / ``atl`` / ``tsb`` / ``ramp_rate`` are NOT returned by
    ``GET /athlete/{id}``. They are read from the wellness endpoint instead;
    see ``ICUClient.get_fitness_summary``. They remain on the model only for
    back-compat with code that may set them after the fact.
    """

    id: str
    name: str | None = None
    firstname: str | None = None
    lastname: str | None = None
    email: str | None = None
    weight: float | None = None
    dob: str | None = None
    sex: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    timezone: str | None = None
    locale: str | None = None
    measurement_preference: str | None = None
    created: datetime | None = None
    bikes: list[AthleteBike] = Field(default_factory=list[AthleteBike])
    shoes: list[AthleteShoe] = Field(default_factory=list[AthleteShoe])
    sport_settings: list[SportSettings] = Field(default_factory=list[SportSettings])

    # Wellness-derived fields (filled in by client.get_athlete when available).
    ctl: float | None = None
    atl: float | None = None
    tsb: float | None = None
    ramp_rate: float | None = None

    model_config = ConfigDict(extra="allow")


class AthleteProfile(BaseModel):
    """Simplified athlete profile."""

    id: str
    name: str
    email: str | None = None
    weight: float | None = None
    ctl: float | None = None
    atl: float | None = None
    tsb: float | None = None


# ==================== Activity Models ====================


class ActivitySummary(BaseModel):
    """Summary representation of an activity (for lists)."""

    id: str
    start_date_local: datetime
    name: str | None = None
    type: str | None = None
    distance: float | None = None
    moving_time: int | None = None
    elapsed_time: int | None = None
    total_elevation_gain: float | None = None
    average_speed: float | None = None
    average_heartrate: int | None = None
    average_watts: int | None = None
    normalized_power: int | None = None
    average_cadence: float | None = None
    icu_training_load: int | None = None
    icu_intensity: float | None = None


class Activity(ActivitySummary):
    """Detailed activity with full information."""

    athlete_id: str | None = None
    description: str | None = None
    calories: int | None = None
    carbs_ingested: int | None = None
    device_name: str | None = None
    max_heartrate: int | None = None
    max_speed: float | None = None
    max_watts: int | None = None
    max_cadence: float | None = None
    weighted_average_watts: int | None = None
    variability_index: float | None = None
    efficiency_factor: float | None = None
    tss: float | None = None
    hrss: float | None = None
    trimp: float | None = None
    feel: int | None = None
    perceived_exertion: int | None = None
    compliance: float | None = None
    avg_lr_balance: float | None = None
    commute: bool | None = None
    trainer: bool | None = None
    indoor: bool | None = None
    analyzed: str | None = None


class ActivitySearchResult(BaseModel):
    """Search result for activities."""

    id: str
    name: str | None = None
    start_date_local: datetime
    type: str | None = None
    distance: float | None = None
    moving_time: int | None = None


# ==================== Wellness Models ====================


class Wellness(BaseModel):
    """Wellness record with health metrics."""

    id: str  # ISO-8601 date
    weight: float | None = None
    resting_hr: int | None = Field(None, alias="restingHR")
    hrv: float | None = None
    hrv_sdnn: float | None = Field(None, alias="hrvSDNN")
    sleep_secs: int | None = Field(None, alias="sleepSecs")
    sleep_quality: int | None = Field(None, alias="sleepQuality")
    sleep_score: float | None = Field(None, alias="sleepScore")
    avg_sleeping_hr: float | None = Field(None, alias="avgSleepingHR")
    fatigue: int | None = None
    soreness: int | None = None
    stress: int | None = None
    mood: int | None = None
    motivation: int | None = None
    injury: int | None = None
    spo2: float | None = None
    respiration: float | None = None
    hydration: int | None = None
    hydration_volume: float | None = Field(None, alias="hydrationVolume")
    kcal_consumed: int | None = Field(None, alias="kcalConsumed")
    menstrual_phase: str | None = Field(None, alias="menstrualPhase")
    systolic: int | None = None
    diastolic: int | None = None
    blood_glucose: float | None = Field(None, alias="bloodGlucose")
    lactate: float | None = None
    body_fat: float | None = Field(None, alias="bodyFat")
    readiness: float | None = None
    baevsky_si: float | None = Field(None, alias="baevskySI")
    steps: int | None = None
    comments: str | None = None
    ctl: float | None = None
    atl: float | None = None
    tsb: float | None = None  # Training Stress Balance
    ctl_load: float | None = Field(None, alias="ctlLoad")
    atl_load: float | None = Field(None, alias="atlLoad")
    ramp_rate: float | None = Field(None, alias="rampRate")
    updated: datetime | None = None

    # Allow unknown fields so callers can fall back to alternate HRV field
    # names (some Garmin-synced wellness rows surface HRV under keys like
    # ``hrvNight`` or ``restingHRV`` that aren't in our typed schema).
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    def get_hrv(self) -> float | None:
        """Return HRV value, trying multiple known field name variants."""
        if self.hrv is not None:
            return self.hrv
        if self.hrv_sdnn is not None:
            return self.hrv_sdnn
        extras = self.model_extra or {}
        for key in (
            "hrvRMSSD",
            "hrv_rmssd",
            "hrvNight",
            "hrv_night",
            "hrvMorning",
            "hrv_morning",
            "restingHRV",
            "resting_hrv",
            "hrv4",
        ):
            v = extras.get(key)
            if v is not None:
                try:
                    return float(v)
                except (TypeError, ValueError):
                    continue
        return None

    def get_resting_hr(self) -> int | None:
        """Return RHR, trying alternate field names."""
        if self.resting_hr is not None:
            return self.resting_hr
        extras = self.model_extra or {}
        for key in ("restingHR", "resting_hr", "rhr", "RHR"):
            v = extras.get(key)
            if v is not None:
                try:
                    return int(v)
                except (TypeError, ValueError):
                    continue
        return None


# ==================== Event/Calendar Models ====================


class Event(BaseModel):
    """Calendar event (planned workout, note, race, etc.)."""

    id: int
    start_date_local: str  # ISO-8601 date
    category: str | None = None  # WORKOUT, RACE_A/B/C, NOTE, PLAN, HOLIDAY, TARGET, ...
    name: str | None = None
    description: str | None = None
    type: str | None = None
    distance: float | None = None
    distance_target: float | None = None
    moving_time: int | None = None
    icu_training_load: int | None = Field(None, alias="icu_training_load")
    icu_intensity: float | None = Field(None, alias="icu_intensity")
    icu_atl: float | None = Field(None, alias="icu_atl")
    icu_ctl: float | None = Field(None, alias="icu_ctl")
    joules: int | None = None
    joules_above_ftp: int | None = Field(None, alias="joules_above_ftp")
    color: str | None = None
    hide_from_athlete: bool | None = Field(None, alias="hide_from_athlete")
    athlete_cannot_edit: bool | None = Field(None, alias="athlete_cannot_edit")
    external_id: str | None = Field(None, alias="external_id")
    created_by_id: str | None = Field(None, alias="created_by_id")

    model_config = ConfigDict(populate_by_name=True)


# ==================== Workout Library Models ====================


class Workout(BaseModel):
    """Workout from library."""

    id: int
    athlete_id: str | None = Field(None, alias="athlete_id")
    name: str | None = None
    description: str | None = None
    folder_id: int | None = Field(None, alias="folder_id")
    moving_time: int | None = Field(None, alias="moving_time")
    distance: float | None = None
    icu_training_load: int | None = Field(None, alias="icu_training_load")
    icu_intensity: float | None = Field(None, alias="icu_intensity")
    joules: int | None = None
    joules_above_ftp: int | None = Field(None, alias="joules_above_ftp")
    indoor: bool | None = None
    color: str | None = None
    type: str | None = None

    model_config = ConfigDict(populate_by_name=True)


class Folder(BaseModel):
    """Workout folder or training plan.

    Folders may be a plain folder, a training plan, or a nested container with
    ``children`` (which can themselves be folders or workouts). The intervals
    API returns a single root list from ``/folders``.
    """

    id: int
    athlete_id: str | None = None
    type: str | None = None  # FOLDER or PLAN
    name: str | None = None
    description: str | None = None
    children: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    visibility: str | None = None
    num_workouts: int | None = None
    start_date_local: str | None = None
    duration_weeks: int | None = None
    hours_per_week_min: int | None = None
    hours_per_week_max: int | None = None
    activity_types: list[str] | None = None
    blurb: str | None = None

    model_config = ConfigDict(populate_by_name=True, extra="allow")


# ==================== Power Curve Models ====================


class DataCurvePt(BaseModel):
    """Single (synthetic) point on a power/HR/pace curve.

    The API does not return points in this shape — it returns parallel arrays
    inside a ``CurveBucket``. We synthesise these point objects in the client
    so callers can iterate as if it were a list of points.
    """

    secs: int
    watts: float | None = None
    bpm: float | None = None
    pace: float | None = None
    src_activity_id: str | None = None
    date: str | None = None


class CurveBucket(BaseModel):
    """One bucket of a curve from intervals.icu.

    The API returns each bucket as parallel arrays. Power and HR curves are
    indexed by ``secs`` (duration); pace curves are indexed by ``distance``
    instead. ``values[i]`` is the metric value at index i, and
    ``activity_id[i]`` is the activity that produced it.
    """

    id: str | None = None
    label: str | None = None
    start_date_local: str | None = None
    end_date_local: str | None = None
    days: int | None = None
    secs: list[int] | None = None
    distance: list[float] | None = None  # pace curves only
    values: list[float | None] = Field(default_factory=list[float | None])
    activity_id: list[str | None] = Field(default_factory=list[str | None])
    watts: list[float | None] | None = None  # power-curves only
    type: str | None = None  # PaceCurve buckets carry "type": "PACE"

    model_config = ConfigDict(extra="allow")


class _CurveBase(BaseModel):
    """Common shape: ``{list: [bucket, ...], activities: {id: ...}}``."""

    list_: list[CurveBucket] = Field(default_factory=list[CurveBucket], alias="list")
    activities: dict[str, dict[str, Any]] = Field(default_factory=dict[str, dict[str, Any]])

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    @property
    def buckets(self) -> list[CurveBucket]:
        return self.list_

    def _metric_attr(self) -> str:
        return "watts"

    @property
    def data(self) -> list[DataCurvePt]:
        """Synthesise list of points from the first (longest) bucket.

        - Power curves: ``secs`` array is duration; ``watts`` array is the
          absolute watts and ``values`` is W/kg. We surface watts.
        - HR curves: ``secs`` array is duration; ``values`` is bpm.
        - Pace curves: ``distance`` array is metres; ``values`` is the
          elapsed time IN SECONDS for that distance. We compute the pace as
          min/km and store the duration in seconds.
        """
        if not self.list_:
            return []
        bucket = self.list_[0]
        metric = self._metric_attr()

        secs_axis = bucket.secs
        dist_axis = bucket.distance
        if secs_axis is None and dist_axis is None:
            return []

        if metric == "pace":
            # Pace curve: iterate over distance bins.
            points: list[DataCurvePt] = []
            n = min(len(dist_axis or []), len(bucket.values))
            for i in range(n):
                secs_v = bucket.values[i]
                dist_m = (dist_axis or [0])[i]
                if secs_v is None or not dist_m:
                    continue
                pace_min_per_km = (float(secs_v) / dist_m) * 1000 / 60
                act_id = bucket.activity_id[i] if i < len(bucket.activity_id) else None
                act_meta = self.activities.get(act_id or "", {})
                points.append(
                    DataCurvePt(
                        secs=int(secs_v),
                        pace=pace_min_per_km,
                        src_activity_id=act_id,
                        date=act_meta.get("start_date_local"),
                    )
                )
            return points

        # Power / HR curves indexed by secs.
        if metric == "watts" and bucket.watts is not None:
            metric_values = bucket.watts
        else:
            metric_values = bucket.values

        if secs_axis is None:
            return []

        n = min(len(metric_values), len(secs_axis))
        points = []
        for i in range(n):
            v = metric_values[i]
            if v is None:
                continue
            act_id = bucket.activity_id[i] if i < len(bucket.activity_id) else None
            act_meta = self.activities.get(act_id or "", {})
            pt = DataCurvePt(
                secs=secs_axis[i],
                src_activity_id=act_id,
                date=act_meta.get("start_date_local"),
            )
            if metric == "watts":
                pt.watts = v
            elif metric == "bpm":
                pt.bpm = v
            points.append(pt)
        return points


class PowerCurve(_CurveBase):
    """Power curve. ``data`` returns absolute watts points."""

    def _metric_attr(self) -> str:
        return "watts"


class HRCurve(_CurveBase):
    """Heart-rate curve. ``data`` returns bpm points."""

    def _metric_attr(self) -> str:
        return "bpm"


class PaceCurve(_CurveBase):
    """Pace curve. ``data`` returns pace points (in the API's native units)."""

    def _metric_attr(self) -> str:
        return "pace"


# ==================== Training Plan Models ====================


class AthleteTrainingPlan(BaseModel):
    """Athlete's current training plan."""

    athlete_id: str | None = Field(None, alias="athlete_id")
    folder_id: int | None = Field(None, alias="folder_id")
    plan_name: str | None = Field(None, alias="plan_name")
    start_date_local: str | None = Field(None, alias="start_date_local")
    end_date_local: str | None = Field(None, alias="end_date_local")
    weeks_remaining: int | None = Field(None, alias="weeks_remaining")

    model_config = ConfigDict(populate_by_name=True)


# ==================== Generic Response Models ====================


class APIError(BaseModel):
    """Error response from API."""

    message: str
    status_code: int | None = None


# ==================== Supporting Models ====================


class FitnessSummary(BaseModel):
    """Custom model for aggregated fitness metrics."""

    ctl: float | None = None  # Chronic Training Load (Fitness)
    atl: float | None = None  # Acute Training Load (Fatigue)
    tsb: float | None = None  # Training Stress Balance (Form)
    ramp_rate: float | None = None  # Rate of fitness change
    date: str | None = None
    interpretation: dict[str, Any] = Field(default_factory=dict)


# ==================== Activity Interval Models ====================


class Interval(BaseModel):
    """Activity interval data.

    The intervals.icu interval objects use ``start_index`` / ``elapsed_time``
    rather than ``start`` / ``end`` / ``duration``. We accept both shapes via
    aliases / extra=allow.
    """

    id: int | str | None = None
    type: str | None = None  # e.g., "WORK", "REST", "WARM_UP", "COOL_DOWN"
    label: str | None = None
    start: int | None = Field(None, alias="start_index")
    end: int | None = Field(None, alias="end_index")
    duration: int | None = Field(None, alias="elapsed_time")
    moving_time: int | None = None
    distance: float | None = None
    average_watts: float | None = None
    normalized_power: float | None = Field(None, alias="weighted_average_watts")
    average_heartrate: float | None = None
    max_heartrate: float | None = None
    average_cadence: float | None = None
    average_speed: float | None = None
    intensity: float | None = None
    target: str | None = None
    target_min: float | None = None
    target_max: float | None = None

    model_config = ConfigDict(populate_by_name=True, extra="allow")


class IntervalsResponse(BaseModel):
    """Top-level response for ``GET /activity/{id}/intervals``.

    The API returns ``{"icu_intervals": [...], "icu_groups": [...], ...}``;
    callers usually only want the flat list of intervals, exposed via
    ``intervals``.
    """

    id: str | None = None
    analyzed: str | None = None
    icu_intervals: list[Interval] = Field(default_factory=list[Interval])
    icu_groups: list[Interval] = Field(default_factory=list[Interval])

    model_config = ConfigDict(extra="allow")

    @property
    def intervals(self) -> list[Interval]:
        return self.icu_intervals


# ==================== Activity Streams Models ====================


class Stream(BaseModel):
    """Single time-series stream from intervals.icu.

    The API returns each stream as ``{"type": "watts", "data": [...]}``. We
    keep the raw type alongside the data so callers can find it without
    relying on attribute lookups.
    """

    type: str
    name: str | None = None
    data: list[Any] = Field(default_factory=list[Any])


class ActivityStreams(BaseModel):
    """Wrapper around the list of streams returned by intervals.icu.

    The API returns a JSON array of stream objects (not a dict). We hold them
    as a list and provide ``get(name)`` for legacy attribute-style access.
    """

    streams: list[Stream] = Field(default_factory=list[Stream])

    def get(self, type_name: str) -> list[Any] | None:
        """Return the data for a stream type, or None if not present."""
        for s in self.streams:
            if s.type == type_name:
                return s.data
        return None

    def types(self) -> list[str]:
        return [s.type for s in self.streams]

    # Convenience attribute accessors for back-compat with the old dict-shape model.
    def __getattr__(self, item: str) -> Any:  # pragma: no cover - dynamic
        if item == "streams":
            raise AttributeError(item)
        # Only used for legacy stream-name lookups.
        common = {
            "watts",
            "heartrate",
            "cadence",
            "velocity_smooth",
            "altitude",
            "distance",
            "time",
            "latlng",
            "temp",
            "moving",
            "grade_smooth",
        }
        if item in common:
            return self.get(item)
        raise AttributeError(item)


# ==================== Best Efforts Models ====================


class BestEffort(BaseModel):
    """Best effort for a specific duration."""

    name: str | None = None
    elapsed_time: int | None = None  # Duration in seconds
    moving_time: int | None = None
    start_index: int | None = None
    end_index: int | None = None
    distance: float | None = None
    average_watts: int | None = None
    normalized_power: int | None = None
    average_heartrate: int | None = None
    average_cadence: float | None = None
    average_speed: float | None = None


# ==================== Gear Models ====================


class GearReminder(BaseModel):
    """Gear maintenance reminder."""

    id: int
    text: str | None = None
    distance_alert: float | None = Field(None, alias="distance_alert")
    time_alert: int | None = Field(None, alias="time_alert")
    due_distance: float | None = Field(None, alias="due_distance")
    due_time: int | None = Field(None, alias="due_time")
    is_due: bool | None = Field(None, alias="is_due")
    snoozed_until: str | None = Field(None, alias="snoozed_until")

    model_config = ConfigDict(populate_by_name=True)


class Gear(BaseModel):
    """Gear/equipment item.

    Field aliases reflect the actual API shape:
    - ``gear_type`` <- API field ``type``
    - ``active``    <- not retired (API ``retired`` is the inverse)
    - ``moving_time`` <- API ``time`` (seconds)
    - ``activity_count`` <- API ``activities``
    """

    id: str
    athlete_id: str | None = None
    name: str | None = None
    brand: str | None = None
    model: str | None = None
    gear_type: str | None = Field(None, alias="type")
    retired: bool | None = None
    primary: bool | None = None
    distance: float | None = None
    moving_time: int | None = Field(None, alias="time")
    activity_count: int | None = Field(None, alias="activities")
    reminders: list[GearReminder] = Field(default_factory=list[GearReminder])

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    @property
    def active(self) -> bool | None:
        """True if the gear is not retired (None if unknown)."""
        if self.retired is None:
            return None
        return not self.retired


# ==================== Histogram Models ====================


class HistogramBin(BaseModel):
    """Single bin in a histogram.

    intervals.icu returns bins as ``{"min": ..., "max": ..., "secs": ...}``
    where ``secs`` is the time spent in that bin. There is no separate
    ``count`` field returned by the API.
    """

    min: float
    max: float
    secs: int | None = None
    count: int | None = None  # legacy / synthetic compat

    model_config = ConfigDict(extra="allow")


class Histogram(BaseModel):
    """Wrapper around the list of histogram bins.

    The API returns a JSON array. We wrap it so the rest of the code can keep
    using ``histogram.bins``.
    """

    bins: list[HistogramBin] = Field(default_factory=list[HistogramBin])
    total_count: int | None = None
    total_secs: int | None = None
