"""Regression tests for startup discovery and MQTT recovery."""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parent.parent / "custom_components" / "traeger"


class FakeBus:
    """One-shot event bus that, like HA, objects to removing a listener that already fired."""

    def __init__(self):
        self.listeners = []
        self.errors = []

    def async_listen_once(self, event, callback):
        self.listeners.append(callback)

        def remove():
            if callback in self.listeners:
                self.listeners.remove(callback)
            else:
                self.errors.append("Unable to remove unknown job listener")

        return remove

    async def fire(self):
        while self.listeners:
            await self.listeners.pop(0)(None)


def _async_at_start(hass, callback):
    """Mirror homeassistant.helpers.start.async_at_start."""
    if hass.is_running:
        hass.async_create_task(callback(hass))
        return lambda: None
    unsub = None

    async def fired(_event):
        nonlocal unsub
        unsub = None
        await callback(hass)

    unsub = hass.bus.async_listen_once("start", fired)

    def cancel():
        if unsub:
            unsub()

    return cancel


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
    module("homeassistant.helpers.start", async_at_start=_async_at_start)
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


def _client_with_signed_urls(modules, monkeypatch, connect_results):
    """Client whose API hands out numbered, long-lived signed URLs; records the URLs used."""

    class Timeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    used = []
    results = iter(connect_results)

    class MQTT:
        def __init__(self, **kwargs):
            used.append(kwargs["websocket_path"])

        async def __aenter__(self):
            if (error := next(results)) is not None:
                raise error
            return self

        async def __aexit__(self, *args):
            return None

        async def subscribe(self, *args, **kwargs):
            return None

        @property
        def messages(self):
            async def dropped():
                raise modules.MqttError("Disconnected during message iteration")
                yield

            return dropped()

    monkeypatch.setattr(modules.client.async_timeout, "timeout", lambda _: Timeout(), raising=False)
    monkeypatch.setattr(modules.client, "MQTTClient", MQTT)
    hass = types.SimpleNamespace(loop=Mock(), async_create_task=asyncio.ensure_future)
    client = modules.client.traeger("u", "p", hass, None)
    client._startup_complete = True
    client.refresh_token = AsyncMock()
    urls = iter(range(1, 10))

    async def api(*args, **kwargs):
        return {
            "expirationSeconds": 3600,
            "signedUrl": f"wss://example.test/mqtt?signature={next(urls)}",
        }

    client.api_wrapper = api
    return client, used


def test_failed_connect_requests_new_signed_url(modules, monkeypatch):
    async def run():
        client, used = _client_with_signed_urls(
            modules, monkeypatch, [modules.MqttError("connection not upgraded"), None]
        )
        await client.main()
        await client.main()
        assert used == ["/mqtt?signature=1", "/mqtt?signature=2"]
        await client.message_task

    asyncio.run(run())


def test_dropped_connection_requests_new_signed_url(modules, monkeypatch):
    async def run():
        client, used = _client_with_signed_urls(modules, monkeypatch, [None, None])
        await client.main()
        await client.message_task
        assert not client._mqtt_connected
        await client.main()
        assert used == ["/mqtt?signature=1", "/mqtt?signature=2"]
        await client.message_task

    asyncio.run(run())


def _entry_setup(modules, *, is_running):
    """Return hass, entry, client and task names for a config entry with one grill."""
    client = Mock()
    client.update_grills = AsyncMock()
    client.get_grills = Mock(return_value=[{"thingName": "grill"}])
    client.start = AsyncMock()
    client.kill = AsyncMock()
    modules.integration.TraegerClient = Mock(return_value=client)
    modules.integration.TraegerCoordinator = Mock(
        return_value=types.SimpleNamespace(async_config_entry_first_refresh=AsyncMock())
    )
    task_names = []

    def create_background_task(coro, name, eager_start=False):
        task_names.append(name)
        return asyncio.ensure_future(coro)

    hass = types.SimpleNamespace(
        data={}, bus=FakeBus(), is_running=is_running,
        async_create_task=asyncio.ensure_future,
        async_create_background_task=create_background_task,
        config_entries=types.SimpleNamespace(
            async_forward_entry_setups=AsyncMock(),
            async_unload_platforms=AsyncMock(return_value=True),
        ),
    )
    on_unload = []
    entry = types.SimpleNamespace(
        data={"username": "u", "password": "p"}, entry_id="test",
        async_on_unload=on_unload.append,
    )

    async def unload():
        assert await modules.integration.async_unload_entry(hass, entry)
        for callback in on_unload:
            callback()

    return hass, entry, client, task_names, unload


async def _settle():
    for _ in range(3):
        await asyncio.sleep(0)


def test_setup_starts_client_immediately_when_running(modules):
    async def run():
        hass, entry, client, task_names, unload = _entry_setup(modules, is_running=True)
        assert await modules.integration.async_setup_entry(hass, entry)
        await _settle()
        client.start.assert_awaited_once()
        assert task_names == ["traeger_client_start"]
        assert not hass.bus.listeners
        await unload()
        assert not hass.bus.errors

    asyncio.run(run())


def test_unload_after_startup_does_not_remove_fired_listener(modules):
    async def run():
        hass, entry, client, _, unload = _entry_setup(modules, is_running=False)
        assert await modules.integration.async_setup_entry(hass, entry)
        await _settle()
        client.start.assert_not_awaited()
        await hass.bus.fire()
        await _settle()
        client.start.assert_awaited_once()
        await unload()
        assert hass.bus.errors == []
        client.kill.assert_awaited_once()
        assert not hass.data["traeger"]

    asyncio.run(run())


def test_unload_before_startup_cancels_client_start(modules):
    async def run():
        hass, entry, client, _, unload = _entry_setup(modules, is_running=False)
        assert await modules.integration.async_setup_entry(hass, entry)
        await unload()
        assert not hass.bus.listeners
        await hass.bus.fire()
        await _settle()
        client.start.assert_not_awaited()
        assert hass.bus.errors == []

    asyncio.run(run())
