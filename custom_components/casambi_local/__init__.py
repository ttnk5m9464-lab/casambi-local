"""Isolated Casambi Local integration; no global Bluetooth dependency changes."""
from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryNotReady
from .controller import Controller

PLATFORMS = [Platform.LIGHT, Platform.NUMBER, Platform.SCENE, Platform.BINARY_SENSOR]

async def async_setup_entry(hass, entry):
    controller = Controller(hass, entry)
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
