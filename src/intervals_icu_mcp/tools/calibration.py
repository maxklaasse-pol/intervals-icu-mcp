"""Threshold calibration tools for Intervals.icu MCP server."""

from typing import Annotated, Any

from fastmcp import Context

from ..auth import ICUConfig
from ..client import ICUAPIError, ICUClient
from ..models import CurveBucket, SportSettings
from ..response_builder import ResponseBuilder

# Standard ramp-test protocol: FTP is estimated as 75% of the best 1-minute power.
RAMP_TEST_FACTOR = 0.75
RAMP_TEST_DURATION_SECS = 60

# Sanity guard: refuse to write an FTP that differs from the current value by
# more than this percentage — a ramp test on a bad day (or the wrong activity)
# should not silently wreck every zone-derived metric.
MAX_FTP_CHANGE_PERCENT = 25.0


def _best_watts_at(curve: CurveBucket, target_secs: int) -> float | None:
    """Read the mean-max watts at exactly ``target_secs`` from an activity curve.

    The activity power-curve object carries parallel ``secs``/``watts`` arrays
    (``values`` as fallback). Returns None when the axis has no bin for the
    target duration so the caller can fall back to the best-efforts endpoint.
    """
    secs = curve.secs or []
    watts: list[float | None] = curve.watts if curve.watts is not None else curve.values
    if not watts:
        return None
    for i, s in enumerate(secs):
        if s == target_secs:
            if i >= len(watts):
                return None
            value = watts[i]
            if value is not None and value > 0:
                return float(value)
            return None
    return None


def _find_ride_settings(settings_list: list[SportSettings]) -> SportSettings | None:
    """Find the sport-settings entry that applies to outdoor rides."""
    for settings in settings_list:
        if "Ride" in (settings.types or []):
            return settings
    return None


