"""Tests for Traeger pellet level capability behavior."""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SENSOR_PATH = PROJECT_ROOT / "custom_components" / "traeger" / "sensor.py"


def _load_traeger_sensor_class():
    """Load TraegerSensor with minimal module stubs for unit testing."""

    # Stub Home Assistant modules used by sensor.py.
    ha = types.ModuleType("homeassistant")
    sys.modules["homeassistant"] = ha

    components = types.ModuleType("homeassistant.components")
    sys.modules["homeassistant.components"] = components
    sensor_module = types.ModuleType("homeassistant.components.sensor")

    class SensorEntity:
        pass

    class SensorDeviceClass:
        DURATION = "duration"
        TEMPERATURE = "temperature"
        TIMESTAMP = "timestamp"

    class SensorStateClass:
        MEASUREMENT = "measurement"

    sensor_module.SensorEntity = SensorEntity
    sensor_module.SensorDeviceClass = SensorDeviceClass
    sensor_module.SensorStateClass = SensorStateClass
    sys.modules["homeassistant.components.sensor"] = sensor_module

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object
    sys.modules["homeassistant.config_entries"] = config_entries

    const = types.ModuleType("homeassistant.const")
    const.SIGNAL_STRENGTH_DECIBELS = "dBm"

    class UnitOfTemperature:
        FAHRENHEIT = "°F"

    class UnitOfTime:
        SECONDS = "s"

    const.UnitOfTemperature = UnitOfTemperature
    const.UnitOfTime = UnitOfTime
    sys.modules["homeassistant.const"] = const

    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    sys.modules["homeassistant.core"] = core

    helpers_entity = types.ModuleType("homeassistant.helpers.entity")

    class EntityCategory:
        DIAGNOSTIC = "diagnostic"

    helpers_entity.EntityCategory = EntityCategory
    sys.modules["homeassistant.helpers.entity"] = helpers_entity

    util = types.ModuleType("homeassistant.util")
    util.slugify = lambda value: str(value).lower().replace(" ", "_")
    sys.modules["homeassistant.util"] = util

    util_dt = types.ModuleType("homeassistant.util.dt")
    util.dt = util_dt
    sys.modules["homeassistant.util.dt"] = util_dt

    # Stub package and local modules used by relative imports.
    custom_components = types.ModuleType("custom_components")
    custom_components.__path__ = []
    sys.modules["custom_components"] = custom_components

    traeger_pkg = types.ModuleType("custom_components.traeger")
    traeger_pkg.__path__ = []
    sys.modules["custom_components.traeger"] = traeger_pkg

    local_const = types.ModuleType("custom_components.traeger.const")
    local_const.DOMAIN = "traeger"
    local_const.GRILL_MODE_COOL_DOWN = 1
    local_const.GRILL_MODE_CUSTOM_COOK = 2
    local_const.GRILL_MODE_IDLE = 3
    local_const.GRILL_MODE_IGNITING = 4
    local_const.GRILL_MODE_MANUAL_COOK = 5
    local_const.GRILL_MODE_OFFLINE = 6
    local_const.GRILL_MODE_PREHEATING = 7
    local_const.GRILL_MODE_SHUTDOWN = 8
    local_const.GRILL_MODE_SLEEPING = 9
    sys.modules["custom_components.traeger.const"] = local_const

    local_coordinator = types.ModuleType("custom_components.traeger.coordinator")

    class TraegerCoordinator:
        pass

    local_coordinator.TraegerCoordinator = TraegerCoordinator
    sys.modules["custom_components.traeger.coordinator"] = local_coordinator

    local_entity = types.ModuleType("custom_components.traeger.entity")

    class TraegerBaseEntity:
        def __init__(self, client, grill_id, name=None, *, coordinator=None):
            self.client = client
            self.grill_id = grill_id
            self.coordinator = coordinator
            self._attr_name = name

    local_entity.TraegerBaseEntity = TraegerBaseEntity
    sys.modules["custom_components.traeger.entity"] = local_entity

    local_monitor = types.ModuleType("custom_components.traeger.monitor")

    class TraegerGrillMonitor:
        pass

    local_monitor.TraegerGrillMonitor = TraegerGrillMonitor
    sys.modules["custom_components.traeger.monitor"] = local_monitor

    # Ensure a fresh module import each time.
    sys.modules.pop("custom_components.traeger.sensor", None)

    spec = importlib.util.spec_from_file_location("custom_components.traeger.sensor", SENSOR_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["custom_components.traeger.sensor"] = module
    spec.loader.exec_module(module)
    return module.TraegerSensor


class _DummyCoordinator:
    def __init__(self, state):
        self.data = {"grill-1": state}


class _DummyClient:
    pass


def _make_pellet_sensor(state: dict):
    sensor_cls = _load_traeger_sensor_class()
    return sensor_cls(
        _DummyCoordinator(state),
        _DummyClient(),
        "grill-1",
        "Pellet Level",
        "pellet_level",
        "%",
    )


def _make_sensor(state: dict, name: str, key: str, unit: str | None = None):
    sensor_cls = _load_traeger_sensor_class()
    return sensor_cls(_DummyCoordinator(state), _DummyClient(), "grill-1", name, key, unit)


def test_pellet_level_unavailable_without_pellet_sensor():
    sensor = _make_pellet_sensor(
        {
            "status": {"connected": True, "pellet_level": 40},
            "features": {"pellet_sensor_connected": 0},
        }
    )

    assert sensor.available is False
    assert sensor.native_value is None


def test_pellet_level_reports_value_when_sensor_connected():
    sensor = _make_pellet_sensor(
        {
            "status": {"connected": True, "pellet_level": 62},
            "features": {"pellet_sensor_connected": 1},
        }
    )

    assert sensor.available is True
    assert sensor.native_value == 62


def test_pellet_level_unavailable_when_grill_disconnected():
    sensor = _make_pellet_sensor(
        {
            "status": {"connected": False, "pellet_level": 70},
            "features": {"pellet_sensor_connected": 1},
        }
    )

    assert sensor.available is False


def test_runtime_text_sensors_return_compact_strings():
    state = {
        "status": {"connected": True},
        "usage": {"auger": 310, "fan": 3750, "hotrod": 59, "runtime": 7322},
    }

    assert _make_sensor(state, "Auger Runtime Text", "auger_runtime_text").native_value == "5:10"
    assert _make_sensor(state, "Fan Runtime Text", "fan_runtime_text").native_value == "1:02:30"
    assert _make_sensor(state, "Hotrod Runtime Text", "hotrod_runtime_text").native_value == "0:59"
    assert _make_sensor(state, "Runtime Text", "runtime_text").native_value == "2:02:02"


def test_runtime_text_sensors_return_none_when_usage_missing():
    state = {"status": {"connected": True}, "usage": {"auger": None}}

    assert _make_sensor(state, "Auger Runtime Text", "auger_runtime_text").native_value is None


def _make_extra_sensor(state: dict, name: str, key: str):
    _load_traeger_sensor_class()
    sensor_cls = sys.modules["custom_components.traeger.sensor"].TraegerExtraSensor
    return sensor_cls(_DummyCoordinator(state), _DummyClient(), "grill-1", name, key)


def _job(job_id: str, status: str, timestamp: int) -> dict:
    return {
        "jobId": job_id,
        "currentStatus": {"status": status, "timestamp": timestamp},
        "isInProgress": status == "IN_PROGRESS",
        "isFinished": status != "IN_PROGRESS",
    }


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ({}, None),
        ({"errors": None}, None),
        ({"errors": 0}, "none"),
        ({"errors": "0"}, "none"),
        ({"errors": ""}, "none"),
        ({"errors": []}, "none"),
        ({"errors": {}}, "none"),
        ({"errors": {"overheat": 0}}, "none"),
        ({"errors": 4}, "4"),
        ({"errors": ["overheat", "lowtemp"]}, "overheat, lowtemp"),
        ({"errors": {"overheat": 1, "lowtemp": 0}}, "overheat"),
    ],
)
def test_active_error_separates_missing_data_from_no_errors(status, expected):
    sensor = _make_extra_sensor({"status": {"connected": True, **status}}, "Active Error", "active_error")

    assert sensor.available is True
    assert sensor.native_value == expected
    assert sensor.extra_state_attributes == {"raw": status.get("errors")}


