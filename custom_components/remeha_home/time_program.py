"""Read and write the clock programs (time programs) of climate and hot water zones.

The services take and return the switching points in the shape of the API: a day
(0 is Sunday), a time HH:MM and, for heating, the activity number 1-5 with an
optional own temperature (customValue), for hot water whether comfort is active.
After a write the program is read back and returned, so the caller can check that
the appliance has exactly what was sent.
"""

from __future__ import annotations

import re
from typing import Any

from aiohttp import ClientError
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_platform
import voluptuous as vol

from .schedule import heating_schedule, hot_water_schedule

SERVICE_GET_SCHEDULE = "get_schedule"
SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_GET_HOT_WATER_SCHEDULE = "get_hot_water_schedule"
SERVICE_SET_HOT_WATER_SCHEDULE = "set_hot_water_schedule"

ATTR_PROGRAM = "program"
ATTR_SWITCH_POINTS = "switch_points"

# The Remeha Home app allows at most six switching points per day.
MAX_SWITCH_POINTS_PER_DAY = 6

TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _time(value: Any) -> str:
    """Accept HH:MM (and HH:MM:SS, as the time selector sends it)."""
    value = str(value)
    if len(value) == 8 and value[5] == ":":
        value = value[:5]
    if not TIME_PATTERN.match(value):
        raise vol.Invalid(f"Invalid time '{value}', expected HH:MM")
    return value


def _strict_int(minimum: int, maximum: int):
    """An integer in a range; booleans and fractions are refused."""

    def validate(value: Any) -> int:
        if isinstance(value, bool):
            raise vol.Invalid("Expected a whole number")
        if isinstance(value, float) and not value.is_integer():
            raise vol.Invalid("Expected a whole number")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise vol.Invalid("Expected a whole number") from exc
        if not minimum <= number <= maximum:
            raise vol.Invalid(f"Expected a number from {minimum} to {maximum}")
        return number

    return validate


HEATING_SWITCH_POINT_SCHEMA = vol.Schema(
    {
        vol.Required("day"): _strict_int(0, 6),
        vol.Required("time"): _time,
        vol.Required("activity"): _strict_int(1, 5),
        vol.Optional("customValue", default=None): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=5, max=30))
        ),
    }
)

HOT_WATER_SWITCH_POINT_SCHEMA = vol.Schema(
    {
        vol.Required("day"): _strict_int(0, 6),
        vol.Required("time"): _time,
        vol.Required("comfortActive"): cv.boolean,
    }
)


def build_switch_points(points: list[dict]) -> list[dict]:
    """Return the switching points sorted by day and time, checked as a whole.

    Every day may have at most MAX_SWITCH_POINTS_PER_DAY points and no two
    points of a day may have the same time. An empty program is refused: the
    appliance would have nothing to follow.
    """
    if not points:
        raise ServiceValidationError("A clock program needs at least one switching point")
    per_day: dict[int, set[str]] = {}
    for point in points:
        times = per_day.setdefault(point["day"], set())
        if point["time"] in times:
            raise ServiceValidationError(
                f"Day {point['day']} has two switching points at {point['time']}"
            )
        times.add(point["time"])
        if len(times) > MAX_SWITCH_POINTS_PER_DAY:
            raise ServiceValidationError(
                f"Day {point['day']} has more than {MAX_SWITCH_POINTS_PER_DAY} switching points"
            )
    return sorted((dict(point) for point in points), key=lambda p: (p["day"], p["time"]))


def _program(value: Any, active: Any) -> int:
    """Return the requested program, or the active one when none is given."""
    if value is not None:
        return value
    if isinstance(active, int) and not isinstance(active, bool) and 1 <= active <= 3:
        return active
    raise ServiceValidationError("No program given and no active clock program known")


async def _request(call):
    """Run an API call, turning connection errors into a Home Assistant error."""
    try:
        return await call
    except (ClientError, TimeoutError) as exc:
        raise HomeAssistantError(f"Remeha Home did not answer: {exc}") from exc