async def set_ftp_from_ramp_test(
    activity_id: Annotated[str, "ID of the ramp test activity"],
    dry_run: Annotated[
        bool,
        "When true (default) only report old/proposed FTP without writing; "
        "set false to actually update the Ride sport settings",
    ] = True,
    ctx: Context | None = None,
) -> str:
    """Estimate FTP from a ramp test activity and optionally write it to sport settings.

    Reads the activity's best 1-minute power (from its power curve, falling back
    to the best-efforts endpoint), computes FTP = round(0.75 x best 1-min watts)
    per the standard ramp-test protocol, and compares it to the current Ride FTP.

    By default (dry_run=true) nothing is written — the tool reports old FTP,
    proposed FTP, delta and percent change. With dry_run=false the new FTP is
    written to the Ride sport settings, UNLESS it differs from the current FTP
    by more than 25% (sanity guard) — in that case the numbers are returned and
    a manual update via update_sport_settings is required instead.

    Args:
        activity_id: ID of the ramp test activity
        dry_run: When true (default), report only; when false, write the new FTP

    Returns:
        JSON string with old FTP, proposed FTP, delta, percent change and write status
    """
    assert ctx is not None
    config: ICUConfig = ctx.get_state("config")

    activity_id = activity_id.strip()
    if not activity_id:
        return ResponseBuilder.build_error_response(
            "activity_id must not be empty", error_type="validation_error"
        )

    try:
        async with ICUClient(config) as client:
            # 1) Best 1-minute power: prefer the activity power-curve endpoint,
            # fall back to the best-efforts endpoint.
            best_1min: float | None = None
            source = "activity_power_curve"
            try:
                curve = await client.get_activity_power_curve(activity_id)
                best_1min = _best_watts_at(curve, RAMP_TEST_DURATION_SECS)
            except ICUAPIError as e:
                if e.status_code not in (404, 422):
                    raise
            if best_1min is None:
                source = "best_efforts"
                efforts = await client.get_best_efforts(
                    activity_id, stream="watts", durations=[RAMP_TEST_DURATION_SECS]
                )
                watts_values = [e.average_watts for e in efforts if e.average_watts]
                if watts_values:
                    best_1min = float(max(watts_values))

            if best_1min is None or best_1min <= 0:
                return ResponseBuilder.build_error_response(
                    f"No 1-minute power data found for activity {activity_id}. "
                    "Is this a ride with power data?",
                    error_type="no_data",
                    suggestions=[
                        "Check the activity ID with get_recent_activities",
                        "Ramp test FTP detection needs a power meter or smart trainer recording",
                    ],
                )

            proposed_ftp = round(RAMP_TEST_FACTOR * best_1min)

            # 2) Current Ride FTP from sport settings.
            settings_list = await client.get_sport_settings()
            ride_settings = _find_ride_settings(settings_list)
            if ride_settings is None:
                return ResponseBuilder.build_error_response(
                    "No sport settings entry found for type 'Ride'. "
                    "Create one with create_sport_settings first.",
                    error_type="no_data",
                )

            current_ftp = ride_settings.ftp
            delta_watts = proposed_ftp - current_ftp if current_ftp is not None else None
            percent_change = (
                round((proposed_ftp - current_ftp) / current_ftp * 100, 1) if current_ftp else None
            )
            exceeds_guard = (
                percent_change is not None and abs(percent_change) > MAX_FTP_CHANGE_PERCENT
            )

            data: dict[str, Any] = {
                "activity_id": activity_id,
                "best_1min_watts": round(best_1min),
                "ramp_test_factor": RAMP_TEST_FACTOR,
                "current_ftp": current_ftp,
                "proposed_ftp": proposed_ftp,
                "delta_watts": delta_watts,
                "percent_change": percent_change,
                "sport_settings_id": ride_settings.id,
                "sport_types": ride_settings.types,
                "dry_run": dry_run,
                "written": False,
            }
            analysis: dict[str, Any] = {
                "power_source": source,
                "within_sanity_guard": not exceeds_guard,
            }
            if delta_watts is not None:
                analysis["direction"] = (
                    "increase"
                    if delta_watts > 0
                    else "decrease"
                    if delta_watts < 0
                    else "unchanged"
                )

            if dry_run:
                message = (
                    f"Dry run — nothing written. Proposed FTP {proposed_ftp}W "
                    f"(current: {current_ftp}W). Call with dry_run=false to apply."
                    if current_ftp is not None
                    else f"Dry run — nothing written. Proposed FTP {proposed_ftp}W "
                    "(no current FTP set). Call with dry_run=false to apply."
                )
                if exceeds_guard:
                    message += (
                        f" WARNING: change of {percent_change}% exceeds the "
                        f"{MAX_FTP_CHANGE_PERCENT}% sanity guard — the write would be refused."
                    )
                return ResponseBuilder.build_response(
                    data=data,
                    analysis=analysis,
                    metadata={"message": message},
                    query_type="set_ftp_from_ramp_test",
                )

            if exceeds_guard:
                data["refused"] = True
                data["refusal_reason"] = (
                    f"Proposed FTP {proposed_ftp}W differs from current {current_ftp}W by "
                    f"{percent_change}% — more than the {MAX_FTP_CHANGE_PERCENT}% sanity guard."
                )
                return ResponseBuilder.build_response(
                    data=data,
                    analysis=analysis,
                    metadata={
                        "message": (
                            "FTP NOT written (sanity guard). If the value is really correct, "
                            f"update manually with update_sport_settings(sport_id="
                            f"{ride_settings.id}, ftp={proposed_ftp})."
                        )
                    },
                    query_type="set_ftp_from_ramp_test",
                )

            updated = await client.update_sport_settings(ride_settings.id, {"ftp": proposed_ftp})
            data["written"] = True
            data["confirmed_ftp"] = updated.ftp
            return ResponseBuilder.build_response(
                data=data,
                analysis=analysis,
                metadata={
                    "message": f"FTP updated from {current_ftp}W to {updated.ftp}W "
                    f"(sport settings {ride_settings.id})."
                },
                query_type="set_ftp_from_ramp_test",
            )

    except ICUAPIError as e:
        return ResponseBuilder.build_error_response(e.message, error_type="api_error")
    except Exception as e:
        return ResponseBuilder.build_error_response(
            f"Unexpected error: {str(e)}", error_type="internal_error"
        )
