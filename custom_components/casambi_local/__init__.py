"""Isolated Casambi Local integration; no global Bluetooth dependency changes."""
from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryNotReady
from .const import DOMAIN
from .controller import Controller, FixtureRecovery

PLATFORMS = [Platform.LIGHT, Platform.NUMBER, Platform.SCENE, Platform.BINARY_SENSOR]

async def async_setup_entry(hass, entry):
    # Keep recovery budgets across a config-entry reload, not merely across
    # BLE sessions. A permanently powered-off lamp cannot cause a reload loop.
    recovery = hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, FixtureRecovery())
    controller = Controller(hass, entry, recovery=recovery)
    try:
        await controller.connect()
    except Exception as err:
        await controller.close()
        raise ConfigEntryNotReady(f"Casambi unavailable ({type(err).__name__})") from None
    entry.runtime_data = controller
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        controller.start()
    except BaseException:
        await controller.close()
        raise
    return True

async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.close()
    return True

async def async_remove_entry(hass, entry):
    if DOMAIN in hass.data:
        hass.data[DOMAIN].pop(entry.entry_id, None)
