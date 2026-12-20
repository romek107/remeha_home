"""Test the actions that read and write the clock programs."""

from __future__ import annotations

import copy

import pytest
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
import voluptuous as vol

from custom_components.remeha_home.const import DOMAIN
from custom_components.remeha_home.time_program import (
    MAX_SWITCH_POINTS_PER_DAY,
    build_switch_points,
)

from .conftest import CLIMATE_ZONE_ID, HOT_WATER_ZONE_ID, load_fixture, setup_integration

CLIMATE = "climate.woonkamer"
WATER_HEATER = "water_heater.dhw"


async def call(hass: HomeAssistant, service: str, entity: str, **data):
    """Call an action of the integration and return its response."""
    return await hass.services.async_call(
        DOMAIN,
        service,
        {ATTR_ENTITY_ID: entity, **data},
        blocking=True,
        return_response=True,
    )


async def test_get_schedule_of_other_program(
    hass: HomeAssistant, config_entry, mock_api
) -> None:
    """Any of the three heating programs can be read, not only the active one."""
    await setup_integration(hass, config_entry, mock_api)

    response = await call(hass, "get_schedule", CLIMATE, program=3)

    mock_api.async_get_heating_time_program.assert_awaited_with(CLIMATE_ZONE_ID, 3)
    points = load_fixture("time_program_heating.json")["switchPoints"]
    assert response[CLIMATE] == {
        "program": 3,
        "switch_points": points,
        "schedule": response[CLIMATE]["schedule"],
    }
    assert response[CLIMATE]["schedule"]["monday"][0]["time"] == "06:30"


async def test_get_schedule_defaults_to_active(
    hass: HomeAssistant, config_entry, mock_api
) -> None:
    """Without a program the active one is read."""
    await setup_integration(hass, config_entry, mock_api)

    response = await call(hass, "get_schedule", CLIMATE)

    assert response[CLIMATE]["program"] == 1


async def test_set_schedule_writes_sorted_and_reads_back(
    hass: HomeAssistant, config_entry, mock_api
) -> None:
    """The points are sent sorted, the data is refreshed and the read-back returned."""
    await setup_integration(hass, config_entry, mock_api)
    calls = mock_api.async_get_dashboard.await_count
    points = [
        {"day": 3, "time": "17:15", "activity": 4},
        {"day": 3, "time": "06:30", "activity": 1, "customValue": 21.5},
    ]

    response = await call(
        hass, "set_schedule", CLIMATE, program=3, switch_points=points
    )

    mock_api.async_set_heating_time_program.assert_awaited_once_with(
        CLIMATE_ZONE_ID,
        3,
        [
            {"day": 3, "time": "06:30", "activity": 1, "customValue": 21.5},
            {"day": 3, "time": "17:15", "activity": 4, "customValue": None},
        ],
    )
    assert mock_api.async_get_dashboard.await_count > calls
    mock_api.async_get_heating_time_program.assert_awaited_with(CLIMATE_ZONE_ID, 3)
    assert response[CLIMATE]["program"] == 3


async def test_set_schedule_unchanged_round_trip(
    hass: HomeAssistant, config_entry, mock_api
) -> None:
    """What get_schedule returns can be written back as it is."""
    await setup_integration(hass, config_entry, mock_api)
    points = load_fixture("time_program_heating.json")["switchPoints"]

    await call(hass, "set_schedule", CLIMATE, program=2, switch_points=copy.deepcopy(points))

    sent = mock_api.async_set_heating_time_program.await_args.args[2]
    assert sent == sorted(points, key=lambda p: (p["day"], p["time"]))


async def test_set_schedule_needs_program(
    hass: HomeAssistant, config_entry, mock_api
) -> None:
    """Writing never falls back to the active program silently."""
    await setup_integration(hass, config_entry, mock_api)

    with pytest.raises(vol.Invalid):
        await call(
            hass,
            "set_schedule",
            CLIMATE,
            switch_points=[{"day": 1, "time": "06:00", "activity": 1}],
        )
    mock_api.async_set_heating_time_program.assert_not_awaited()


@pytest.mark.parametrize(
    "point",
    [
        {"day": 7, "time": "06:00", "activity": 1},
        {"day": 1, "time": "24:00", "activity": 1},
        {"day": 1, "time": "6:00", "activity": 1},
        {"day": 1, "time": "06:00", "activity": 6},
        {"day": 1, "time": "06:00", "activity": True},
        {"day": 1, "time": "06:00"},
        {"day": 1, "time": "06:00", "activity": 1, "customValue": 40},
    ],
)
async def test_set_schedule_refuses_invalid_point(
    hass: HomeAssistant, config_entry, mock_api, point
) -> None:
    """Invalid switching points are refused before anything is sent."""
    await setup_integration(hass, config_entry, mock_api)

    with pytest.raises(vol.Invalid):
        await call(hass, "set_schedule", CLIMATE, program=3, switch_points=[point])
    mock_api.async_set_heating_time_program.assert_not_awaited()


def test_build_switch_points_limits() -> None:
    """Duplicate times, too many points per day and an empty program are refused."""
    with pytest.raises(ServiceValidationError):
        build_switch_points([])
    with pytest.raises(ServiceValidationError):
        build_switch_points(
            [
                {"day": 1, "time": "06:00", "activity": 1},
                {"day": 1, "time": "06:00", "activity": 2},
            ]
        )
    many = [
        {"day": 1, "time": f"{hour:02d}:00", "activity": 1}
        for hour in range(MAX_SWITCH_POINTS_PER_DAY + 1)
    ]
    with pytest.raises(ServiceValidationError):
        build_switch_points(many)
    assert len(build_switch_points(many[:-1])) == MAX_SWITCH_POINTS_PER_DAY


async def test_hot_water_schedule_get_and_set(
    hass: HomeAssistant, config_entry, mock_api
) -> None:
    """The hot water program is read and written with comfortActive points."""
    await setup_integration(hass, config_entry, mock_api)
    points = load_fixture("time_program_hot_water.json")["switchPoints"]

    response = await call(hass, "get_hot_water_schedule", WATER_HEATER)
    assert response[WATER_HEATER]["program"] == 1
    assert response[WATER_HEATER]["switch_points"] == points

    await call(
        hass,
        "set_hot_water_schedule",
        WATER_HEATER,
        switch_points=copy.deepcopy(points),
    )
    mock_api.async_set_hot_water_time_program.assert_awaited_once_with(
        HOT_WATER_ZONE_ID, 1, sorted(points, key=lambda p: (p["day"], p["time"]))
    )


async def test_hot_water_schedule_refuses_missing_comfort(
    hass: HomeAssistant, config_entry, mock_api
) -> None:
    """A hot water point needs comfortActive."""
    await setup_integration(hass, config_entry, mock_api)

    with pytest.raises(vol.Invalid):
        await call(
            hass,
            "set_hot_water_schedule",
            WATER_HEATER,
            switch_points=[{"day": 1, "time": "06:00"}],
        )
    mock_api.async_set_hot_water_time_program.assert_not_awaited()
