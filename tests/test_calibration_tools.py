"""Tests for calibration tools (FTP from ramp test)."""

import json
from unittest.mock import MagicMock

from httpx import Response

from intervals_icu_mcp.tools.calibration import set_ftp_from_ramp_test


def _ctx(mock_config):
    """Create a mock context carrying the test config."""
    mock_ctx = MagicMock()
    mock_ctx.get_state.return_value = mock_config
    return mock_ctx


def _power_curve(secs, watts):
    """Activity power-curve body: parallel secs/watts arrays (single object)."""
    return {"id": "act1", "secs": secs, "watts": watts}


def _sport_settings(ride_ftp=280, ride_id=5):
    """Sport-settings list with a Ride entry plus an unrelated Run entry."""
    return [
        {"id": 9, "types": ["Run", "TrailRun"], "lthr": 172},
        {"id": ride_id, "types": ["Ride", "VirtualRide"], "ftp": ride_ftp, "lthr": 160},
    ]


class TestSetFtpFromRampTest:
    async def test_dry_run_reports_without_writing(self, mock_config, respx_mock):
        curve_route = respx_mock.get("/activity/777/power-curve").mock(
            return_value=Response(200, json=_power_curve([5, 30, 60, 300], [850, 520, 400, 310]))
        )
        settings_route = respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=_sport_settings(ride_ftp=280, ride_id=5))
        )
        put_route = respx_mock.put("/athlete/i123456/sport-settings/5").mock(
            return_value=Response(200, json={"id": 5, "types": ["Ride"], "ftp": 300})
        )

        result = await set_ftp_from_ramp_test(activity_id="777", ctx=_ctx(mock_config))

        # Request shape: GET the activity power curve and the athlete's settings.
        assert curve_route.called
        assert curve_route.calls.last.request.method == "GET"
        assert curve_route.calls.last.request.url.path == "/api/v1/activity/777/power-curve"
        assert settings_route.called
        assert (
            settings_route.calls.last.request.url.path == "/api/v1/athlete/i123456/sport-settings"
        )
        # Dry run must never write.
        assert not put_route.called

        response = json.loads(result)
        data = response["data"]
        assert data["best_1min_watts"] == 400
        assert data["proposed_ftp"] == 300  # round(0.75 * 400)
        assert data["current_ftp"] == 280
        assert data["delta_watts"] == 20
        assert data["percent_change"] == 7.1
        assert data["sport_settings_id"] == 5
        assert data["dry_run"] is True
        assert data["written"] is False
        assert response["analysis"]["power_source"] == "activity_power_curve"
        assert response["analysis"]["within_sanity_guard"] is True

    async def test_write_puts_new_ftp_to_ride_settings(self, mock_config, respx_mock):
        respx_mock.get("/activity/777/power-curve").mock(
            return_value=Response(200, json=_power_curve([60], [400]))
        )
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=_sport_settings(ride_ftp=280, ride_id=5))
        )
        put_route = respx_mock.put("/athlete/i123456/sport-settings/5").mock(
            return_value=Response(200, json={"id": 5, "types": ["Ride"], "ftp": 300})
        )

        result = await set_ftp_from_ramp_test(
            activity_id="777", dry_run=False, ctx=_ctx(mock_config)
        )

        # Request shape: PUT only the ftp field to the Ride settings id.
        assert put_route.called
        request = put_route.calls.last.request
        assert request.method == "PUT"
        assert request.url.path == "/api/v1/athlete/i123456/sport-settings/5"
        assert json.loads(request.content) == {"ftp": 300}

        response = json.loads(result)
        assert response["data"]["written"] is True
        assert response["data"]["confirmed_ftp"] == 300
        assert response["data"]["proposed_ftp"] == 300

    async def test_sanity_guard_refuses_large_change(self, mock_config, respx_mock):
        # Best 1-min 400W -> proposed 300W vs current 200W = +50% > 25% guard.
        respx_mock.get("/activity/777/power-curve").mock(
            return_value=Response(200, json=_power_curve([60], [400]))
        )
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=_sport_settings(ride_ftp=200, ride_id=5))
        )
        put_route = respx_mock.put("/athlete/i123456/sport-settings/5").mock(
            return_value=Response(200, json={"id": 5, "types": ["Ride"], "ftp": 300})
        )

        result = await set_ftp_from_ramp_test(
            activity_id="777", dry_run=False, ctx=_ctx(mock_config)
        )

        assert not put_route.called
        response = json.loads(result)
        data = response["data"]
        assert data["written"] is False
        assert data["refused"] is True
        assert data["proposed_ftp"] == 300
        assert data["current_ftp"] == 200
        assert data["percent_change"] == 50.0
        assert response["analysis"]["within_sanity_guard"] is False
        assert "sanity guard" in response["metadata"]["message"]

    async def test_falls_back_to_best_efforts_when_curve_missing(self, mock_config, respx_mock):
        respx_mock.get("/activity/777/power-curve").mock(return_value=Response(404, json={}))
        efforts_route = respx_mock.get("/activity/777/best-efforts").mock(
            return_value=Response(200, json=[{"name": "1m", "average_watts": 380}])
        )
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=_sport_settings(ride_ftp=280, ride_id=5))
        )

        result = await set_ftp_from_ramp_test(activity_id="777", ctx=_ctx(mock_config))

        # Request shape: best-efforts must ask for the watts stream at 60s.
        assert efforts_route.called
        params = efforts_route.calls.last.request.url.params
        assert params["stream"] == "watts"
        assert params["duration"] == "60"

        response = json.loads(result)
        assert response["data"]["best_1min_watts"] == 380
        assert response["data"]["proposed_ftp"] == 285  # round(0.75 * 380)
        assert response["analysis"]["power_source"] == "best_efforts"

    async def test_falls_back_when_curve_lacks_60s_bin(self, mock_config, respx_mock):
        respx_mock.get("/activity/777/power-curve").mock(
            return_value=Response(200, json=_power_curve([5, 30], [850, 520]))
        )
        efforts_route = respx_mock.get("/activity/777/best-efforts").mock(
            return_value=Response(200, json=[{"name": "1m", "average_watts": 400}])
        )
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=_sport_settings())
        )

        result = await set_ftp_from_ramp_test(activity_id="777", ctx=_ctx(mock_config))

        assert efforts_route.called
        response = json.loads(result)
        assert response["data"]["proposed_ftp"] == 300
        assert response["analysis"]["power_source"] == "best_efforts"

    async def test_no_power_data_returns_error(self, mock_config, respx_mock):
        respx_mock.get("/activity/777/power-curve").mock(return_value=Response(404, json={}))
        respx_mock.get("/activity/777/best-efforts").mock(return_value=Response(200, json=[]))

        result = await set_ftp_from_ramp_test(activity_id="777", ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "no_data"
        assert "No 1-minute power data" in response["error"]["message"]

    async def test_no_ride_settings_returns_error(self, mock_config, respx_mock):
        respx_mock.get("/activity/777/power-curve").mock(
            return_value=Response(200, json=_power_curve([60], [400]))
        )
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=[{"id": 9, "types": ["Run"], "lthr": 172}])
        )

        result = await set_ftp_from_ramp_test(activity_id="777", ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "no_data"
        assert "Ride" in response["error"]["message"]

    async def test_empty_activity_id_is_validation_error(self, mock_config, respx_mock):
        result = await set_ftp_from_ramp_test(activity_id="   ", ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"
        assert not respx_mock.calls  # no HTTP traffic

    async def test_api_error_surfaces_as_error_response(self, mock_config, respx_mock):
        respx_mock.get("/activity/777/power-curve").mock(
            return_value=Response(500, json={"error": "boom"})
        )

        result = await set_ftp_from_ramp_test(activity_id="777", ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "api_error"
