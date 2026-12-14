"""Button platform for Traeger."""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import TraegerCoordinator
from .entity import TraegerBaseEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    """Set up button entities."""
    data = hass.data[DOMAIN][entry.entry_id]
    client = data["client"]
    coordinator: TraegerCoordinator | None = data.get("coordinator")

    entities = [
        TraegerClearTimerButton(client, grill["thingName"], coordinator)
        for grill in client.get_grills()
    ]
    if entities:
        async_add_entities(entities)


class TraegerClearTimerButton(TraegerBaseEntity, ButtonEntity):
    """Clears the grill's cook timer (command 13)."""

    def __init__(self, client, grill_id: str, coordinator: TraegerCoordinator | None = None) -> None:
        super().__init__(client, grill_id, name="Clear Cook Timer", coordinator=coordinator)
        self._attr_unique_id = f"{grill_id}_clear_cook_timer"
        self.entity_id = f"button.{slugify(grill_id)}_clear_cook_timer"
        self._attr_icon = "mdi:timer-off-outline"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.coordinator:
            self.async_on_remove(self.coordinator.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        state = self.grill_state or {}
        return bool((state.get("status") or {}).get("connected", False))

    async def async_press(self) -> None:
        _LOGGER.debug(f"Clearing cook timer for {self.grill_id}")
        await self.client.clear_timer(self.grill_id)
        if self.coordinator:
            await self.coordinator.async_request_refresh()
