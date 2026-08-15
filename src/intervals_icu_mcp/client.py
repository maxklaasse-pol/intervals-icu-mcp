"""Async HTTP client for Intervals.icu API."""

from typing import Any, cast

import httpx
from pydantic import TypeAdapter

from .auth import ICUConfig
from .models import (
    Activity,
    ActivitySearchResult,
    ActivityStreams,
    ActivitySummary,
    Athlete,
    BestEffort,
    CurveBucket,
    Event,
    Folder,
    Gear,
    GearReminder,
    Histogram,
    HistogramBin,
    HRCurve,
    IntervalsResponse,
    PaceCurve,
    PowerCurve,
    SportSettings,
    Stream,
    Wellness,
    Workout,
)


class ICUAPIError(Exception):
    """Custom exception for Intervals.icu API errors."""

    def __init__(self, message: str, status_code: int | None = None):
        """Initialize API error.

        Args:
            message: Error message
            status_code: HTTP status code if available
        """
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class ICUClient:
    """Async HTTP client for Intervals.icu API with automatic error handling."""

    BASE_URL = "https://intervals.icu/api/v1"

    def __init__(self, config: ICUConfig):
        """Initialize the Intervals.icu API client.

        Args:
            config: ICUConfig with API credentials
        """
        self.config = config
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "ICUClient":
        """Async context manager entry."""
        # Use Basic Auth with username "API_KEY" and password as the actual API key
        auth = httpx.BasicAuth(username="API_KEY", password=self.config.intervals_icu_api_key)

        self._client = httpx.AsyncClient(
            base_url=self.BASE_URL,
            timeout=30.0,
            auth=auth,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Async context manager exit."""
        if self._client:
            await self._client.aclose()

    async def _request(
        self,
        method: str,
        endpoint: str,
        **kwargs: Any,
    ) -> httpx.Response:
        """Make an authenticated request to the API.

        Args:
            method: HTTP method (GET, POST, PUT, DELETE)
            endpoint: API endpoint path
            **kwargs: Additional arguments for httpx.request

        Returns:
            httpx.Response object

        Raises:
            ICUAPIError: Always includes method, URL, status, and response body
                snippet so callers can debug API mismatches without needing to
                re-run with extra logging.
        """
        if not self._client:
            raise RuntimeError("Client not initialized. Use async context manager.")

        params_repr = kwargs.get("params")
        try:
            response = await self._client.request(method, endpoint, **kwargs)
        except httpx.RequestError as e:
            raise ICUAPIError(
                f"Request failed: {method} {endpoint} params={params_repr}: {e}"
            ) from e

        if response.status_code >= 400:
            body_snippet = response.text[:500] if response.text else ""
            base = f"HTTP {response.status_code} on {method} {endpoint}"
            if params_repr:
                base += f" params={params_repr}"
            if body_snippet:
                base += f" body={body_snippet}"

            if response.status_code == 401:
                raise ICUAPIError(
                    f"Unauthorized. Check your API key and athlete ID. {base}",
                    401,
                )
            if response.status_code == 404:
                raise ICUAPIError(f"Resource not found. {base}", 404)
            if response.status_code == 429:
                raise ICUAPIError(
                    f"Rate limit exceeded. Please try again later. {base}",
                    429,
                )
            raise ICUAPIError(base, response.status_code)

        return response

    # ==================== Athlete Endpoints ====================

    async def get_athlete(self, athlete_id: str | None = None) -> Athlete:
        """Get athlete profile with sport settings and current fitness.

        The intervals.icu /athlete endpoint does NOT return CTL/ATL/TSB; we
        also fetch the most recent wellness record and copy those metrics
        onto the Athlete object so callers see the data they expect.
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/athlete/{athlete_id}")
        athlete = Athlete(**response.json())

        # Pull sport settings from the dedicated endpoint (the /athlete payload
        # doesn't always include them).
        try:
            athlete.sport_settings = await self.get_sport_settings(athlete_id)
        except ICUAPIError:
            pass

        # Enrich with the most recent wellness CTL/ATL/TSB.
        try:
            from datetime import datetime, timedelta

            today = datetime.now().date()
            oldest = (today - timedelta(days=14)).isoformat()
            newest = today.isoformat()
            wellness = await self.get_wellness(athlete_id, oldest=oldest, newest=newest)
            wellness = [w for w in wellness if w.ctl is not None or w.atl is not None]
            if wellness:
                latest = max(wellness, key=lambda w: w.id)
                athlete.ctl = latest.ctl
                athlete.atl = latest.atl
                if latest.ctl is not None and latest.atl is not None:
                    athlete.tsb = round(latest.ctl - latest.atl, 1)
                athlete.ramp_rate = latest.ramp_rate
        except ICUAPIError:
            pass

        return athlete

    # ==================== Activity Endpoints ====================

    async def get_activities(
        self,
        athlete_id: str | None = None,
        oldest: str | None = None,
        newest: str | None = None,
        limit: int = 30,
    ) -> list[ActivitySummary]:
        """List activities for a date range.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)
            oldest: Oldest date to fetch (ISO-8601 format)
            newest: Newest date to fetch (ISO-8601 format)
            limit: Maximum number of activities to return

        Returns:
            List of ActivitySummary objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params = {}

        if oldest:
            params["oldest"] = oldest
        if newest:
            params["newest"] = newest

        response = await self._request("GET", f"/athlete/{athlete_id}/activities", params=params)
        adapter = TypeAdapter(list[ActivitySummary])
        activities = adapter.validate_python(response.json())

        # Limit results
        return activities[:limit]

    async def get_activity(self, athlete_id: str | None = None, activity_id: str = "") -> Activity:
        """Get detailed activity information.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)
            activity_id: Activity ID to fetch

        Returns:
            Activity model with full details
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/activity/{activity_id}")
        return Activity(**response.json())

    async def search_activities(
        self,
        athlete_id: str | None = None,
        query: str = "",
        limit: int = 30,
    ) -> list[ActivitySearchResult]:
        """Search for activities by name or tag.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)
            query: Search query (name or tag)
            limit: Maximum number of results to return

        Returns:
            List of ActivitySearchResult objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params = {"q": query}

        response = await self._request(
            "GET", f"/athlete/{athlete_id}/activities/search", params=params
        )
        adapter = TypeAdapter(list[ActivitySearchResult])
        results = adapter.validate_python(response.json())

        return results[:limit]

    async def search_activities_full(
        self,
        athlete_id: str | None = None,
        query: str = "",
        limit: int = 30,
    ) -> list[Activity]:
        """Search for activities by name or tag, returning full Activity objects.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)
            query: Search query (name or tag)
            limit: Maximum number of results to return

        Returns:
            List of full Activity objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params = {"q": query}

        response = await self._request(
            "GET", f"/athlete/{athlete_id}/activities/search-full", params=params
        )
        adapter = TypeAdapter(list[Activity])
        results = adapter.validate_python(response.json())

        return results[:limit]

    async def get_activities_around(
        self,
        activity_id: str,
        athlete_id: str | None = None,
        count: int = 5,
    ) -> list[Activity]:
        """Get activities before and after a specific activity.

        The intervals.icu endpoint requires the parameter ``activity_id``
        (not ``id``) and uses ``before`` / ``after`` rather than a single
        ``count`` value; we split ``count`` evenly across the two sides.
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params: dict[str, Any] = {
            "activity_id": activity_id,
            "before": count,
            "after": count,
        }

        response = await self._request(
            "GET", f"/athlete/{athlete_id}/activities-around", params=params
        )
        adapter = TypeAdapter(list[Activity])
        return adapter.validate_python(response.json())

    async def update_activity(
        self,
        activity_id: str,
        activity_data: dict[str, Any],
    ) -> Activity:
        """Update an existing activity.

        Args:
            activity_id: Activity ID
            activity_data: Activity data dictionary with fields to update

        Returns:
            Updated Activity object
        """
        response = await self._request("PUT", f"/activity/{activity_id}", json=activity_data)
        return Activity(**response.json())

    async def delete_activity(
        self,
        activity_id: str,
    ) -> bool:
        """Delete an activity.

        Args:
            activity_id: Activity ID

        Returns:
            True if deletion was successful
        """
        await self._request("DELETE", f"/activity/{activity_id}")
        return True

    async def download_activity_file(
        self,
        activity_id: str,
    ) -> bytes:
        """Download the original activity file.

        Args:
            activity_id: Activity ID

        Returns:
            File content as bytes
        """
        response = await self._request("GET", f"/activity/{activity_id}/file")
        return response.content

    async def download_fit_file(
        self,
        activity_id: str,
    ) -> bytes:
        """Download activity as FIT file.

        Args:
            activity_id: Activity ID

        Returns:
            FIT file content as bytes
        """
        response = await self._request("GET", f"/activity/{activity_id}/fit-file")
        return response.content

    async def download_gpx_file(
        self,
        activity_id: str,
    ) -> bytes:
        """Download activity as GPX file.

        Args:
            activity_id: Activity ID

        Returns:
            GPX file content as bytes
        """
        response = await self._request("GET", f"/activity/{activity_id}/gpx-file")
        return response.content

    @staticmethod
    def _parse_histogram(payload: Any) -> Histogram:
        """Wrap a histogram-list payload as a Histogram model.

        intervals.icu returns histograms as a JSON array of bin objects
        ``[{"min": ..., "max": ..., "secs": ...}, ...]``. The old code parsed
        this as ``Histogram(**payload)`` which crashed on a list. We accept
        both shapes here so the wrapper is robust to a future API change.
        """
        if isinstance(payload, list):
            bins = [HistogramBin.model_validate(b) for b in cast("list[Any]", payload)]
            total_secs = sum(b.secs or 0 for b in bins) or None
            return Histogram(bins=bins, total_secs=total_secs)
        if isinstance(payload, dict):
            return Histogram(**cast("dict[str, Any]", payload))
        return Histogram()

    async def get_power_histogram(self, activity_id: str) -> Histogram:
        """Get power distribution histogram for an activity."""
        response = await self._request("GET", f"/activity/{activity_id}/power-histogram")
        return self._parse_histogram(response.json())

    async def get_hr_histogram(self, activity_id: str) -> Histogram:
        """Get heart rate distribution histogram for an activity."""
        response = await self._request("GET", f"/activity/{activity_id}/hr-histogram")
        return self._parse_histogram(response.json())

    async def get_pace_histogram(self, activity_id: str) -> Histogram:
        """Get pace distribution histogram for an activity."""
        response = await self._request("GET", f"/activity/{activity_id}/pace-histogram")
        return self._parse_histogram(response.json())

    async def get_gap_histogram(self, activity_id: str) -> Histogram:
        """Get grade-adjusted pace histogram for an activity."""
        response = await self._request("GET", f"/activity/{activity_id}/gap-histogram")
        return self._parse_histogram(response.json())

    # ==================== Wellness Endpoints ====================

    async def get_wellness(
        self,
        athlete_id: str | None = None,
        oldest: str | None = None,
        newest: str | None = None,
    ) -> list[Wellness]:
        """Get wellness records for a date range.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)
            oldest: Oldest date to fetch (ISO-8601 format)
            newest: Newest date to fetch (ISO-8601 format)

        Returns:
            List of Wellness records
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params = {}

        if oldest:
            params["oldest"] = oldest
        if newest:
            params["newest"] = newest

        response = await self._request("GET", f"/athlete/{athlete_id}/wellness", params=params)
        adapter = TypeAdapter(list[Wellness])
        return adapter.validate_python(response.json())

    async def get_wellness_for_date(
        self,
        date: str,
        athlete_id: str | None = None,
    ) -> Wellness:
        """Get wellness record for a specific date.

        Args:
            date: Date in ISO-8601 format (YYYY-MM-DD)
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Wellness record for the specified date
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/athlete/{athlete_id}/wellness/{date}")
        return Wellness(**response.json())

    async def update_wellness(
        self,
        wellness_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> Wellness:
        """Update wellness record (creates if doesn't exist).

        Args:
            wellness_data: Wellness data dictionary (must include 'id' as date)
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Updated Wellness record
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("PUT", f"/athlete/{athlete_id}/wellness", json=wellness_data)
        return Wellness(**response.json())

    async def update_wellness_by_date(
        self,
        date: str,
        wellness_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> Wellness:
        """Update wellness record for a specific date.

        Args:
            date: Date in ISO-8601 format (YYYY-MM-DD)
            wellness_data: Wellness data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Updated Wellness record
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "PUT", f"/athlete/{athlete_id}/wellness/{date}", json=wellness_data
        )
        return Wellness(**response.json())

    async def update_wellness_bulk(
        self,
        wellness_records: list[dict[str, Any]],
        athlete_id: str | None = None,
    ) -> list[Wellness]:
        """Bulk update wellness records.

        Args:
            wellness_records: List of wellness data dictionaries (each must include 'id' as date)
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            List of updated Wellness records
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "PUT", f"/athlete/{athlete_id}/wellness-bulk", json=wellness_records
        )
        adapter = TypeAdapter(list[Wellness])
        return adapter.validate_python(response.json())

    # ==================== Event/Calendar Endpoints ====================

    async def get_events(
        self,
        athlete_id: str | None = None,
        oldest: str | None = None,
        newest: str | None = None,
    ) -> list[Event]:
        """Get calendar events (planned workouts, notes, races).

        Args:
            athlete_id: Athlete ID (uses config default if not provided)
            oldest: Oldest date to fetch (ISO-8601 format)
            newest: Newest date to fetch (ISO-8601 format)

        Returns:
            List of Event objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params = {}

        if oldest:
            params["oldest"] = oldest
        if newest:
            params["newest"] = newest

        response = await self._request("GET", f"/athlete/{athlete_id}/events", params=params)
        adapter = TypeAdapter(list[Event])
        return adapter.validate_python(response.json())

    async def get_event(
        self,
        event_id: int,
        athlete_id: str | None = None,
    ) -> Event:
        """Get a specific event.

        Args:
            event_id: Event ID
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Event object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/athlete/{athlete_id}/events/{event_id}")
        return Event(**response.json())

    async def get_fitness_model_events(
        self,
        athlete_id: str | None = None,
    ) -> list[Event]:
        """List events that influence the athlete's fitness calculation.

        ``GET /athlete/{id}/fitness-model-events`` returns Event objects with
        category FITNESS_DAYS, SET_FITNESS or SET_EFTP (per openapi-spec.json)
        in ascending date order. It does NOT return a CTL/ATL projection —
        callers that need one must compute it themselves (see
        ``tools/planning_analysis.py``).

        Args:
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            List of fitness-model override Event objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/athlete/{athlete_id}/fitness-model-events")
        adapter = TypeAdapter(list[Event])
        return adapter.validate_python(response.json())

    # ==================== Performance Curve Endpoints ====================

    async def get_power_curves(
        self,
        athlete_id: str | None = None,
        oldest: str | None = None,
        newest: str | None = None,
        type: str = "Ride",
    ) -> PowerCurve:
        """Get power curve data (best efforts for various durations).

        intervals.icu requires the ``type`` query parameter (an ActivityType
        such as ``Ride`` or ``Run``); the old version omitted it and got a
        422 from the server. Defaults to ``Ride`` since power data is
        primarily a cycling metric.
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params: dict[str, Any] = {"type": type}
        if oldest:
            params["oldest"] = oldest
        if newest:
            params["newest"] = newest

        response = await self._request("GET", f"/athlete/{athlete_id}/power-curves", params=params)
        return PowerCurve.model_validate(response.json())

    async def get_hr_curves(
        self,
        athlete_id: str | None = None,
        oldest: str | None = None,
        newest: str | None = None,
        type: str = "Run",
    ) -> HRCurve:
        """Get heart rate curve data.

        Requires ``type``; defaults to ``Run`` because that's where most
        athletes have HR coverage. Pass ``type='Ride'`` for cycling HR.
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params: dict[str, Any] = {"type": type}
        if oldest:
            params["oldest"] = oldest
        if newest:
            params["newest"] = newest

        response = await self._request("GET", f"/athlete/{athlete_id}/hr-curves", params=params)
        return HRCurve.model_validate(response.json())

    async def get_pace_curves(
        self,
        athlete_id: str | None = None,
        oldest: str | None = None,
        newest: str | None = None,
        use_gap: bool = False,
        type: str = "Run",
    ) -> PaceCurve:
        """Get pace curve data. Requires ``type`` (defaults to ``Run``)."""
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params: dict[str, Any] = {"type": type}
        if oldest:
            params["oldest"] = oldest
        if newest:
            params["newest"] = newest
        if use_gap:
            params["gap"] = "true"

        response = await self._request("GET", f"/athlete/{athlete_id}/pace-curves", params=params)
        return PaceCurve.model_validate(response.json())

    # ==================== Workout Library Endpoints ====================

    async def get_workout_folders(
        self,
        athlete_id: str | None = None,
    ) -> list[Folder]:
        """Get workout folders and training plans.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            List of folders/plans with workouts
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/athlete/{athlete_id}/folders")
        adapter = TypeAdapter(list[Folder])
        return adapter.validate_python(response.json())

    # ==================== Activity Analysis Endpoints ====================

    async def get_activity_intervals(self, activity_id: str) -> IntervalsResponse:
        """Get intervals for a specific activity.

        intervals.icu returns ``{"icu_intervals": [...], "icu_groups": [...]}``;
        the previous code tried to parse the wrapper as a list which crashed
        Pydantic. We now return the wrapper object so callers can access both
        intervals and groups.
        """
        response = await self._request("GET", f"/activity/{activity_id}/intervals")
        return IntervalsResponse.model_validate(response.json())

    async def get_activity_streams(
        self,
        activity_id: str,
        streams: list[str] | None = None,
    ) -> ActivityStreams:
        """Get time-series data streams for an activity.

        intervals.icu returns a JSON array of stream objects. We wrap them
        into ``ActivityStreams.streams``; legacy callers can still use
        ``streams_obj.watts`` etc., which delegate to ``streams_obj.get()``.
        """
        params: dict[str, Any] = {}
        if streams:
            params["types"] = ",".join(streams)

        response = await self._request("GET", f"/activity/{activity_id}/streams", params=params)
        payload = response.json()
        if isinstance(payload, list):
            stream_objs = [Stream.model_validate(s) for s in cast("list[Any]", payload)]
            return ActivityStreams(streams=stream_objs)
        # Defensive fallback for legacy/dict shape.
        return ActivityStreams.model_validate(payload)

    async def get_best_efforts(
        self,
        activity_id: str,
        stream: str = "watts",
        durations: list[int] | None = None,
        distances: list[int] | None = None,
    ) -> list[BestEffort]:
        """Get best efforts for an activity.

        intervals.icu requires a ``stream`` parameter (``watts``, ``heartrate``,
        or ``pace``) AND either a single ``duration`` or ``distance`` integer
        per call. We loop over the requested durations/distances and merge
        the results into one list.

        Defaults: ``stream='watts'`` with the standard cycling power-curve
        durations [5, 15, 60, 300, 1200, 3600] seconds.
        """
        if not durations and not distances:
            durations = [5, 15, 30, 60, 300, 1200, 3600]

        results: list[BestEffort] = []
        for d in durations or []:
            params = {"stream": stream, "duration": d}
            try:
                resp = await self._request(
                    "GET", f"/activity/{activity_id}/best-efforts", params=params
                )
                data = resp.json()
                if isinstance(data, list):
                    results.extend(BestEffort.model_validate(x) for x in cast("list[Any]", data))
                elif isinstance(data, dict):
                    results.append(BestEffort.model_validate(data))
            except ICUAPIError as e:
                # Some streams (e.g. watts on a Run) won't exist; skip silently
                # so the caller still gets results for other durations.
                if e.status_code == 422:
                    continue
                raise
        for d in distances or []:
            params = {"stream": stream, "distance": d}
            try:
                resp = await self._request(
                    "GET", f"/activity/{activity_id}/best-efforts", params=params
                )
                data = resp.json()
                if isinstance(data, list):
                    results.extend(BestEffort.model_validate(x) for x in cast("list[Any]", data))
                elif isinstance(data, dict):
                    results.append(BestEffort.model_validate(data))
            except ICUAPIError as e:
                if e.status_code == 422:
                    continue
                raise
        return results

    async def get_activity_power_curve(self, activity_id: str) -> CurveBucket:
        """Get the power curve of a single activity.

        ``GET /activity/{id}/power-curve`` (openapi-spec.json) returns ONE
        PowerCurve object with parallel ``secs``/``watts``/``values`` arrays —
        NOT the athlete-level ``{"list": [...]}`` wrapper that
        ``get_power_curves`` parses — so it is modelled as a single
        ``CurveBucket``.

        Args:
            activity_id: Activity ID

        Returns:
            CurveBucket with the activity's mean-max power data
        """
        response = await self._request("GET", f"/activity/{activity_id}/power-curve")
        return CurveBucket.model_validate(response.json())

    async def search_intervals(
        self,
        athlete_id: str | None = None,
        interval_type: str | None = None,
        min_duration: int | None = None,
        max_duration: int | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Search for intervals across activities.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)
            interval_type: Type of interval to search for
            min_duration: Minimum duration in seconds
            max_duration: Maximum duration in seconds
            limit: Maximum number of results to return

        Returns:
            List of matching intervals with activity context
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params = {}

        if interval_type:
            params["type"] = interval_type
        if min_duration:
            params["minDuration"] = min_duration
        if max_duration:
            params["maxDuration"] = max_duration

        response = await self._request(
            "GET", f"/athlete/{athlete_id}/activities/interval-search", params=params
        )
        results = response.json()
        return results[:limit]

    # ==================== Workout Library Endpoints ====================

    async def get_workouts_in_folder(
        self,
        folder_id: int,
        athlete_id: str | None = None,
    ) -> list[Workout]:
        """Get workouts in a specific folder.

        intervals.icu rejects ``GET /folders/{id}/workouts`` with 405; the
        correct endpoint is ``GET /workouts?folder={id}``.
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "GET", f"/athlete/{athlete_id}/workouts", params={"folder": folder_id}
        )
        adapter = TypeAdapter(list[Workout])
        return adapter.validate_python(response.json())

    async def list_workouts(
        self,
        athlete_id: str | None = None,
        folder_id: int | None = None,
        query: str | None = None,
    ) -> list[Workout]:
        """List workouts in the athlete library, optionally filtered.

        Used by the new ``search_workouts_by_type`` coaching tool to
        substring-match against workout names/descriptions.
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params: dict[str, Any] = {}
        if folder_id is not None:
            params["folder"] = folder_id
        response = await self._request(
            "GET", f"/athlete/{athlete_id}/workouts", params=params or None
        )
        adapter = TypeAdapter(list[Workout])
        workouts = adapter.validate_python(response.json())
        if query:
            q = query.lower()
            workouts = [
                w
                for w in workouts
                if (w.name or "").lower().find(q) >= 0 or (w.description or "").lower().find(q) >= 0
            ]
        return workouts

    # ==================== Event Write Operations ====================

    async def create_event(
        self,
        event_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> Event:
        """Create a new calendar event.

        Args:
            event_data: Event data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Created Event object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("POST", f"/athlete/{athlete_id}/events", json=event_data)
        return Event(**response.json())

    async def update_event(
        self,
        event_id: int,
        event_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> Event:
        """Update an existing calendar event.

        Args:
            event_id: Event ID
            event_data: Updated event data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Updated Event object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "PUT", f"/athlete/{athlete_id}/events/{event_id}", json=event_data
        )
        return Event(**response.json())

    async def delete_event(
        self,
        event_id: int,
        athlete_id: str | None = None,
    ) -> bool:
        """Delete a calendar event.

        Args:
            event_id: Event ID
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            True if deletion was successful
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        await self._request("DELETE", f"/athlete/{athlete_id}/events/{event_id}")
        return True

    # ==================== Gear Endpoints ====================

    async def get_gear(
        self,
        athlete_id: str | None = None,
    ) -> list[Gear]:
        """Get all gear items for an athlete.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            List of Gear objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/athlete/{athlete_id}/gear")
        adapter = TypeAdapter(list[Gear])
        return adapter.validate_python(response.json())

    async def create_gear(
        self,
        gear_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> Gear:
        """Create a new gear item.

        Args:
            gear_data: Gear data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Created Gear object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("POST", f"/athlete/{athlete_id}/gear", json=gear_data)
        return Gear(**response.json())

    async def update_gear(
        self,
        gear_id: str,
        gear_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> Gear:
        """Update an existing gear item.

        Args:
            gear_id: Gear ID
            gear_data: Updated gear data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Updated Gear object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "PUT", f"/athlete/{athlete_id}/gear/{gear_id}", json=gear_data
        )
        return Gear(**response.json())

    async def delete_gear(
        self,
        gear_id: str,
        athlete_id: str | None = None,
    ) -> bool:
        """Delete a gear item.

        Args:
            gear_id: Gear ID
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            True if deletion was successful
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        await self._request("DELETE", f"/athlete/{athlete_id}/gear/{gear_id}")
        return True

    async def create_gear_reminder(
        self,
        gear_id: str,
        reminder_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> GearReminder:
        """Create a new reminder for a gear item.

        Args:
            gear_id: Gear ID
            reminder_data: Reminder data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Created GearReminder object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "POST", f"/athlete/{athlete_id}/gear/{gear_id}/reminders", json=reminder_data
        )
        return GearReminder(**response.json())

    async def update_gear_reminder(
        self,
        gear_id: str,
        reminder_id: int,
        reminder_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> GearReminder:
        """Update an existing gear reminder.

        Args:
            gear_id: Gear ID
            reminder_id: Reminder ID
            reminder_data: Updated reminder data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Updated GearReminder object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "PUT",
            f"/athlete/{athlete_id}/gear/{gear_id}/reminders/{reminder_id}",
            json=reminder_data,
        )
        return GearReminder(**response.json())

    # ==================== Sport Settings Endpoints ====================

    async def get_sport_settings(
        self,
        athlete_id: str | None = None,
    ) -> list[SportSettings]:
        """Get sport settings for an athlete.

        Args:
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            List of SportSettings objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("GET", f"/athlete/{athlete_id}/sport-settings")
        adapter = TypeAdapter(list[SportSettings])
        return adapter.validate_python(response.json())

    async def update_sport_settings(
        self,
        sport_id: int,
        settings_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> SportSettings:
        """Update sport-specific settings (FTP, FTHR, pace threshold, etc.).

        Args:
            sport_id: Sport settings ID
            settings_data: Updated settings data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Updated SportSettings object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "PUT", f"/athlete/{athlete_id}/sport-settings/{sport_id}", json=settings_data
        )
        return SportSettings(**response.json())

    async def apply_sport_settings(
        self,
        sport_id: int,
        oldest: str | None = None,
        athlete_id: str | None = None,
    ) -> dict[str, Any]:
        """Apply sport settings (zones, thresholds) to historical activities.

        Args:
            sport_id: Sport settings ID
            oldest: Oldest date to apply settings to (ISO-8601 format)
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Result of applying settings
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params = {}
        if oldest:
            params["oldest"] = oldest

        response = await self._request(
            "POST", f"/athlete/{athlete_id}/sport-settings/{sport_id}/apply", params=params
        )
        return response.json()

    async def create_sport_settings(
        self,
        settings_data: dict[str, Any],
        athlete_id: str | None = None,
    ) -> SportSettings:
        """Create new sport settings.

        Args:
            settings_data: Sport settings data dictionary
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Created SportSettings object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "POST", f"/athlete/{athlete_id}/sport-settings", json=settings_data
        )
        return SportSettings(**response.json())

    async def delete_sport_settings(
        self,
        sport_id: int,
        athlete_id: str | None = None,
    ) -> bool:
        """Delete sport settings.

        Args:
            sport_id: Sport settings ID
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            True if deletion was successful
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        await self._request("DELETE", f"/athlete/{athlete_id}/sport-settings/{sport_id}")
        return True

    # ==================== Bulk Event Operations ====================

    async def bulk_create_events(
        self,
        events_data: list[dict[str, Any]],
        athlete_id: str | None = None,
    ) -> list[Event]:
        """Create multiple calendar events in a single request.

        Args:
            events_data: List of event data dictionaries
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            List of created Event objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "POST", f"/athlete/{athlete_id}/events/bulk", json=events_data
        )
        adapter = TypeAdapter(list[Event])
        return adapter.validate_python(response.json())

    async def bulk_delete_events(
        self,
        event_ids: list[int],
        athlete_id: str | None = None,
    ) -> dict[str, Any]:
        """Delete multiple calendar events in a single request.

        Uses ``PUT /athlete/{id}/events/bulk-delete`` with a list of
        DoomedEvent objects (``[{"id": 123}, ...]``). There is no
        ``DELETE /events/bulk`` route — the API parses ``bulk`` as an event id
        and returns HTTP 422. Events that do not exist are silently ignored.

        Args:
            event_ids: List of event IDs to delete
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Result of bulk deletion, e.g. ``{"eventsDeleted": 5}``
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "PUT",
            f"/athlete/{athlete_id}/events/bulk-delete",
            json=[{"id": event_id} for event_id in event_ids],
        )
        return response.json()

    async def delete_events_range(
        self,
        oldest: str,
        newest: str,
        categories: list[str],
        athlete_id: str | None = None,
    ) -> dict[str, Any]:
        """Delete all events of the given categories in a local-date range.

        Uses ``DELETE /athlete/{id}/events`` with ``oldest``/``newest`` query
        params (both inclusive) and a comma-separated ``category`` list, which
        the API requires.

        Args:
            oldest: Local date (YYYY-MM-DD) of the oldest event to delete
            newest: Local date (YYYY-MM-DD) of the newest event to delete
            categories: Event categories to delete (e.g. ["WORKOUT"])
            athlete_id: Athlete ID (defaults to configured athlete)

        Returns:
            API response body if any, else ``{"status": "ok"}``
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        params: dict[str, Any] = {
            "oldest": oldest,
            "newest": newest,
            "category": ",".join(categories),
        }
        response = await self._request("DELETE", f"/athlete/{athlete_id}/events", params=params)
        if response.content:
            try:
                return response.json()
            except ValueError:
                pass
        return {"status": "ok"}

    async def duplicate_events(
        self,
        event_ids: list[int],
        num_copies: int = 1,
        weeks_between: int = 1,
        athlete_id: str | None = None,
    ) -> list[Event]:
        """Duplicate one or more events N weeks apart in a single request.

        Uses ``POST /athlete/{id}/duplicate-events`` with a DuplicateEventsDTO
        body (``{"eventIds": [...], "numCopies": n, "weeksBetween": w}``, per
        openapi-spec.json). Each copy of an event lands ``weeksBetween`` weeks
        after the previous one, which makes this the native way to repeat a
        whole training week as a template.

        Args:
            event_ids: IDs of the events to duplicate
            num_copies: How many copies to create of each event
            weeks_between: Weeks between successive copies
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            List of newly created Event objects
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "POST",
            f"/athlete/{athlete_id}/duplicate-events",
            json={
                "eventIds": event_ids,
                "numCopies": num_copies,
                "weeksBetween": weeks_between,
            },
        )
        adapter = TypeAdapter(list[Event])
        return adapter.validate_python(response.json())

    async def mark_event_done(
        self,
        event_id: int,
        athlete_id: str | None = None,
    ) -> Activity:
        """Mark a planned workout as done by creating a matching manual activity.

        Uses ``POST /athlete/{id}/events/{eventId}/mark-done`` (no request
        body, per openapi-spec.json), which creates a manual activity matching
        the planned workout and returns it.

        Args:
            event_id: ID of the planned event to mark as done
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            The created manual Activity object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request("POST", f"/athlete/{athlete_id}/events/{event_id}/mark-done")
        return Activity(**response.json())

    async def duplicate_event(
        self,
        event_id: int,
        new_date: str,
        athlete_id: str | None = None,
    ) -> Event:
        """Duplicate an existing event to a new date.

        Args:
            event_id: Event ID to duplicate
            new_date: New date for the duplicated event (ISO-8601 format)
            athlete_id: Athlete ID (uses config default if not provided)

        Returns:
            Created Event object
        """
        athlete_id = athlete_id or self.config.intervals_icu_athlete_id
        response = await self._request(
            "POST",
            f"/athlete/{athlete_id}/events/{event_id}/duplicate",
            json={"start_date_local": new_date},
        )
        return Event(**response.json())