def test_active_error_unavailable_when_grill_disconnected():
    sensor = _make_extra_sensor(
        {"status": {"connected": False, "errors": 0}}, "Active Error", "active_error"
    )

    assert sensor.available is False


FIRMWARE_JOB = _job("FWR-2106-020102", "SUCCEEDED", 1_700_000_000)


@pytest.mark.parametrize(
    ("state", "expected", "job_id"),
    [
        ({}, None, None),
        ({"jobs": None}, None, None),
        ({"jobs": []}, "none", None),
        ({"jobs": [FIRMWARE_JOB]}, "succeeded", "FWR-2106-020102"),
        ({"jobs": [_job("link-1", "QUEUED", 1_700_000_500)]}, "queued", "link-1"),
        (
            {"jobs": [_job("link-1", "IN_PROGRESS", 1_700_000_500), FIRMWARE_JOB]},
            "in_progress",
            "link-1",
        ),
        (
            {"jobs": [_job("link-1", "REJECTED", 1_600_000_000), FIRMWARE_JOB]},
            "succeeded",
            "FWR-2106-020102",
        ),
        ({"jobs": [{"jobId": "link-1"}]}, None, "link-1"),
    ],
)
def test_latest_job_status_reports_newest_job_of_any_type(state, expected, job_id):
    sensor = _make_extra_sensor(
        {"status": {"connected": True}, **state}, "Latest Job Status", "latest_job_status"
    )

    assert sensor.native_value == expected
    assert sensor.extra_state_attributes.get("job_id") == job_id


def test_latest_job_status_attributes():
    sensor = _make_extra_sensor(
        {"jobs": [FIRMWARE_JOB, _job("link-1", "IN_PROGRESS", 1_700_000_500)]},
        "Latest Job Status",
        "latest_job_status",
    )

    assert sensor.extra_state_attributes == {
        "job_id": "link-1",
        "updated": "2023-11-14T22:21:40+00:00",
        "in_progress": True,
        "finished": False,
        "job_count": 2,
    }


def test_config_last_connected_and_cook_report_normal_values():
    state = {
        "status": {"connected": True, "cook_id": "cook-1"},
        "settings": {"config_version": "06.010"},
        "details": {"lastConnectedOn": 1_700_000_000},
    }

    assert _make_extra_sensor(state, "Config Version", "config_version").native_value == "06.010"
    assert _make_extra_sensor(state, "Current Cook", "cook_id").native_value == "cook-1"
    assert _make_extra_sensor(
        state, "Last Connected", "last_connected"
    ).native_value == datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)
