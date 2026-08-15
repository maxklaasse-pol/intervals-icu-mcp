"""Tests for calendar event tools (compact mode, description stripping)."""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

from httpx import Response

from intervals_icu_mcp.tools.events import COMPACT_EVENT_FIELDS, get_calendar_events


def _ctx(mock_config):
    """Create a mock context carrying the test config."""
    mock_ctx = MagicMock()
    mock_ctx.get_state.return_value = mock_config
    return mock_ctx


def _calendar_bodies():
    """One full-fat workout (today) and one note with a description (in 2 days)."""
    today = datetime.now().date()
    workout_date = f"{today}T10:00:00"
    note_date = f"{today + timedelta(days=2)}T00:00:00"
    return (
        workout_date,
        note_date,
        [
            {
                "id": 1,
                "start_date_local": workout_date,
                "category": "WORKOUT",
                "name": "Threshold Intervals",
                "type": "Ride",
                "description": "  5x5min @ FTP  ",
                "moving_time": 3600,
                "icu_training_load": 100,
                "icu_intensity": 0.9,
                "distance": 40000.0,
            },
            {
                "id": 2,
                "start_date_local": note_date,
                "category": "NOTE",
                "name": "Travel day",
                "description": "Flight to training camp",
            },
        ],
    )


class TestGetCalendarEventsCompact:
    async def test_default_behavior_unchanged(self, mock_config, respx_mock):
        workout_date, note_date, bodies = _calendar_bodies()
        route = respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(200, json=bodies)
        )

        result = await get_calendar_events(days_ahead=3, days_back=2, ctx=_ctx(mock_config))

        # Request shape: GET events with the computed date window.
        assert route.called
        request = route.calls.last.request
        assert request.method == "GET"
        assert request.url.path == "/api/v1/athlete/i123456/events"
        today = datetime.now()
        assert request.url.params["oldest"] == (today - timedelta(days=2)).strftime("%Y-%m-%d")
        assert request.url.params["newest"] == (today + timedelta(days=3)).strftime("%Y-%m-%d")

        response = json.loads(result)
        workout = response["data"]["events_by_date"][workout_date][0]
        # Full mode keeps every field, including descriptions and extra metrics.
        assert workout["description"] == "5x5min @ FTP"
        assert workout["event_id"] == 1
        assert workout["relative_timing"] == "today"
        assert workout["distance_meters"] == 40000.0
        assert workout["intensity_factor"] == 0.9
        assert workout["duration_seconds"] == 3600
        assert workout["training_load"] == 100
        note = response["data"]["events_by_date"][note_date][0]
        assert note["description"] == "Flight to training camp"
        assert response["data"]["summary"]["total_events"] == 2
        assert "compact" not in response["metadata"]
        assert "descriptions_stripped" not in response["metadata"]

    async def test_compact_returns_only_whitelisted_fields(self, mock_config, respx_mock):
        workout_date, note_date, bodies = _calendar_bodies()
        respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=bodies))

        result = await get_calendar_events(compact=True, ctx=_ctx(mock_config))

        response = json.loads(result)
        workout = response["data"]["events_by_date"][workout_date][0]
        assert set(workout) <= set(COMPACT_EVENT_FIELDS)
        assert workout == {
            "id": 1,
            "date": workout_date,
            "name": "Threshold Intervals",
            "category": "WORKOUT",
            "type": "Ride",
            "duration_seconds": 3600,
            "training_load": 100,
        }
        # The note has no type/duration/load: only the base identity fields remain.
        note = response["data"]["events_by_date"][note_date][0]
        assert note == {
            "id": 2,
            "date": note_date,
            "name": "Travel day",
            "category": "NOTE",
        }
        # Summary and date_range survive compaction; metadata flags the mode.
        assert response["data"]["summary"]["total_events"] == 2
        assert "date_range" in response["data"]
        assert response["metadata"]["compact"] is True

    async def test_include_description_false_strips_descriptions_only(
        self, mock_config, respx_mock
    ):
        workout_date, note_date, bodies = _calendar_bodies()
        respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=bodies))

        result = await get_calendar_events(include_description=False, ctx=_ctx(mock_config))

        response = json.loads(result)
        workout = response["data"]["events_by_date"][workout_date][0]
        note = response["data"]["events_by_date"][note_date][0]
        assert "description" not in workout
        assert "description" not in note
        # Everything else from full mode is intact.
        assert workout["event_id"] == 1
        assert workout["relative_timing"] == "today"
        assert workout["distance_meters"] == 40000.0
        assert workout["intensity_factor"] == 0.9
        assert response["metadata"]["descriptions_stripped"] is True

    async def test_api_error_surfaces_as_error_response(self, mock_config, respx_mock):
        respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(500, json={"error": "boom"})
        )

        result = await get_calendar_events(compact=True, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "api_error"
