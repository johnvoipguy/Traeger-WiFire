"""Tests for keeping the device registry in sync with grill data."""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest

ENTITY_PATH = (
    Path(__file__).resolve().parent.parent / "custom_components" / "traeger" / "entity.py"
)


class FakeCoordinator:
    def __init__(self, firmware):
        self.listeners = []
        self.set_firmware(firmware)

    def set_firmware(self, firmware):
        self.data = {"grill": {"settings": {"fw_version": firmware}}}

    def async_add_listener(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def push(self):
        for listener in list(self.listeners):
            listener()


@pytest.fixture
def make_entity(monkeypatch):
    """Load entity.py with lightweight Home Assistant stubs and return an entity factory."""

    def module(name, **attrs):
        result = types.ModuleType(name)
        result.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, result)
        return result

    class CoordinatorEntity:
        def __init__(self, coordinator=None):
            self.coordinator = coordinator

        async def async_added_to_hass(self):
            pass

        def async_on_remove(self, callback):
            pass

    class RestoreEntity:
        pass

    module("homeassistant")
    module("homeassistant.const", UnitOfTemperature=object)
    module("homeassistant.core", callback=lambda func: func)
    helpers = module("homeassistant.helpers")
    registry_module = module(
        "homeassistant.helpers.device_registry", DeviceRegistry=object, DeviceEntry=object
    )
    helpers.device_registry = registry_module
    module("homeassistant.helpers.restore_state", RestoreEntity=RestoreEntity)
    module("homeassistant.helpers.update_coordinator", CoordinatorEntity=CoordinatorEntity)
    module("custom_components").__path__ = []
    module("custom_components.traeger").__path__ = []
    module("custom_components.traeger.const", DOMAIN="traeger")

    spec = importlib.util.spec_from_file_location("custom_components.traeger.entity", ENTITY_PATH)
    entity_module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, entity_module)
    spec.loader.exec_module(entity_module)

    def make(registry, firmware="1.0"):
        registry_module.async_get = Mock(return_value=registry)
        client = Mock()
        client.get_grills.return_value = [
            {
                "thingName": "grill",
                "friendlyName": "Backyard",
                "grillModel": {"make": "Traeger", "name": "Ironwood", "modelNumber": "X1"},
            }
        ]
        entity = entity_module.TraegerBaseEntity(
            client, "grill", "Test", coordinator=FakeCoordinator(firmware)
        )
        entity.hass = Mock()
        entity.platform = types.SimpleNamespace(
            config_entry=types.SimpleNamespace(entry_id="entry-1")
        )
        return entity

    return make


def _device(sw_version="1.0"):
    return types.SimpleNamespace(
        id="device-1",
        name="Backyard",
        manufacturer="Traeger",
        model="Ironwood (X1)",
        sw_version=sw_version,
    )


def _new_registry(device):
    """Registry with the per-config-entry lookup (HA 2026.11 and newer)."""
    return Mock(
        spec=["async_get_device_by_identifier", "async_get_device", "async_update_device"],
        **{"async_get_device_by_identifier.return_value": device},
    )


def test_unchanged_pushes_do_not_touch_the_registry(make_entity):
    registry = _new_registry(_device())
    entity = make_entity(registry)
    asyncio.run(entity.async_added_to_hass())

    for _ in range(5):
        entity.coordinator.push()

    registry.async_get_device_by_identifier.assert_called_once_with(
        ("traeger", "grill"), "entry-1"
    )
    registry.async_get_device.assert_not_called()
    registry.async_update_device.assert_not_called()
    entity.hass.async_create_task.assert_not_called()


def test_firmware_change_updates_the_device_once(make_entity):
    registry = _new_registry(_device())
    entity = make_entity(registry)
    asyncio.run(entity.async_added_to_hass())

    entity.coordinator.set_firmware("2.0")
    entity.coordinator.push()
    entity.coordinator.push()

    registry.async_update_device.assert_called_once_with("device-1", sw_version="2.0")


def test_update_is_retried_until_the_device_exists(make_entity):
    registry = _new_registry(None)
    entity = make_entity(registry, firmware="2.0")
    asyncio.run(entity.async_added_to_hass())
    registry.async_update_device.assert_not_called()

    registry.async_get_device_by_identifier.return_value = _device(sw_version="1.0")
    entity.coordinator.push()

    registry.async_update_device.assert_called_once_with("device-1", sw_version="2.0")


def test_falls_back_to_the_old_lookup_on_older_home_assistant(make_entity):
    registry = Mock(spec=["async_get_device", "async_update_device"])
    registry.async_get_device.return_value = _device(sw_version="0.9")
    entity = make_entity(registry)
    asyncio.run(entity.async_added_to_hass())

    registry.async_get_device.assert_called_once_with(identifiers={("traeger", "grill")})
    registry.async_update_device.assert_called_once_with("device-1", sw_version="1.0")
