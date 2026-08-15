"""Tests for planning analysis tools (planned load projection, week compliance)."""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

from httpx import Response

from intervals_icu_mcp.tools.planning_analysis import (
    _tsb_zone,
    get_planned_load_summary,
    get_week_compliance,
)


def _ctx(mock_config):
    """Create a mock context carrying the test config."""
    mock_ctx = MagicMock()
    mock_ctx.get_state.return_value = mock_config
    return mock_ctx


def _event(event_id, start, category="WORKOUT", type=None, moving_time=None, load=None, name="W"):
    """Minimal Event API response body."""
    body = {"id": event_id, "start_date_local": start, "category": category, "name": name}
    if type is not None:
        body["type"] = type
    if moving_time is not None:
        body["moving_time"] = moving_time
    if load is not None:
        body["icu_training_load"] = load
    return body


def _activity(activity_id, start, type=None, moving_time=None, load=None, name="A"):
    """Minimal ActivitySummary API response body."""
    body = {"id": activity_id, "start_date_local": start, "name": name}
    if type is not None:
        body["type"] = type
    if moving_time is not None:
        body["moving_time"] = moving_time
    if load is not None:
        body["icu_training_load"] = load
    return body


def _project(ctl, atl, loads):
    """Reference impulse-response recurrence (mirrors the model under test)."""
    for load in loads:
        ctl += (load - ctl) / 42.0
        atl += (load - atl) / 7.0
    return ctl, atl


def _week_anchors(offset=0):
    """Monday/Sunday of the week `offset` weeks from the current one."""
    today = datetime.now().date()
    monday = today - timedelta(days=today.weekday()) + timedelta(days=7 * offset)
    return today, monday, monday + timedelta(days=6)


class TestTsbZones:
    """Zone boundaries: fresh > +5, grey +5..-10, optimal -10..-30, overload < -30."""

    def test_zone_boundaries(self):
        assert _tsb_zone(10.0) == "fresh"
        assert _tsb_zone(5.1) == "fresh"
        assert _tsb_zone(5.0) == "grey"
        assert _tsb_zone(0.0) == "grey"
        assert _tsb_zone(-10.0) == "grey"
        assert _tsb_zone(-10.1) == "optimal"
        assert _tsb_zone(-30.0) == "optimal"
        assert _tsb_zone(-30.1) == "overload"


