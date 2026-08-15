"""Tests for athlete tools."""

from unittest.mock import MagicMock

from httpx import Response

from intervals_icu_mcp.tools.athlete import get_athlete_profile, get_fitness_summary


class TestGetAthleteProfile:
    """Tests for get_athlete_profile tool."""

    async def test_get_athlete_profile_success(
        self,
        mock_config,
        respx_mock,
        mock_athlete_data,
        mock_wellness_series,
    ):
        """Test successful athlete profile retrieval."""
        # Create mock context with config
        mock_ctx = MagicMock()
        mock_ctx.get_state.return_value = mock_config

        # Mock the API endpoints (fitness metrics come from the wellness endpoint)
        respx_mock.get("/athlete/i123456").mock(return_value=Response(200, json=mock_athlete_data))
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=mock_athlete_data["sport_settings"])
        )
        respx_mock.get("/athlete/i123456/wellness").mock(
            return_value=Response(200, json=mock_wellness_series)
        )

        result = await get_athlete_profile(ctx=mock_ctx)

        # Check for JSON response with expected fields
        import json

        response = json.loads(result)
        assert "data" in response
        assert "profile" in response["data"]
        assert response["data"]["profile"]["name"] == "Test Athlete"
        assert response["data"]["profile"]["id"] == "i123456"
        assert response["data"]["profile"]["email"] == "test@example.com"
        assert response["data"]["profile"]["weight_kg"] == 70.0


class TestGetFitnessSummary:
    """Tests for get_fitness_summary tool."""

    async def test_get_fitness_summary_success(
        self,
        mock_config,
        respx_mock,
        mock_athlete_data,
        mock_wellness_series,
    ):
        """Test successful fitness summary retrieval."""
        # Create mock context with config
        mock_ctx = MagicMock()
        mock_ctx.get_state.return_value = mock_config

        # Mock the API endpoints (fitness metrics come from the wellness endpoint)
        respx_mock.get("/athlete/i123456").mock(return_value=Response(200, json=mock_athlete_data))
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=mock_athlete_data["sport_settings"])
        )
        respx_mock.get("/athlete/i123456/wellness").mock(
            return_value=Response(200, json=mock_wellness_series)
        )

        result = await get_fitness_summary(ctx=mock_ctx)

        # Check for JSON response with expected fields
        import json

        response = json.loads(result)
        assert "data" in response
        assert "fitness_metrics" in response["data"]
        assert "ctl" in response["data"]["fitness_metrics"]

    async def test_get_fitness_summary_with_high_ramp_rate(
        self,
        mock_config,
        respx_mock,
        mock_athlete_data,
        mock_wellness_series,
    ):
        """Test fitness summary with high ramp rate warning."""
        # Create mock context with config
        mock_ctx = MagicMock()
        mock_ctx.get_state.return_value = mock_config

        # Give the latest wellness record a high ramp rate
        wellness_data = [record.copy() for record in mock_wellness_series]
        wellness_data[-1]["rampRate"] = 10.0

        respx_mock.get("/athlete/i123456").mock(return_value=Response(200, json=mock_athlete_data))
        respx_mock.get("/athlete/i123456/sport-settings").mock(
            return_value=Response(200, json=mock_athlete_data["sport_settings"])
        )
        respx_mock.get("/athlete/i123456/wellness").mock(
            return_value=Response(200, json=wellness_data)
        )

        result = await get_fitness_summary(ctx=mock_ctx)

        # Check for JSON response with ramp rate analysis
        import json

        response = json.loads(result)
        assert "analysis" in response
        assert "ramp_rate_status" in response["analysis"]
        assert response["analysis"]["ramp_rate_status"] == "high_risk"
