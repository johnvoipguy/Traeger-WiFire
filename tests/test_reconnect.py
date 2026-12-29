"""Regression tests for startup discovery and MQTT recovery."""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parent.parent / "custom_components" / "traeger"


@pytest.fixture
def modules(monkeypatch):
    """Load the integration with lightweight Home Assistant stubs."""
    def module(name, **attrs):
        result = types.ModuleType(name)
        result.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, result)
        return result

    class ClientError(Exception):
        pass

    class MqttError(Exception):
        pass

    class ConfigEntryNotReady(Exception):
        pass

    module("aiohttp", ClientError=ClientError, ClientResponseError=ClientError)
    module("aiomqtt", Client=object, MqttError=MqttError)
    module("async_timeout")
    module("homeassistant")
    module("homeassistant.const", UnitOfTemperature=object, EVENT_HOMEASSISTANT_STARTED="started",
           Platform=types.SimpleNamespace(BUTTON=0, CLIMATE=1, NUMBER=2, SELECT=3, SENSOR=4, SWITCH=5))
    module("homeassistant.core", HomeAssistant=object)
    module("homeassistant.config_entries", ConfigEntry=object)
    module("homeassistant.exceptions", ConfigEntryNotReady=ConfigEntryNotReady)
    module("homeassistant.helpers")
    module("homeassistant.helpers.event", async_track_time_interval=Mock())
    module("homeassistant.helpers.aiohttp_client", async_get_clientsession=Mock())
    module("homeassistant.util")
    module("homeassistant.util.ssl", get_default_context=Mock())
    module("custom_components").__path__ = []
    module("custom_components.traeger").__path__ = []
    module("custom_components.traeger.const", DOMAIN="traeger")
    module("custom_components.traeger.coordinator", TraegerCoordinator=Mock())

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        result = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, result)
        spec.loader.exec_module(result)
        return result

    client = load("custom_components.traeger.traeger", ROOT / "traeger.py")
    integration = load("custom_components.traeger", ROOT / "__init__.py")
    return types.SimpleNamespace(
        client=client, integration=integration, ClientError=ClientError,
        MqttError=MqttError, ConfigEntryNotReady=ConfigEntryNotReady,
    )


def test_setup_retries_failed_discovery_before_forwarding_platforms(modules):
    async def run():
        client = Mock()
        client.update_grills = AsyncMock(side_effect=modules.ClientError("offline"))
        modules.integration.TraegerClient = Mock(return_value=client)
        hass = types.SimpleNamespace(data={}, config_entries=types.SimpleNamespace(
            async_forward_entry_setups=AsyncMock()
        ))
        entry = types.SimpleNamespace(data={"username": "u", "password": "p"}, entry_id="test")
        with pytest.raises(modules.ConfigEntryNotReady):
            await modules.integration.async_setup_entry(hass, entry)
        assert not hass.data
        hass.config_entries.async_forward_entry_setups.assert_not_awaited()

    asyncio.run(run())


def test_start_retries_discovery_and_connects_after_failure(modules):
    async def run():
        hass = types.SimpleNamespace(loop=Mock())
        client = modules.client.traeger("u", "p", hass, None)

        attempts = 0

        async def discover():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise modules.ClientError("offline")
            client.grills = [{"thingName": "grill"}]

        client.update_grills = AsyncMock(side_effect=discover)
        client.update_state = AsyncMock()
        client.connect_mqtt = AsyncMock()
        await client.start()
        assert not client._startup_complete
        assert hass.loop.call_later.call_count == 1
        client.connect_mqtt.assert_not_awaited()
        await client.main()
        assert client._startup_complete
        assert client.update_grills.await_count == 2
        client.update_state.assert_awaited_once_with("grill")
        client.connect_mqtt.assert_awaited_once()

    asyncio.run(run())


def test_failed_subscription_closes_mqtt_connection(modules, monkeypatch):
    async def run():
        class Timeout:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

        mqtt = types.SimpleNamespace(
            __aenter__=AsyncMock(), __aexit__=AsyncMock(),
            subscribe=AsyncMock(side_effect=modules.MqttError("offline")),
        )

        class MQTT:
            async def __aenter__(self):
                return await mqtt.__aenter__()

            async def __aexit__(self, *args):
                return await mqtt.__aexit__(*args)

            async def subscribe(self, *args, **kwargs):
                return await mqtt.subscribe(*args, **kwargs)

        monkeypatch.setattr(modules.client.async_timeout, "timeout", lambda _: Timeout(), raising=False)
        monkeypatch.setattr(modules.client, "MQTTClient", lambda **kwargs: MQTT())
        client = modules.client.traeger("u", "p", types.SimpleNamespace(loop=Mock()), None)
        client.grills = [{"thingName": "grill"}]
        client.mqtt_url = "wss://example.test/mqtt?signature=redacted"
        client.refresh_mqtt_url = AsyncMock()
        with pytest.raises(modules.MqttError):
            await client.connect_mqtt()
        mqtt.__aexit__.assert_awaited_once()
        assert client.mqtt_client is None
        assert not client._mqtt_connected

    asyncio.run(run())


def test_reconnect_retries_after_mqtt_failure(modules):
    async def run():
        hass = types.SimpleNamespace(loop=Mock())
        client = modules.client.traeger("u", "p", hass, None)
        client._startup_complete = True
        client.connect_mqtt = AsyncMock(side_effect=[modules.MqttError("offline"), None])
        await client.main()
        await client.main()
        assert client.connect_mqtt.await_count == 2
        assert hass.loop.call_later.call_count == 2

    asyncio.run(run())


def test_unload_cancels_pending_start_without_rescheduling(modules):
    async def run():
        hass = types.SimpleNamespace(loop=Mock())
        client = modules.client.traeger("u", "p", hass, None)
        started = asyncio.Event()

        async def wait_for_discovery():
            started.set()
            await asyncio.Event().wait()

        client.update_grills = wait_for_discovery
        task = asyncio.create_task(client.start())
        await started.wait()
        await client.kill()
        assert task.cancelled()
        hass.loop.call_later.assert_not_called()

    asyncio.run(run())


def test_start_queued_before_unload_does_not_restart_client(modules):
    async def run():
        hass = types.SimpleNamespace(loop=Mock())
        client = modules.client.traeger("u", "p", hass, None)
        client.update_grills = AsyncMock()
        await client.kill()
        await client.start()
        client.update_grills.assert_not_awaited()
        hass.loop.call_later.assert_not_called()

    asyncio.run(run())