class TestGetPlannedLoadSummary:
    """The fitness-model-events endpoint only lists override events (no
    projection per openapi-spec), so CTL/ATL must be computed locally."""

    async def test_happy_path_groups_weeks_and_projects(self, mock_config, respx_mock):
        today, monday1, sunday1 = _week_anchors()
        monday2 = monday1 + timedelta(days=7)
        sunday2 = monday1 + timedelta(days=13)

        events_route = respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(
                200,
                json=[
                    _event(1, f"{today}T10:00:00", type="Ride", moving_time=3600, load=80),
                    _event(2, f"{sunday1}T10:00:00", type="TrailRun", moving_time=3000, load=60),
                    _event(
                        3, f"{monday2}T10:00:00", type="OpenWaterSwim", moving_time=1800, load=40
                    ),
                    _event(4, f"{today}T10:00:00", category="NOTE", name="Trip note"),
                    _event(5, f"{today}T18:00:00", moving_time=600, load=10),  # no type -> Other
                ],
            )
        )
        wellness_route = respx_mock.get("/athlete/i123456/wellness").mock(
            return_value=Response(200, json=[{"id": today.isoformat(), "ctl": 50.0, "atl": 35.0}])
        )
        fm_route = respx_mock.get("/athlete/i123456/fitness-model-events").mock(
            return_value=Response(200, json=[])
        )

        result = await get_planned_load_summary(weeks=2, ctx=_ctx(mock_config))

        # Request shapes: events cover today..end of week 2, wellness the last 14 days.
        params = events_route.calls.last.request.url.params
        assert params["oldest"] == today.isoformat()
        assert params["newest"] == sunday2.isoformat()
        w_params = wellness_route.calls.last.request.url.params
        assert w_params["oldest"] == (today - timedelta(days=14)).isoformat()
        assert w_params["newest"] == today.isoformat()
        assert fm_route.called

        response = json.loads(result)
        weeks = response["data"]["weeks"]
        assert len(weeks) == 2

        # Week 1: NOTE excluded, TrailRun bucketed as Run, typeless event as Other.
        assert weeks[0]["week_start"] == monday1.isoformat()
        assert weeks[0]["total_load"] == 150
        assert weeks[0]["by_sport"] == {"Ride": 80, "Run": 60, "Other": 10}
        assert weeks[0]["sessions"] == 3
        assert weeks[0]["hours"] == 2.0

        # Week 2: OpenWaterSwim bucketed as Swim.
        assert weeks[1]["week_start"] == monday2.isoformat()
        assert weeks[1]["total_load"] == 40
        assert weeks[1]["by_sport"] == {"Swim": 40}
        assert weeks[1]["sessions"] == 1
        assert weeks[1]["hours"] == 0.5

        # Projection: seed is today's wellness; loads apply from tomorrow on.
        daily = {}
        for d, load in [(today, 80), (sunday1, 60), (monday2, 40), (today, 10)]:
            daily[d] = daily.get(d, 0) + load
        loads1 = [
            daily.get(today + timedelta(days=n), 0) for n in range(1, (sunday1 - today).days + 1)
        ]
        ctl1, atl1 = _project(50.0, 35.0, loads1)
        loads2 = [
            daily.get(sunday1 + timedelta(days=n), 0)
            for n in range(1, (sunday2 - sunday1).days + 1)
        ]
        ctl2, atl2 = _project(ctl1, atl1, loads2)

        proj1 = weeks[0]["projected_end_of_week"]
        assert proj1["ctl"] == round(ctl1, 1)
        assert proj1["atl"] == round(atl1, 1)
        assert proj1["tsb"] == round(ctl1 - atl1, 1)
        assert proj1["zone"] == _tsb_zone(ctl1 - atl1)
        proj2 = weeks[1]["projected_end_of_week"]
        assert proj2["ctl"] == round(ctl2, 1)
        assert proj2["atl"] == round(atl2, 1)
        assert proj2["zone"] == _tsb_zone(ctl2 - atl2)

        assert response["data"]["projection_start"] == {
            "date": today.isoformat(),
            "ctl": 50.0,
            "atl": 35.0,
            "tsb": 15.0,
        }
        assert response["analysis"]["total_planned_load"] == 190
        assert response["analysis"]["average_weekly_load"] == 95.0
        assert response["analysis"]["peak_week"] == {
            "week_start": monday1.isoformat(),
            "total_load": 150,
        }
        assert response["metadata"]["projection_source"] == "computed_impulse_response"
        assert "projection_caveat" not in response["metadata"]

    async def test_seed_older_than_today_decays_with_zero_load(self, mock_config, respx_mock):
        today, _monday1, sunday1 = _week_anchors()
        seed_date = today - timedelta(days=2)

        respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))
        respx_mock.get("/athlete/i123456/wellness").mock(
            return_value=Response(
                200, json=[{"id": seed_date.isoformat(), "ctl": 42.0, "atl": 42.0}]
            )
        )
        respx_mock.get("/athlete/i123456/fitness-model-events").mock(
            return_value=Response(200, json=[])
        )

        result = await get_planned_load_summary(weeks=1, ctx=_ctx(mock_config))

        response = json.loads(result)
        days = (sunday1 - seed_date).days
        ctl, atl = _project(42.0, 42.0, [0] * days)
        proj = response["data"]["weeks"][0]["projected_end_of_week"]
        assert proj["ctl"] == round(ctl, 1)
        assert proj["atl"] == round(atl, 1)
        assert response["data"]["projection_start"]["date"] == seed_date.isoformat()

    async def test_weeks_out_of_range_rejected_before_api_call(self, mock_config, respx_mock):
        route = respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))

        for bad_weeks in (0, 53):
            result = await get_planned_load_summary(weeks=bad_weeks, ctx=_ctx(mock_config))
            response = json.loads(result)
            assert response["error"]["type"] == "validation_error"
        assert not route.called

    async def test_no_wellness_seeds_zero_with_warning(self, mock_config, respx_mock):
        respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))
        respx_mock.get("/athlete/i123456/wellness").mock(return_value=Response(200, json=[]))
        respx_mock.get("/athlete/i123456/fitness-model-events").mock(
            return_value=Response(200, json=[])
        )

        result = await get_planned_load_summary(weeks=1, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["data"]["projection_start"]["ctl"] == 0.0
        assert response["data"]["projection_start"]["atl"] == 0.0
        assert "seed_warning" in response["metadata"]

    async def test_fitness_override_event_in_horizon_adds_caveat(self, mock_config, respx_mock):
        today, _monday1, _sunday1 = _week_anchors()
        respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))
        respx_mock.get("/athlete/i123456/wellness").mock(
            return_value=Response(200, json=[{"id": today.isoformat(), "ctl": 40.0, "atl": 40.0}])
        )
        respx_mock.get("/athlete/i123456/fitness-model-events").mock(
            return_value=Response(
                200,
                json=[_event(9, f"{today}T00:00:00", category="SET_FITNESS", name="Reset")],
            )
        )

        result = await get_planned_load_summary(weeks=1, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert "1 fitness override event" in response["metadata"]["projection_caveat"]

    async def test_fitness_model_endpoint_unavailable_is_tolerated(self, mock_config, respx_mock):
        today, _monday1, _sunday1 = _week_anchors()
        respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))
        respx_mock.get("/athlete/i123456/wellness").mock(
            return_value=Response(200, json=[{"id": today.isoformat(), "ctl": 40.0, "atl": 40.0}])
        )
        respx_mock.get("/athlete/i123456/fitness-model-events").mock(
            return_value=Response(404, json={"error": "not found"})
        )

        result = await get_planned_load_summary(weeks=1, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert "error" not in response
        assert "unavailable" in response["metadata"]["fitness_model_events"]

    async def test_api_error_surfaces_as_api_error(self, mock_config, respx_mock):
        respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(500, json={"error": "boom"})
        )

        result = await get_planned_load_summary(weeks=4, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "api_error"


class TestGetWeekCompliance:
    """Planned vs actual pairing by (date, sport family) with capped adherence."""

    async def test_happy_path_pairs_and_scores(self, mock_config, respx_mock):
        _today, monday, sunday = _week_anchors()
        wednesday = monday + timedelta(days=2)
        thursday = monday + timedelta(days=3)
        friday = monday + timedelta(days=4)

        events_route = respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(
                200,
                json=[
                    _event(11, f"{monday}T09:00:00", type="Ride", moving_time=3600, load=100),
                    _event(12, f"{wednesday}T18:00:00", type="Run", moving_time=1800, load=50),
                    _event(13, f"{friday}T07:00:00", type="Swim", moving_time=2400, load=40),
                ],
            )
        )
        activities_route = respx_mock.get("/athlete/i123456/activities").mock(
            return_value=Response(
                200,
                json=[
                    # Pairs with event 11 across the Ride family.
                    _activity(
                        "a1", f"{monday}T09:05:00", type="VirtualRide", moving_time=3500, load=95
                    ),
                    # Pairs with event 12 across the Run family.
                    _activity(
                        "a2", f"{wednesday}T18:10:00", type="TrailRun", moving_time=2000, load=60
                    ),
                    # Unplanned extra session.
                    _activity("a3", f"{thursday}T12:00:00", type="Yoga", moving_time=3600, load=30),
                    # Outside the week: must be ignored entirely.
                    _activity(
                        "a4",
                        f"{monday + timedelta(days=10)}T09:00:00",
                        type="Ride",
                        moving_time=3600,
                        load=90,
                    ),
                ],
            )
        )

        result = await get_week_compliance(week_offset=0, ctx=_ctx(mock_config))

        # Request shapes: both fetches cover exactly Monday..Sunday.
        e_params = events_route.calls.last.request.url.params
        assert e_params["oldest"] == monday.isoformat()
        assert e_params["newest"] == sunday.isoformat()
        a_params = activities_route.calls.last.request.url.params
        assert a_params["oldest"] == monday.isoformat()
        assert a_params["newest"] == sunday.isoformat()

        response = json.loads(result)
        data = response["data"]
        assert data["week"] == {
            "start": monday.isoformat(),
            "end": sunday.isoformat(),
            "offset": 0,
        }
        assert data["planned_count"] == 3
        assert data["completed_count"] == 2
        assert data["missed_count"] == 1
        assert data["unplanned_count"] == 1

        # Session 1: load ratio 95/100 = 0.95.
        s1 = data["sessions"][0]
        assert s1["sport"] == "Ride"
        assert s1["planned"]["event_id"] == 11
        assert s1["actual"]["activity_id"] == "a1"
        assert s1["duration_ratio"] == 0.972
        assert s1["load_ratio"] == 0.95
        assert s1["adherence"] == 0.95

        # Session 2: load ratio 60/50 = 1.2 (exactly at the cap).
        s2 = data["sessions"][1]
        assert s2["planned"]["event_id"] == 12
        assert s2["actual"]["activity_id"] == "a2"
        assert s2["adherence"] == 1.2

        # Weekly adherence: (0.95 + 1.2 + 0 for the missed swim) / 3 = 71.7%.
        assert data["adherence_percent"] == 71.7

        assert data["missed"][0]["event_id"] == 13
        assert data["unplanned"][0]["activity_id"] == "a3"
        assert data["totals"] == {
            "planned_load": 190,
            "actual_load": 185,
            "planned_seconds": 7800,
            "actual_seconds": 9100,
        }

    async def test_greedy_nearest_duration_pairing_same_day(self, mock_config, respx_mock):
        _today, monday, _sunday = _week_anchors()

        respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(
                200,
                json=[
                    _event(21, f"{monday}T08:00:00", type="Ride", moving_time=3600),
                    _event(22, f"{monday}T15:00:00", type="Ride", moving_time=7200),
                ],
            )
        )
        respx_mock.get("/athlete/i123456/activities").mock(
            return_value=Response(
                200,
                json=[
                    _activity("b1", f"{monday}T15:05:00", type="Ride", moving_time=7000),
                    _activity("b2", f"{monday}T08:05:00", type="Ride", moving_time=3700),
                ],
            )
        )

        result = await get_week_compliance(ctx=_ctx(mock_config))

        response = json.loads(result)
        sessions = response["data"]["sessions"]
        pairing = {s["planned"]["event_id"]: s["actual"]["activity_id"] for s in sessions}
        assert pairing == {21: "b2", 22: "b1"}
        # No planned load -> adherence falls back to duration ratios.
        by_event = {s["planned"]["event_id"]: s for s in sessions}
        assert by_event[21]["adherence"] == 1.028  # 3700/3600
        assert by_event[22]["adherence"] == 0.972  # 7000/7200
        assert response["data"]["adherence_percent"] == 100.0
        assert response["data"]["missed"] == []
        assert response["data"]["unplanned"] == []

    async def test_week_offset_shifts_requested_range(self, mock_config, respx_mock):
        _today, last_monday, last_sunday = _week_anchors(offset=-1)

        events_route = respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(200, json=[])
        )
        respx_mock.get("/athlete/i123456/activities").mock(return_value=Response(200, json=[]))

        result = await get_week_compliance(week_offset=-1, ctx=_ctx(mock_config))

        params = events_route.calls.last.request.url.params
        assert params["oldest"] == last_monday.isoformat()
        assert params["newest"] == last_sunday.isoformat()
        response = json.loads(result)
        assert response["data"]["week"]["offset"] == -1
        # No planned sessions: adherence is undefined, not 0.
        assert response["data"]["adherence_percent"] is None

    async def test_week_offset_out_of_range_rejected(self, mock_config, respx_mock):
        route = respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))

        result = await get_week_compliance(week_offset=60, ctx=_ctx(mock_config))

        assert not route.called
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_api_error_surfaces_as_api_error(self, mock_config, respx_mock):
        respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(500, json={"error": "boom"})
        )

        result = await get_week_compliance(ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "api_error"
