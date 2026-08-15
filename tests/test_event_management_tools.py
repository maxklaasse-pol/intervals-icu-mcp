"""Tests for event management tools (categories, bulk delete, range delete)."""

import json
from unittest.mock import MagicMock

from httpx import Response

from intervals_icu_mcp.tools.event_management import (
    bulk_create_events,
    bulk_delete_events,
    bulk_update_events,
    create_event,
    delete_events_in_range,
    duplicate_events,
    mark_event_done,
    shift_events,
    update_event,
)


def _ctx(mock_config):
    """Create a mock context carrying the test config."""
    mock_ctx = MagicMock()
    mock_ctx.get_state.return_value = mock_config
    return mock_ctx


def _event_json(**overrides):
    """Minimal Event API response body."""
    body = {
        "id": 111,
        "start_date_local": "2026-10-04T09:00:00",
        "name": "Test Event",
        "category": "WORKOUT",
    }
    body.update(overrides)
    return body


class TestCreateEventCategories:
    """The API only accepts WORKOUT/RACE_A/RACE_B/RACE_C/NOTE/... — plain
    RACE or GOAL used to be forwarded verbatim and died server-side with an
    opaque "JSON parse error"."""

    async def test_race_alias_maps_to_race_a(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/events").mock(
            return_value=Response(200, json=_event_json(category="RACE_A"))
        )

        result = await create_event(
            start_date="2026-10-04",
            name="Köln Marathon",
            category="RACE",
            ctx=_ctx(mock_config),
        )

        sent = json.loads(route.calls.last.request.content)
        assert sent["category"] == "RACE_A"
        response = json.loads(result)
        assert response["data"]["category"] == "RACE_A"

    async def test_race_b_passes_through(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/events").mock(
            return_value=Response(200, json=_event_json(category="RACE_B"))
        )

        await create_event(
            start_date="2026-10-04",
            name="B-Race",
            category="race_b",
            ctx=_ctx(mock_config),
        )

        sent = json.loads(route.calls.last.request.content)
        assert sent["category"] == "RACE_B"

    async def test_goal_alias_maps_to_target(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/events").mock(
            return_value=Response(200, json=_event_json(category="TARGET"))
        )

        await create_event(
            start_date="2026-10-04",
            name="Weekly target",
            category="GOAL",
            ctx=_ctx(mock_config),
        )

        sent = json.loads(route.calls.last.request.content)
        assert sent["category"] == "TARGET"

    async def test_invalid_category_rejected_before_api_call(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/events").mock(
            return_value=Response(200, json=_event_json())
        )

        result = await create_event(
            start_date="2026-10-04",
            name="Nope",
            category="BANANA",
            ctx=_ctx(mock_config),
        )

        assert not route.called
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_workout_requires_duration(self, mock_config, respx_mock):
        result = await create_event(
            start_date="2026-10-04",
            name="Workout without duration",
            category="WORKOUT",
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"
        assert "duration_seconds" in response["error"]["message"]


class TestUpdateEventCategory:
    async def test_update_category_to_race(self, mock_config, respx_mock):
        route = respx_mock.put("/athlete/i123456/events/111").mock(
            return_value=Response(200, json=_event_json(category="RACE_B"))
        )

        result = await update_event(
            event_id=111,
            category="RACE_B",
            ctx=_ctx(mock_config),
        )

        sent = json.loads(route.calls.last.request.content)
        assert sent == {"category": "RACE_B"}
        response = json.loads(result)
        assert response["data"]["category"] == "RACE_B"

    async def test_update_invalid_category_rejected(self, mock_config, respx_mock):
        result = await update_event(
            event_id=111,
            category="MEDAL",
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"


class TestBulkCreateEvents:
    async def test_categories_normalized_in_bulk(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/events/bulk").mock(
            return_value=Response(
                200,
                json=[_event_json(category="RACE_A"), _event_json(id=112, category="TARGET")],
            )
        )

        events = json.dumps(
            [
                {
                    "start_date_local": "2026-10-04",
                    "name": "Race day",
                    "category": "RACE",
                },
                {
                    "start_date_local": "2026-10-05",
                    "name": "Season goal",
                    "category": "goal",
                },
            ]
        )
        result = await bulk_create_events(events=events, ctx=_ctx(mock_config))

        sent = json.loads(route.calls.last.request.content)
        assert sent[0]["category"] == "RACE_A"
        assert sent[1]["category"] == "TARGET"
        # bare dates are upgraded to T10:00:00
        assert sent[0]["start_date_local"] == "2026-10-04T10:00:00"
        response = json.loads(result)
        assert response["metadata"]["count"] == 2

    async def test_bulk_invalid_category_rejected(self, mock_config, respx_mock):
        events = json.dumps([{"start_date_local": "2026-10-04", "name": "X", "category": "PODIUM"}])
        result = await bulk_create_events(events=events, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"


class TestBulkDeleteEvents:
    """Bulk delete must use PUT /events/bulk-delete with DoomedEvent objects —
    DELETE /events/bulk does not exist (the API parses 'bulk' as an id → 422)."""

    async def test_bulk_delete_uses_bulk_delete_endpoint(self, mock_config, respx_mock):
        route = respx_mock.put("/athlete/i123456/events/bulk-delete").mock(
            return_value=Response(200, json={"eventsDeleted": 2})
        )

        result = await bulk_delete_events(event_ids="[123, 456]", ctx=_ctx(mock_config))

        sent = json.loads(route.calls.last.request.content)
        assert sent == [{"id": 123}, {"id": 456}]
        response = json.loads(result)
        assert response["data"]["deleted_count"] == 2
        assert response["data"]["requested_count"] == 2

    async def test_bulk_delete_reports_partial_deletion(self, mock_config, respx_mock):
        respx_mock.put("/athlete/i123456/events/bulk-delete").mock(
            return_value=Response(200, json={"eventsDeleted": 1})
        )

        result = await bulk_delete_events(event_ids="[123, 999]", ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["data"]["deleted_count"] == 1
        assert response["data"]["requested_count"] == 2

    async def test_bulk_delete_rejects_non_integer_ids(self, mock_config, respx_mock):
        result = await bulk_delete_events(event_ids='[123, "abc"]', ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"


class TestDeleteEventsInRange:
    async def test_range_delete_sends_expected_query(self, mock_config, respx_mock):
        route = respx_mock.delete("/athlete/i123456/events").mock(return_value=Response(200))

        result = await delete_events_in_range(
            oldest="2026-07-20",
            newest="2026-09-02",
            categories="WORKOUT",
            ctx=_ctx(mock_config),
        )

        params = route.calls.last.request.url.params
        assert params["oldest"] == "2026-07-20"
        assert params["newest"] == "2026-09-02"
        assert params["category"] == "WORKOUT"
        response = json.loads(result)
        assert response["data"]["deleted"] is True

    async def test_range_delete_normalizes_categories(self, mock_config, respx_mock):
        route = respx_mock.delete("/athlete/i123456/events").mock(return_value=Response(200))

        await delete_events_in_range(
            oldest="2026-07-20",
            newest="2026-09-02",
            categories="workout, race",
            ctx=_ctx(mock_config),
        )

        params = route.calls.last.request.url.params
        assert params["category"] == "WORKOUT,RACE_A"

    async def test_range_delete_rejects_reversed_dates(self, mock_config, respx_mock):
        result = await delete_events_in_range(
            oldest="2026-09-02",
            newest="2026-07-20",
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_range_delete_rejects_invalid_category(self, mock_config, respx_mock):
        result = await delete_events_in_range(
            oldest="2026-07-20",
            newest="2026-09-02",
            categories="WORKOUT,EVERYTHING",
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"


class TestBulkUpdateEvents:
    """No bulk field-update endpoint exists — the tool loops PUT per event, but
    validates the whole batch up front so a bad item never half-applies."""

    async def test_bulk_update_happy_path(self, mock_config, respx_mock):
        route_111 = respx_mock.put("/athlete/i123456/events/111").mock(
            return_value=Response(200, json=_event_json())
        )
        route_112 = respx_mock.put("/athlete/i123456/events/112").mock(
            return_value=Response(200, json=_event_json(id=112, category="RACE_A"))
        )

        updates = json.dumps(
            [
                {
                    "event_id": 111,
                    "name": "Threshold Run",
                    "start_date": "2026-10-06",
                    "duration_seconds": 2700,
                },
                {"event_id": 112, "category": "RACE", "training_load": 180},
            ]
        )
        result = await bulk_update_events(updates=updates, ctx=_ctx(mock_config))

        # First PUT: field names mapped, bare date upgraded to T10:00:00
        assert route_111.calls.last.request.method == "PUT"
        sent_111 = json.loads(route_111.calls.last.request.content)
        assert sent_111 == {
            "name": "Threshold Run",
            "start_date_local": "2026-10-06T10:00:00",
            "moving_time": 2700,
        }
        # Second PUT: RACE alias normalized to RACE_A, load mapped
        sent_112 = json.loads(route_112.calls.last.request.content)
        assert sent_112 == {"category": "RACE_A", "icu_training_load": 180}

        response = json.loads(result)
        assert response["data"]["updated_count"] == 2
        assert response["data"]["failed_count"] == 0
        assert response["data"]["results"] == [
            {"event_id": 111, "updated": True},
            {"event_id": 112, "updated": True},
        ]

    async def test_bulk_update_invalid_category_rejects_whole_batch(self, mock_config, respx_mock):
        route = respx_mock.put("/athlete/i123456/events/111").mock(
            return_value=Response(200, json=_event_json())
        )

        updates = json.dumps(
            [
                {"event_id": 111, "name": "Fine"},
                {"event_id": 222, "category": "BANANA"},
            ]
        )
        result = await bulk_update_events(updates=updates, ctx=_ctx(mock_config))

        assert not route.called  # even the valid item must not be applied
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"
        assert "event_id 222" in response["error"]["message"]

    async def test_bulk_update_invalid_date_rejects_whole_batch(self, mock_config, respx_mock):
        route = respx_mock.put("/athlete/i123456/events/111").mock(
            return_value=Response(200, json=_event_json())
        )

        updates = json.dumps(
            [
                {"event_id": 111, "name": "Fine"},
                {"event_id": 222, "start_date": "next tuesday"},
            ]
        )
        result = await bulk_update_events(updates=updates, ctx=_ctx(mock_config))

        assert not route.called
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_bulk_update_requires_event_id(self, mock_config, respx_mock):
        result = await bulk_update_events(
            updates=json.dumps([{"name": "Who am I?"}]), ctx=_ctx(mock_config)
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"
        assert "event_id" in response["error"]["message"]

    async def test_bulk_update_rejects_unknown_fields(self, mock_config, respx_mock):
        # start_date_local is the bulk_create field name — here it's start_date
        result = await bulk_update_events(
            updates=json.dumps([{"event_id": 111, "start_date_local": "2026-10-06"}]),
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"
        assert "start_date_local" in response["error"]["message"]

    async def test_bulk_update_requires_at_least_one_field(self, mock_config, respx_mock):
        result = await bulk_update_events(
            updates=json.dumps([{"event_id": 111}]), ctx=_ctx(mock_config)
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_bulk_update_reports_per_item_api_errors(self, mock_config, respx_mock):
        respx_mock.put("/athlete/i123456/events/111").mock(
            return_value=Response(200, json=_event_json())
        )
        respx_mock.put("/athlete/i123456/events/999").mock(
            return_value=Response(404, json={"error": "not found"})
        )

        updates = json.dumps(
            [
                {"event_id": 111, "name": "OK"},
                {"event_id": 999, "name": "Gone"},
            ]
        )
        result = await bulk_update_events(updates=updates, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["data"]["updated_count"] == 1
        assert response["data"]["failed_count"] == 1
        results = response["data"]["results"]
        assert results[0] == {"event_id": 111, "updated": True}
        assert results[1]["event_id"] == 999
        assert results[1]["updated"] is False
        assert "404" in results[1]["error"]


class TestShiftEvents:
    """shift_events slides a date range by N days, preserving time-of-day and
    leaving non-matching categories alone."""

    async def test_shift_happy_path_preserves_time_of_day(self, mock_config, respx_mock):
        list_route = respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(
                200,
                json=[
                    _event_json(id=201, start_date_local="2026-07-20T06:30:00", name="Swim"),
                    _event_json(id=202, start_date_local="2026-07-21T18:00:00", name="Run"),
                    _event_json(
                        id=203,
                        start_date_local="2026-07-21T10:00:00",
                        name="Trip note",
                        category="NOTE",
                    ),
                ],
            )
        )
        put_201 = respx_mock.put("/athlete/i123456/events/201").mock(
            return_value=Response(200, json=_event_json(id=201))
        )
        put_202 = respx_mock.put("/athlete/i123456/events/202").mock(
            return_value=Response(200, json=_event_json(id=202))
        )

        result = await shift_events(
            oldest="2026-07-20",
            newest="2026-07-26",
            shift_days=2,
            ctx=_ctx(mock_config),
        )

        # Listing request carries the date range
        params = list_route.calls.last.request.url.params
        assert params["oldest"] == "2026-07-20"
        assert params["newest"] == "2026-07-26"

        # Each workout PUT shifts the date but keeps the time of day
        sent_201 = json.loads(put_201.calls.last.request.content)
        assert sent_201 == {"start_date_local": "2026-07-22T06:30:00"}
        sent_202 = json.loads(put_202.calls.last.request.content)
        assert sent_202 == {"start_date_local": "2026-07-23T18:00:00"}

        response = json.loads(result)
        assert response["data"]["count"] == 2
        assert response["data"]["moved"] == [
            {
                "id": 201,
                "name": "Swim",
                "old_date": "2026-07-20T06:30:00",
                "new_date": "2026-07-22T06:30:00",
            },
            {
                "id": 202,
                "name": "Run",
                "old_date": "2026-07-21T18:00:00",
                "new_date": "2026-07-23T18:00:00",
            },
        ]
        # The NOTE (id 203) must not be touched: no PUT route exists for it, so
        # an attempt would have raised and surfaced as an internal_error.
        assert "error" not in response

    async def test_shift_backwards_across_month_boundary(self, mock_config, respx_mock):
        respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(
                200,
                json=[_event_json(id=301, start_date_local="2026-08-01T07:00:00")],
            )
        )
        put_route = respx_mock.put("/athlete/i123456/events/301").mock(
            return_value=Response(200, json=_event_json(id=301))
        )

        result = await shift_events(
            oldest="2026-07-27",
            newest="2026-08-02",
            shift_days=-1,
            ctx=_ctx(mock_config),
        )

        sent = json.loads(put_route.calls.last.request.content)
        assert sent == {"start_date_local": "2026-07-31T07:00:00"}
        response = json.loads(result)
        assert response["data"]["count"] == 1

    async def test_shift_rejects_zero_days(self, mock_config, respx_mock):
        route = respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))

        result = await shift_events(
            oldest="2026-07-20",
            newest="2026-07-26",
            shift_days=0,
            ctx=_ctx(mock_config),
        )

        assert not route.called
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_shift_rejects_more_than_90_days(self, mock_config, respx_mock):
        route = respx_mock.get("/athlete/i123456/events").mock(return_value=Response(200, json=[]))

        result = await shift_events(
            oldest="2026-07-20",
            newest="2026-07-26",
            shift_days=-91,
            ctx=_ctx(mock_config),
        )

        assert not route.called
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_shift_rejects_invalid_category(self, mock_config, respx_mock):
        result = await shift_events(
            oldest="2026-07-20",
            newest="2026-07-26",
            shift_days=1,
            categories="WORKOUT,VACATION",
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_shift_rejects_reversed_dates(self, mock_config, respx_mock):
        result = await shift_events(
            oldest="2026-07-26",
            newest="2026-07-20",
            shift_days=1,
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_shift_with_no_matching_events(self, mock_config, respx_mock):
        respx_mock.get("/athlete/i123456/events").mock(
            return_value=Response(
                200,
                json=[_event_json(id=203, category="NOTE", name="Not a workout")],
            )
        )

        result = await shift_events(
            oldest="2026-07-20",
            newest="2026-07-26",
            shift_days=1,
            ctx=_ctx(mock_config),
        )

        response = json.loads(result)
        assert response["data"]["count"] == 0
        assert response["data"]["moved"] == []


class TestDuplicateEvents:
    """duplicate_events uses the native POST /duplicate-events bulk endpoint
    with a DuplicateEventsDTO body — the way to stamp out a template week."""

    async def test_duplicate_week_happy_path(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/duplicate-events").mock(
            return_value=Response(
                200,
                json=[
                    _event_json(id=501, start_date_local="2026-07-27T06:30:00", name="Swim"),
                    _event_json(id=502, start_date_local="2026-07-28T18:00:00", name="Run"),
                ],
            )
        )

        result = await duplicate_events(
            event_ids="[201, 202]",
            num_copies=1,
            weeks_between=1,
            ctx=_ctx(mock_config),
        )

        assert route.calls.last.request.method == "POST"
        sent = json.loads(route.calls.last.request.content)
        assert sent == {"eventIds": [201, 202], "numCopies": 1, "weeksBetween": 1}

        response = json.loads(result)
        assert response["metadata"]["count"] == 2
        assert response["data"]["source_event_ids"] == [201, 202]
        assert response["data"]["events"][0]["id"] == 501
        assert response["data"]["events"][1]["name"] == "Run"

    async def test_duplicate_multiple_copies_sends_dto_fields(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/duplicate-events").mock(
            return_value=Response(200, json=[_event_json(id=601)])
        )

        await duplicate_events(
            event_ids="[201]",
            num_copies=4,
            weeks_between=2,
            ctx=_ctx(mock_config),
        )

        sent = json.loads(route.calls.last.request.content)
        assert sent == {"eventIds": [201], "numCopies": 4, "weeksBetween": 2}

    async def test_duplicate_rejects_non_integer_ids(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/duplicate-events").mock(
            return_value=Response(200, json=[])
        )

        result = await duplicate_events(event_ids='[201, "abc"]', ctx=_ctx(mock_config))

        assert not route.called
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_duplicate_rejects_empty_id_list(self, mock_config, respx_mock):
        result = await duplicate_events(event_ids="[]", ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_duplicate_rejects_invalid_json(self, mock_config, respx_mock):
        result = await duplicate_events(event_ids="not json", ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"

    async def test_duplicate_rejects_zero_copies(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/duplicate-events").mock(
            return_value=Response(200, json=[])
        )

        result = await duplicate_events(event_ids="[201]", num_copies=0, ctx=_ctx(mock_config))

        assert not route.called
        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"
        assert "num_copies" in response["error"]["message"]

    async def test_duplicate_rejects_excessive_weeks_between(self, mock_config, respx_mock):
        result = await duplicate_events(event_ids="[201]", weeks_between=53, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "validation_error"
        assert "weeks_between" in response["error"]["message"]


class TestMarkEventDone:
    """mark_event_done posts to /events/{id}/mark-done (no body) and gets a
    manual Activity back — the way to log a device-less session as completed."""

    async def test_mark_done_happy_path(self, mock_config, respx_mock):
        route = respx_mock.post("/athlete/i123456/events/111/mark-done").mock(
            return_value=Response(
                200,
                json={
                    "id": "m9876",
                    "start_date_local": "2026-07-18T10:00:00",
                    "name": "Kraul-Technik",
                    "type": "Swim",
                    "moving_time": 3600,
                    "icu_training_load": 55,
                },
            )
        )

        result = await mark_event_done(event_id=111, ctx=_ctx(mock_config))

        # POST with no request body, per openapi-spec.json
        assert route.calls.last.request.method == "POST"
        assert route.calls.last.request.content == b""

        response = json.loads(result)
        assert response["data"]["activity_id"] == "m9876"
        assert response["data"]["event_id"] == 111
        assert response["data"]["type"] == "Swim"
        assert response["data"]["duration_seconds"] == 3600
        assert response["data"]["training_load"] == 55

    async def test_mark_done_missing_event_returns_api_error(self, mock_config, respx_mock):
        respx_mock.post("/athlete/i123456/events/999/mark-done").mock(
            return_value=Response(404, json={"error": "not found"})
        )

        result = await mark_event_done(event_id=999, ctx=_ctx(mock_config))

        response = json.loads(result)
        assert response["error"]["type"] == "api_error"
        assert "404" in response["error"]["message"]
