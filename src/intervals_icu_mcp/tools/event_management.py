"""Event/calendar management tools for Intervals.icu MCP server."""

from datetime import datetime, timedelta
from typing import Annotated, Any, cast

from fastmcp import Context

from ..auth import ICUConfig
from ..client import ICUAPIError, ICUClient
from ..response_builder import ResponseBuilder
from ..schema_types import FlexFloat, FlexInt

# Categories the intervals.icu API actually accepts for calendar events.
# Anything else fails Jackson enum deserialization server-side and comes back
# as an opaque HTTP 400 "JSON parse error".
API_EVENT_CATEGORIES = [
    "WORKOUT",
    "RACE_A",
    "RACE_B",
    "RACE_C",
    "NOTE",
    "PLAN",
    "HOLIDAY",
    "SICK",
    "INJURED",
    "SEASON_START",
    "TARGET",
    "FITNESS_DAYS",
    "SET_EFTP",
    "SET_FITNESS",
]

# Friendly aliases: a plain RACE becomes an A-race, GOAL maps to TARGET.
CATEGORY_ALIASES = {"RACE": "RACE_A", "GOAL": "TARGET"}

CATEGORY_HELP = (
    "WORKOUT, NOTE, RACE_A/RACE_B/RACE_C (alias RACE=RACE_A), "
    "TARGET (alias GOAL), HOLIDAY, SEASON_START, FITNESS_DAYS, SICK, INJURED"
)


def _normalize_event_category(value: str) -> str | None:
    """Map a caller-supplied category to a valid API category, or None."""
    upper = value.strip().upper()
    upper = CATEGORY_ALIASES.get(upper, upper)
    return upper if upper in API_EVENT_CATEGORIES else None


# Fields accepted per item by bulk_update_events (update_event-style names).
BULK_UPDATE_FIELDS = (
    "event_id",
    "name",
    "description",
    "start_date",
    "event_type",
    "duration_seconds",
    "distance_meters",
    "training_load",
    "category",
)

# Maximum shift allowed by shift_events, in days (either direction).
MAX_SHIFT_DAYS = 90

# Sanity caps for duplicate_events: at most a year's worth of copies/spacing.
MAX_DUPLICATE_COPIES = 52
MAX_WEEKS_BETWEEN = 52


def _normalize_event_start_date(value: str) -> str | None:
    """Accept YYYY-MM-DD or full ISO datetime; upgrade bare date to YYYY-MM-DDT10:00:00.

    Returns the normalized string, or None if the input is unparseable.
    """
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if len(value) == 10:  # bare date — append a default time
        return f"{value}T10:00:00"
    return parsed.isoformat()