def async_register_heating_schedule_services() -> None:
    """Register get_schedule and set_schedule on the climate platform."""
    platform = entity_platform.async_get_current_platform()

    async def get_schedule(entity, call):
        program = _program(
            call.data.get(ATTR_PROGRAM),
            (entity.coordinator.get_by_id(entity.climate_zone_id) or {}).get(
                "activeHeatingClimateTimeProgramNumber"
            ),
        )
        data = await _request(
            entity.api.async_get_heating_time_program(entity.climate_zone_id, program)
        )
        return {
            ATTR_PROGRAM: program,
            ATTR_SWITCH_POINTS: data.get("switchPoints") or [],
            "schedule": heating_schedule(
                data, entity.coordinator.get_activities(entity.climate_zone_id)
            ),
        }

    async def set_schedule(entity, call):
        program = call.data[ATTR_PROGRAM]
        points = build_switch_points(call.data[ATTR_SWITCH_POINTS])
        await _request(
            entity.api.async_set_heating_time_program(
                entity.climate_zone_id, program, points
            )
        )
        entity.coordinator.time_program_last_update.pop(entity.climate_zone_id, None)
        await entity.coordinator.async_request_refresh()
        data = await _request(
            entity.api.async_get_heating_time_program(entity.climate_zone_id, program)
        )
        return {ATTR_PROGRAM: program, ATTR_SWITCH_POINTS: data.get("switchPoints") or []}

    platform.async_register_entity_service(
        SERVICE_GET_SCHEDULE,
        {vol.Optional(ATTR_PROGRAM): _strict_int(1, 3)},
        get_schedule,
        supports_response=SupportsResponse.ONLY,
    )
    platform.async_register_entity_service(
        SERVICE_SET_SCHEDULE,
        {
            vol.Required(ATTR_PROGRAM): _strict_int(1, 3),
            vol.Required(ATTR_SWITCH_POINTS): vol.All(
                cv.ensure_list, [HEATING_SWITCH_POINT_SCHEMA]
            ),
        },
        set_schedule,
        supports_response=SupportsResponse.OPTIONAL,
    )


def async_register_hot_water_schedule_services() -> None:
    """Register get/set_hot_water_schedule on the water heater platform."""
    platform = entity_platform.async_get_current_platform()

    def active(entity) -> Any:
        return (entity.coordinator.get_by_id(entity.hot_water_zone_id) or {}).get(
            "activeDwhTimeProgramNumber"
        )

    async def get_schedule(entity, call):
        program = _program(call.data.get(ATTR_PROGRAM), active(entity))
        data = await _request(
            entity.api.async_get_hot_water_time_program(entity.hot_water_zone_id, program)
        )
        return {
            ATTR_PROGRAM: program,
            ATTR_SWITCH_POINTS: data.get("switchPoints") or [],
            "schedule": hot_water_schedule(
                data, entity.coordinator.get_by_id(entity.hot_water_zone_id) or {}
            ),
        }

    async def set_schedule(entity, call):
        program = _program(call.data.get(ATTR_PROGRAM), active(entity))
        points = build_switch_points(call.data[ATTR_SWITCH_POINTS])
        await _request(
            entity.api.async_set_hot_water_time_program(
                entity.hot_water_zone_id, program, points
            )
        )
        entity.coordinator.time_program_last_update.pop(entity.hot_water_zone_id, None)
        await entity.coordinator.async_request_refresh()
        data = await _request(
            entity.api.async_get_hot_water_time_program(entity.hot_water_zone_id, program)
        )
        return {ATTR_PROGRAM: program, ATTR_SWITCH_POINTS: data.get("switchPoints") or []}

    platform.async_register_entity_service(
        SERVICE_GET_HOT_WATER_SCHEDULE,
        {vol.Optional(ATTR_PROGRAM): _strict_int(1, 3)},
        get_schedule,
        supports_response=SupportsResponse.ONLY,
    )
    platform.async_register_entity_service(
        SERVICE_SET_HOT_WATER_SCHEDULE,
        {
            vol.Optional(ATTR_PROGRAM): _strict_int(1, 3),
            vol.Required(ATTR_SWITCH_POINTS): vol.All(
                cv.ensure_list, [HOT_WATER_SWITCH_POINT_SCHEMA]
            ),
        },
        set_schedule,
        supports_response=SupportsResponse.OPTIONAL,
    )