async def create_event(
    start_date: Annotated[
        str,
        "Start date: YYYY-MM-DD or full YYYY-MM-DDTHH:MM:SS (date-only is auto-upgraded to T10:00:00)",
    ],
    name: Annotated[str, "Event name"],
    category: Annotated[str, f"Event category: {CATEGORY_HELP}"],
    description: Annotated[str | None, "Event description (optional)"] = None,
    event_type: Annotated[str | None, "Activity type (e.g., Ride, Run, Swim)"] = None,
    duration_seconds: Annotated[
        FlexInt, "Planned duration in seconds (REQUIRED for WORKOUT events)"
    ] = None,
    distance_meters: Annotated[FlexFloat, "Planned distance in meters"] = None,
    training_load: Annotated[FlexInt, "Planned training load"] = None,
    ctx: Context | None = None,
) -> str:
    """Create a new calendar event (planned workout, note, race, or goal).

    Adds an event to your Intervals.icu calendar. Events can be workouts with
    planned metrics, notes for tracking information, races, or training goals.

    Args:
        start_date: Date in ISO-8601 format. Both ``YYYY-MM-DD`` and
            ``YYYY-MM-DDTHH:MM:SS`` are accepted. A bare date is auto-upgraded
            to ``T10:00:00`` before being sent to the API (which rejects the
            bare-date form with HTTP 422).
        name: Name of the event
        category: Type of event. Valid values (aliases in parentheses):
            WORKOUT, NOTE, RACE_A/RACE_B/RACE_C (RACE), TARGET (GOAL),
            HOLIDAY, SEASON_START, FITNESS_DAYS, SICK, INJURED
        description: Optional detailed description
        event_type: Activity type (e.g., "Ride", "Run", "Swim") for workouts
        duration_seconds: Planned duration for workouts. REQUIRED for WORKOUT
            events — the intervals.icu API otherwise stores an absurd default
            of 24000 seconds. Must be provided explicitly.
        distance_meters: Planned distance for workouts
        training_load: Planned training load for workouts

    Returns:
        JSON string with created event data
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    # Validate category (mapping friendly aliases to real API values)
    normalized_category = _normalize_event_category(category)
    if normalized_category is None:
        return ResponseBuilder.build_error_response(
            f"Invalid category '{category}'. Must be one of: {CATEGORY_HELP}",
            error_type="validation_error",
        )

    normalized_start = _normalize_event_start_date(start_date)
    if normalized_start is None:
        return ResponseBuilder.build_error_response(
            "Invalid date format. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS.",
            error_type="validation_error",
        )

    # Require duration_seconds for WORKOUT events — the API defaults to 24000s
    # otherwise which causes huge-silent-error confusion for users.
    if normalized_category == "WORKOUT" and duration_seconds is None:
        return ResponseBuilder.build_error_response(
            "duration_seconds is required for WORKOUT events. Pass an estimated "
            "duration in seconds (e.g. 1800 for a 30-minute workout).",
            error_type="validation_error",
        )

    try:
        # Build event data
        event_data: dict[str, Any] = {
            "start_date_local": normalized_start,
            "name": name,
            "category": normalized_category,
        }

        if description:
            event_data["description"] = description
        if event_type:
            event_data["type"] = event_type
        if duration_seconds is not None:
            event_data["moving_time"] = int(duration_seconds)
        if distance_meters is not None:
            event_data["distance"] = float(distance_meters)
        if training_load is not None:
            event_data["icu_training_load"] = int(training_load)

        async with ICUClient(config) as client:
            event = await client.create_event(event_data)

            event_result: dict[str, Any] = {
                "id": event.id,
                "start_date": event.start_date_local,
                "name": event.name,
                "category": event.category,
            }

            if event.description:
                event_result["description"] = event.description
            if event.type:
                event_result["type"] = event.type
            if event.moving_time:
                event_result["duration_seconds"] = event.moving_time
            if event.distance:
                event_result["distance_meters"] = event.distance
            if event.icu_training_load:
                event_result["training_load"] = event.icu_training_load

            return ResponseBuilder.build_response(
                data=event_result,
                query_type="create_event",
                metadata={"message": f"Successfully created {normalized_category.lower()}: {name}"},
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def update_event(
    event_id: Annotated[int, "Event ID to update"],
    name: Annotated[str | None, "Updated event name"] = None,
    description: Annotated[str | None, "Updated description"] = None,
    start_date: Annotated[
        str | None, "Updated start date (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS)"
    ] = None,
    event_type: Annotated[str | None, "Updated activity type"] = None,
    duration_seconds: Annotated[FlexInt, "Updated duration in seconds"] = None,
    distance_meters: Annotated[FlexFloat, "Updated distance in meters"] = None,
    training_load: Annotated[FlexInt, "Updated training load"] = None,
    category: Annotated[str | None, f"Updated event category: {CATEGORY_HELP}"] = None,
    ctx: Context | None = None,
) -> str:
    """Update an existing calendar event.

    Modifies one or more fields of an existing event. Only provide the fields
    you want to change - other fields will remain unchanged.

    Args:
        event_id: ID of the event to update
        name: New name for the event
        description: New description
        start_date: New start date. Both ``YYYY-MM-DD`` and full ISO datetime
            are accepted; a bare date is auto-upgraded to ``T10:00:00``.
        event_type: New activity type
        duration_seconds: New planned duration
        distance_meters: New planned distance
        training_load: New planned training load
        category: New category (e.g. flip a WORKOUT to RACE_A/RACE_B/RACE_C)

    Returns:
        JSON string with updated event data
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    normalized_start: str | None = None
    if start_date is not None:
        normalized_start = _normalize_event_start_date(start_date)
        if normalized_start is None:
            return ResponseBuilder.build_error_response(
                "Invalid date format. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS.",
                error_type="validation_error",
            )

    normalized_category: str | None = None
    if category is not None:
        normalized_category = _normalize_event_category(category)
        if normalized_category is None:
            return ResponseBuilder.build_error_response(
                f"Invalid category '{category}'. Must be one of: {CATEGORY_HELP}",
                error_type="validation_error",
            )

    try:
        # Build update data (only include provided fields)
        event_data: dict[str, Any] = {}

        if name is not None:
            event_data["name"] = name
        if normalized_category is not None:
            event_data["category"] = normalized_category
        if description is not None:
            event_data["description"] = description
        if normalized_start is not None:
            event_data["start_date_local"] = normalized_start
        if event_type is not None:
            event_data["type"] = event_type
        if duration_seconds is not None:
            event_data["moving_time"] = int(duration_seconds)
        if distance_meters is not None:
            event_data["distance"] = float(distance_meters)
        if training_load is not None:
            event_data["icu_training_load"] = int(training_load)

        if not event_data:
            return ResponseBuilder.build_error_response(
                "No fields provided to update. Please specify at least one field to change.",
                error_type="validation_error",
            )

        async with ICUClient(config) as client:
            event = await client.update_event(event_id, event_data)

            event_result: dict[str, Any] = {
                "id": event.id,
                "start_date": event.start_date_local,
                "name": event.name,
                "category": event.category,
            }

            if event.description:
                event_result["description"] = event.description
            if event.type:
                event_result["type"] = event.type
            if event.moving_time:
                event_result["duration_seconds"] = event.moving_time
            if event.distance:
                event_result["distance_meters"] = event.distance
            if event.icu_training_load:
                event_result["training_load"] = event.icu_training_load

            return ResponseBuilder.build_response(
                data=event_result,
                query_type="update_event",
                metadata={"message": f"Successfully updated event {event_id}"},
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def delete_event(
    event_id: Annotated[int, "Event ID to delete"],
    ctx: Context | None = None,
) -> str:
    """Delete a calendar event.

    Permanently removes an event from your calendar. This action cannot be undone.

    Args:
        event_id: ID of the event to delete

    Returns:
        JSON string with deletion confirmation
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            success = await client.delete_event(event_id)

            if success:
                return ResponseBuilder.build_response(
                    data={"event_id": event_id, "deleted": True},
                    query_type="delete_event",
                    metadata={"message": f"Successfully deleted event {event_id}"},
                )
            else:
                return ResponseBuilder.build_error_response(
                    f"Failed to delete event {event_id}",
                    error_type="api_error",
                )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def bulk_create_events(
    events: Annotated[
        str,
        "JSON string containing array of events. Each event should have: start_date_local, name, category, and optional fields like description, type, moving_time, distance, icu_training_load",
    ],
    ctx: Context | None = None,
) -> str:
    """Create multiple calendar events in a single operation.

    This is more efficient than creating events one at a time. Provide a JSON array
    of event objects, each with the same structure as create_event.

    Args:
        events: JSON array of event objects to create

    Returns:
        JSON string with created events
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        import json

        # Parse the JSON string
        try:
            parsed_data = json.loads(events)
        except json.JSONDecodeError as e:
            return ResponseBuilder.build_error_response(
                f"Invalid JSON format: {str(e)}", error_type="validation_error"
            )

        if not isinstance(parsed_data, list):
            return ResponseBuilder.build_error_response(
                "Events must be a JSON array", error_type="validation_error"
            )

        # Type cast after validation
        events_data: list[dict[str, Any]] = parsed_data  # type: ignore[assignment]

        # Validate each event
        for i, event_data in enumerate(events_data):
            if "start_date_local" not in event_data:
                return ResponseBuilder.build_error_response(
                    f"Event {i}: Missing required field 'start_date_local'",
                    error_type="validation_error",
                )
            if "name" not in event_data:
                return ResponseBuilder.build_error_response(
                    f"Event {i}: Missing required field 'name'", error_type="validation_error"
                )
            if "category" not in event_data:
                return ResponseBuilder.build_error_response(
                    f"Event {i}: Missing required field 'category'",
                    error_type="validation_error",
                )
            normalized_category = _normalize_event_category(str(event_data["category"]))
            if normalized_category is None:
                return ResponseBuilder.build_error_response(
                    f"Event {i}: Invalid category '{event_data['category']}'. "
                    f"Must be one of: {CATEGORY_HELP}",
                    error_type="validation_error",
                )

            # Normalize category to a valid API value (aliases resolved)
            event_data["category"] = normalized_category

            # Normalize date format (auto-upgrade bare date to T10:00:00)
            normalized = _normalize_event_start_date(event_data["start_date_local"])
            if normalized is None:
                return ResponseBuilder.build_error_response(
                    f"Event {i}: Invalid date format. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS.",
                    error_type="validation_error",
                )
            event_data["start_date_local"] = normalized

        async with ICUClient(config) as client:
            created_events = await client.bulk_create_events(events_data)

            events_result: list[dict[str, Any]] = []
            for event in created_events:
                event_info: dict[str, Any] = {
                    "id": event.id,
                    "start_date": event.start_date_local,
                    "name": event.name,
                    "category": event.category,
                }

                if event.description:
                    event_info["description"] = event.description
                if event.type:
                    event_info["type"] = event.type
                if event.moving_time:
                    event_info["duration_seconds"] = event.moving_time
                if event.distance:
                    event_info["distance_meters"] = event.distance
                if event.icu_training_load:
                    event_info["training_load"] = event.icu_training_load

                events_result.append(event_info)

            return ResponseBuilder.build_response(
                data={"events": events_result},
                query_type="bulk_create_events",
                metadata={
                    "message": f"Successfully created {len(created_events)} events",
                    "count": len(created_events),
                },
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def bulk_delete_events(
    event_ids: Annotated[str, "JSON array of event IDs to delete (e.g., '[123, 456, 789]')"],
    ctx: Context | None = None,
) -> str:
    """Delete multiple calendar events in a single operation.

    This is more efficient than deleting events one at a time. Provide a JSON array
    of event IDs to delete.

    Args:
        event_ids: JSON array of event IDs (integers)

    Returns:
        JSON string with deletion confirmation
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        import json

        # Parse the JSON string
        try:
            parsed_data = json.loads(event_ids)
        except json.JSONDecodeError as e:
            return ResponseBuilder.build_error_response(
                f"Invalid JSON format: {str(e)}", error_type="validation_error"
            )

        if not isinstance(parsed_data, list):
            return ResponseBuilder.build_error_response(
                "Event IDs must be a JSON array", error_type="validation_error"
            )

        if not parsed_data:
            return ResponseBuilder.build_error_response(
                "Must provide at least one event ID to delete", error_type="validation_error"
            )

        candidate_ids = cast("list[object]", parsed_data)
        if not all(isinstance(item, int) for item in candidate_ids):
            return ResponseBuilder.build_error_response(
                "Event IDs must all be integers", error_type="validation_error"
            )

        # Type cast after validation
        ids_list = cast("list[int]", candidate_ids)

        async with ICUClient(config) as client:
            result = await client.bulk_delete_events(ids_list)

            deleted = result.get("eventsDeleted")
            deleted_count = deleted if deleted is not None else len(ids_list)
            return ResponseBuilder.build_response(
                data={
                    "requested_count": len(ids_list),
                    "deleted_count": deleted_count,
                    "event_ids": ids_list,
                },
                query_type="bulk_delete_events",
                metadata={
                    "message": (
                        f"Deleted {deleted_count} of {len(ids_list)} requested events "
                        "(ids that no longer exist are ignored by the API)"
                    )
                },
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def delete_events_in_range(
    oldest: Annotated[str, "Local date (YYYY-MM-DD) of the oldest event to delete (inclusive)"],
    newest: Annotated[str, "Local date (YYYY-MM-DD) of the newest event to delete (inclusive)"],
    categories: Annotated[
        str,
        "Comma-separated categories to delete, e.g. 'WORKOUT' or 'WORKOUT,NOTE'. "
        f"Defaults to WORKOUT only, so notes and races survive. Valid: {CATEGORY_HELP}",
    ] = "WORKOUT",
    ctx: Context | None = None,
) -> str:
    """Delete ALL events of the given categories in a date range.

    The efficient way to clear a block of planned workouts (e.g. when replacing
    a training plan) without collecting individual event IDs first. Both dates
    are required and inclusive. Categories default to WORKOUT only — notes,
    races and other calendar entries are untouched unless explicitly listed.

    This action cannot be undone; double-check the range before calling.

    Args:
        oldest: Local date (YYYY-MM-DD) of the oldest event to delete
        newest: Local date (YYYY-MM-DD) of the newest event to delete
        categories: Comma-separated event categories (default: WORKOUT)

    Returns:
        JSON string with deletion confirmation
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        oldest_date = datetime.fromisoformat(oldest).date()
        newest_date = datetime.fromisoformat(newest).date()
    except ValueError:
        return ResponseBuilder.build_error_response(
            "Invalid date format. Use YYYY-MM-DD.", error_type="validation_error"
        )

    if oldest_date > newest_date:
        return ResponseBuilder.build_error_response(
            "'oldest' must be on or before 'newest'.", error_type="validation_error"
        )

    normalized_categories: list[str] = []
    for raw in categories.split(","):
        normalized = _normalize_event_category(raw)
        if normalized is None:
            return ResponseBuilder.build_error_response(
                f"Invalid category '{raw.strip()}'. Must be one of: {CATEGORY_HELP}",
                error_type="validation_error",
            )
        if normalized not in normalized_categories:
            normalized_categories.append(normalized)

    try:
        async with ICUClient(config) as client:
            result = await client.delete_events_range(
                str(oldest_date), str(newest_date), normalized_categories
            )

            return ResponseBuilder.build_response(
                data={
                    "oldest": str(oldest_date),
                    "newest": str(newest_date),
                    "categories": normalized_categories,
                    "deleted": True,
                    "result": result,
                },
                query_type="delete_events_in_range",
                metadata={
                    "message": (
                        f"Deleted all {'/'.join(normalized_categories)} events "
                        f"from {oldest_date} to {newest_date}"
                    )
                },
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def duplicate_event(
    event_id: Annotated[int, "Event ID to duplicate"],
    new_date: Annotated[str, "New date for the duplicated event (YYYY-MM-DD format)"],
    ctx: Context | None = None,
) -> str:
    """Duplicate an existing event to a new date.

    Creates a copy of an event with all its properties (name, type, duration, etc.)
    but with a new date. Useful for repeating workouts or events.

    Args:
        event_id: ID of the event to duplicate
        new_date: New date in YYYY-MM-DD format

    Returns:
        JSON string with the duplicated event
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    normalized_new_date = _normalize_event_start_date(new_date)
    if normalized_new_date is None:
        return ResponseBuilder.build_error_response(
            "Invalid date format. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS.",
            error_type="validation_error",
        )

    try:
        async with ICUClient(config) as client:
            duplicated_event = await client.duplicate_event(event_id, normalized_new_date)

            event_result: dict[str, Any] = {
                "id": duplicated_event.id,
                "start_date": duplicated_event.start_date_local,
                "name": duplicated_event.name,
                "category": duplicated_event.category,
                "original_event_id": event_id,
            }

            if duplicated_event.description:
                event_result["description"] = duplicated_event.description
            if duplicated_event.type:
                event_result["type"] = duplicated_event.type
            if duplicated_event.moving_time:
                event_result["duration_seconds"] = duplicated_event.moving_time
            if duplicated_event.distance:
                event_result["distance_meters"] = duplicated_event.distance
            if duplicated_event.icu_training_load:
                event_result["training_load"] = duplicated_event.icu_training_load

            return ResponseBuilder.build_response(
                data=event_result,
                query_type="duplicate_event",
                metadata={
                    "message": f"Successfully duplicated event {event_id} to {new_date}",
                    "original_event_id": event_id,
                },
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def duplicate_events(
    event_ids: Annotated[str, "JSON array of event IDs to duplicate (e.g., '[123, 456]')"],
    num_copies: Annotated[
        int, f"Number of copies to create of each event (1-{MAX_DUPLICATE_COPIES})"
    ] = 1,
    weeks_between: Annotated[int, f"Weeks between successive copies (1-{MAX_WEEKS_BETWEEN})"] = 1,
    ctx: Context | None = None,
) -> str:
    """Duplicate multiple events at once, spaced N weeks apart.

    The native intervals.icu bulk-duplicate: every listed event is copied
    ``num_copies`` times, each copy landing ``weeks_between`` weeks after the
    previous one (same weekday and time of day). The typical use-case: select
    all workouts of a template week and stamp it out over the following weeks
    of a training block.

    Args:
        event_ids: JSON array of event IDs (integers) to duplicate
        num_copies: How many copies to create of each event (default 1)
        weeks_between: Weeks between successive copies (default 1)

    Returns:
        JSON string listing the created events grouped by date
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    if not 1 <= num_copies <= MAX_DUPLICATE_COPIES:
        return ResponseBuilder.build_error_response(
            f"num_copies must be between 1 and {MAX_DUPLICATE_COPIES} (got {num_copies}).",
            error_type="validation_error",
        )
    if not 1 <= weeks_between <= MAX_WEEKS_BETWEEN:
        return ResponseBuilder.build_error_response(
            f"weeks_between must be between 1 and {MAX_WEEKS_BETWEEN} (got {weeks_between}).",
            error_type="validation_error",
        )

    try:
        import json

        try:
            parsed_data = json.loads(event_ids)
        except json.JSONDecodeError as e:
            return ResponseBuilder.build_error_response(
                f"Invalid JSON format: {str(e)}", error_type="validation_error"
            )

        if not isinstance(parsed_data, list):
            return ResponseBuilder.build_error_response(
                "Event IDs must be a JSON array", error_type="validation_error"
            )
        if not parsed_data:
            return ResponseBuilder.build_error_response(
                "Must provide at least one event ID to duplicate", error_type="validation_error"
            )

        candidate_ids = cast("list[object]", parsed_data)
        if not all(isinstance(item, int) and not isinstance(item, bool) for item in candidate_ids):
            return ResponseBuilder.build_error_response(
                "Event IDs must all be integers", error_type="validation_error"
            )
        ids_list = cast("list[int]", candidate_ids)

        async with ICUClient(config) as client:
            created = await client.duplicate_events(
                ids_list, num_copies=num_copies, weeks_between=weeks_between
            )

            events_result: list[dict[str, Any]] = []
            for event in created:
                event_info: dict[str, Any] = {
                    "id": event.id,
                    "start_date": event.start_date_local,
                    "name": event.name,
                    "category": event.category,
                }
                if event.type:
                    event_info["type"] = event.type
                if event.moving_time:
                    event_info["duration_seconds"] = event.moving_time
                if event.distance:
                    event_info["distance_meters"] = event.distance
                if event.icu_training_load:
                    event_info["training_load"] = event.icu_training_load
                events_result.append(event_info)

            return ResponseBuilder.build_response(
                data={
                    "events": events_result,
                    "source_event_ids": ids_list,
                    "num_copies": num_copies,
                    "weeks_between": weeks_between,
                },
                query_type="duplicate_events",
                metadata={
                    "message": (
                        f"Created {len(created)} event(s): {num_copies} cop"
                        f"{'y' if num_copies == 1 else 'ies'} of {len(ids_list)} event(s), "
                        f"{weeks_between} week(s) apart"
                    ),
                    "count": len(created),
                },
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def mark_event_done(
    event_id: Annotated[int, "ID of the planned event (WORKOUT) to mark as completed"],
    ctx: Context | None = None,
) -> str:
    """Mark a planned workout as completed.

    Creates a manual activity matching the planned workout (same type,
    duration, load), which makes intervals.icu treat the session as done and
    count its load in the fitness model. Use this for sessions completed
    without a recording device (e.g. a pool swim or gym session).

    Args:
        event_id: ID of the planned event to mark as done

    Returns:
        JSON string with the created manual activity
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        async with ICUClient(config) as client:
            activity = await client.mark_event_done(event_id)

            activity_result: dict[str, Any] = {
                "activity_id": activity.id,
                "event_id": event_id,
                "start_date": activity.start_date_local,
                "name": activity.name,
            }
            if activity.type:
                activity_result["type"] = activity.type
            if activity.moving_time:
                activity_result["duration_seconds"] = activity.moving_time
            if activity.distance:
                activity_result["distance_meters"] = activity.distance
            if activity.icu_training_load:
                activity_result["training_load"] = activity.icu_training_load

            return ResponseBuilder.build_response(
                data=activity_result,
                query_type="mark_event_done",
                metadata={
                    "message": (
                        f"Marked event {event_id} as done — created manual activity {activity.id}"
                    )
                },
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


def _prepare_bulk_update_item(index: int, item: object) -> tuple[int, dict[str, Any]] | str:
    """Validate one bulk-update item and build its PUT payload.

    Returns ``(event_id, payload)`` on success, or an error message string
    identifying the offending item on failure. No API calls happen here, so
    an invalid item rejects the whole batch before anything is modified.
    """
    if not isinstance(item, dict):
        return f"Update {index}: must be a JSON object, got {type(item).__name__}"

    # json.loads yields dict[Unknown, Unknown]; keys are always strings.
    item = cast("dict[str, Any]", item)

    unknown = [key for key in item if key not in BULK_UPDATE_FIELDS]
    if unknown:
        return (
            f"Update {index}: unknown field(s) {', '.join(sorted(unknown))}. "
            f"Allowed fields: {', '.join(BULK_UPDATE_FIELDS)}"
        )

    event_id = item.get("event_id")
    if not isinstance(event_id, int) or isinstance(event_id, bool):
        return f"Update {index}: 'event_id' is required and must be an integer"

    payload: dict[str, Any] = {}

    if "name" in item:
        payload["name"] = str(item["name"])
    if "description" in item:
        payload["description"] = str(item["description"])
    if "event_type" in item:
        payload["type"] = str(item["event_type"])

    if "category" in item:
        normalized_category = _normalize_event_category(str(item["category"]))
        if normalized_category is None:
            return (
                f"Update {index} (event_id {event_id}): invalid category "
                f"'{item['category']}'. Must be one of: {CATEGORY_HELP}"
            )
        payload["category"] = normalized_category

    if "start_date" in item:
        normalized_start = _normalize_event_start_date(str(item["start_date"]))
        if normalized_start is None:
            return (
                f"Update {index} (event_id {event_id}): invalid start_date "
                f"'{item['start_date']}'. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS."
            )
        payload["start_date_local"] = normalized_start

    if "duration_seconds" in item:
        try:
            payload["moving_time"] = int(item["duration_seconds"])
        except (TypeError, ValueError):
            return f"Update {index} (event_id {event_id}): duration_seconds must be a number"
    if "distance_meters" in item:
        try:
            payload["distance"] = float(item["distance_meters"])
        except (TypeError, ValueError):
            return f"Update {index} (event_id {event_id}): distance_meters must be a number"
    if "training_load" in item:
        try:
            payload["icu_training_load"] = int(item["training_load"])
        except (TypeError, ValueError):
            return f"Update {index} (event_id {event_id}): training_load must be a number"

    if not payload:
        return (
            f"Update {index} (event_id {event_id}): no fields to update. "
            "Provide at least one of: name, description, start_date, event_type, "
            "duration_seconds, distance_meters, training_load, category"
        )

    return event_id, payload


async def bulk_update_events(
    updates: Annotated[
        str,
        "JSON string containing an array of update objects. Each needs event_id (integer) "
        "plus at least one field to change: name, description, start_date, event_type, "
        "duration_seconds, distance_meters, training_load, category",
    ],
    ctx: Context | None = None,
) -> str:
    """Update fields on multiple calendar events in one call.

    The intervals.icu API has no bulk field-update endpoint, so this loops a
    PUT per event — but as a single tool call it replaces the ~28 individual
    update_event calls a rescheduled training week otherwise needs.

    All items are validated up front (categories via the same alias rules as
    create_event, dates auto-upgraded from YYYY-MM-DD to T10:00:00). Any
    invalid item rejects the whole batch before a single event is touched.
    Per-event API failures do not abort the rest of the batch; each item
    reports its own outcome.

    Args:
        updates: JSON array of objects, each with ``event_id`` plus the fields
            to change (same names as update_event: name, description,
            start_date, event_type, duration_seconds, distance_meters,
            training_load, category).

    Returns:
        JSON string with per-item results ``{event_id, updated, error?}``
        and updated/failed counts
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    try:
        import json

        try:
            parsed_data = json.loads(updates)
        except json.JSONDecodeError as e:
            return ResponseBuilder.build_error_response(
                f"Invalid JSON format: {str(e)}", error_type="validation_error"
            )

        if not isinstance(parsed_data, list):
            return ResponseBuilder.build_error_response(
                "Updates must be a JSON array", error_type="validation_error"
            )
        if not parsed_data:
            return ResponseBuilder.build_error_response(
                "Must provide at least one update", error_type="validation_error"
            )

        # Validate ALL items before any API call — one bad item rejects the batch.
        prepared: list[tuple[int, dict[str, Any]]] = []
        for i, item in enumerate(cast("list[object]", parsed_data)):
            outcome = _prepare_bulk_update_item(i, item)
            if isinstance(outcome, str):
                return ResponseBuilder.build_error_response(outcome, error_type="validation_error")
            prepared.append(outcome)

        results: list[dict[str, Any]] = []
        updated_count = 0
        async with ICUClient(config) as client:
            for event_id, payload in prepared:
                try:
                    await client.update_event(event_id, payload)
                    results.append({"event_id": event_id, "updated": True})
                    updated_count += 1
                except ICUAPIError as e:
                    results.append({"event_id": event_id, "updated": False, "error": e.message})

        failed_count = len(prepared) - updated_count
        return ResponseBuilder.build_response(
            data={
                "results": results,
                "requested_count": len(prepared),
                "updated_count": updated_count,
                "failed_count": failed_count,
            },
            query_type="bulk_update_events",
            metadata={"message": f"Updated {updated_count} of {len(prepared)} events"},
        )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )


async def shift_events(
    oldest: Annotated[str, "Local date (YYYY-MM-DD) of the oldest event to shift (inclusive)"],
    newest: Annotated[str, "Local date (YYYY-MM-DD) of the newest event to shift (inclusive)"],
    shift_days: Annotated[
        int,
        f"Days to shift: positive = later, negative = earlier. Non-zero, max ±{MAX_SHIFT_DAYS}",
    ],
    categories: Annotated[
        str,
        "Comma-separated categories to shift, e.g. 'WORKOUT' or 'WORKOUT,NOTE'. "
        f"Defaults to WORKOUT only, so notes and races stay put. Valid: {CATEGORY_HELP}",
    ] = "WORKOUT",
    ctx: Context | None = None,
) -> str:
    """Shift all matching events in a date range by a number of days.

    Slides every event of the given categories between ``oldest`` and
    ``newest`` (inclusive) forward (positive ``shift_days``) or backward
    (negative) while PRESERVING each event's time of day. The typical
    use-case: a business trip blows up a training week, so slide the
    remaining sessions by a day instead of editing each one.

    Categories default to WORKOUT only — races and notes are untouched
    unless explicitly listed. ``shift_days`` of 0 or beyond ±90 is refused.

    Args:
        oldest: Local date (YYYY-MM-DD) of the oldest event to shift
        newest: Local date (YYYY-MM-DD) of the newest event to shift
        shift_days: Number of days to shift (positive = later)
        categories: Comma-separated event categories (default: WORKOUT)

    Returns:
        JSON string listing the moved events (id, name, old date, new date)
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    if shift_days == 0:
        return ResponseBuilder.build_error_response(
            "shift_days must not be 0 — a zero-day shift is a no-op.",
            error_type="validation_error",
        )
    if abs(shift_days) > MAX_SHIFT_DAYS:
        return ResponseBuilder.build_error_response(
            f"shift_days must be between -{MAX_SHIFT_DAYS} and {MAX_SHIFT_DAYS} "
            f"(got {shift_days}).",
            error_type="validation_error",
        )

    try:
        oldest_date = datetime.fromisoformat(oldest).date()
        newest_date = datetime.fromisoformat(newest).date()
    except ValueError:
        return ResponseBuilder.build_error_response(
            "Invalid date format. Use YYYY-MM-DD.", error_type="validation_error"
        )

    if oldest_date > newest_date:
        return ResponseBuilder.build_error_response(
            "'oldest' must be on or before 'newest'.", error_type="validation_error"
        )

    normalized_categories: list[str] = []
    for raw in categories.split(","):
        normalized = _normalize_event_category(raw)
        if normalized is None:
            return ResponseBuilder.build_error_response(
                f"Invalid category '{raw.strip()}'. Must be one of: {CATEGORY_HELP}",
                error_type="validation_error",
            )
        if normalized not in normalized_categories:
            normalized_categories.append(normalized)

    try:
        moved: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        async with ICUClient(config) as client:
            events = await client.get_events(oldest=str(oldest_date), newest=str(newest_date))

            targets = [e for e in events if e.category in normalized_categories]
            targets.sort(key=lambda e: e.start_date_local)

            if not targets:
                return ResponseBuilder.build_response(
                    data={
                        "moved": [],
                        "count": 0,
                        "shift_days": shift_days,
                        "date_range": {"oldest": str(oldest_date), "newest": str(newest_date)},
                        "categories": normalized_categories,
                    },
                    query_type="shift_events",
                    metadata={
                        "message": (
                            f"No {'/'.join(normalized_categories)} events found "
                            f"between {oldest_date} and {newest_date} — nothing to shift"
                        )
                    },
                )

            for event in targets:
                old_start = event.start_date_local
                # fromisoformat handles both bare dates and full datetimes;
                # adding a day-granular timedelta preserves the time of day.
                new_start = (
                    datetime.fromisoformat(old_start) + timedelta(days=shift_days)
                ).isoformat()
                try:
                    await client.update_event(event.id, {"start_date_local": new_start})
                    moved.append(
                        {
                            "id": event.id,
                            "name": event.name,
                            "old_date": old_start,
                            "new_date": new_start,
                        }
                    )
                except ICUAPIError as e:
                    failed.append({"id": event.id, "name": event.name, "error": e.message})

        data: dict[str, Any] = {
            "moved": moved,
            "count": len(moved),
            "shift_days": shift_days,
            "date_range": {"oldest": str(oldest_date), "newest": str(newest_date)},
            "categories": normalized_categories,
        }
        if failed:
            data["failed"] = failed

        direction = "later" if shift_days > 0 else "earlier"
        message = f"Shifted {len(moved)} event(s) {abs(shift_days)} day(s) {direction}"
        if failed:
            message += f"; {len(failed)} event(s) failed to update"

        return ResponseBuilder.build_response(
            data=data,
            query_type="shift_events",
            metadata={"message": message},
        )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )
