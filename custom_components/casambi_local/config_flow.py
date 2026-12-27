"""Explicit one-time cloud-assisted discovery; local operation thereafter."""
import asyncio
import logging
import re
import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigFlow
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD
from .const import DOMAIN, SERVICE_UUID, MANUFACTURER_ID, CONNECT_TIMEOUT
from .controller import new_client
from .vendor.errors import AuthenticationError

_LOGGER = logging.getLogger(__name__)
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def candidates(hass):
    result = {}
    for info in bluetooth.async_discovered_service_info(hass, connectable=True):
        if SERVICE_UUID in info.service_uuids and MANUFACTURER_ID in info.manufacturer_data and re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", info.address):
            result[info.address.upper()] = f"{info.name or 'Casambi netwerk'} ({info.address})"
    return result


class CasambiLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        # Avoid two controllers competing for the same Casambi mesh.
        if any(not entry.disabled_by for entry in self.hass.config_entries.async_entries("casambi_bt")):
            return self.async_abort(reason="old_integration")
        found = candidates(self.hass)
        if not found:
            return self.async_abort(reason="not_found")
        errors = {}
        if user_input:
            address = user_input[CONF_ADDRESS]
            if address not in found:
                errors["base"] = "cannot_connect"
            elif any(entry.data.get(CONF_ADDRESS)==address for entry in self._async_current_entries()):
                return self.async_abort(reason="already_configured")
            else:
                device = bluetooth.async_ble_device_from_address(self.hass,address,connectable=True)
                if device is None:
                    errors["base"] = "cannot_connect"
                else:
                    client=new_client(self.hass)
                    result=None
                    try:
                        async with asyncio.timeout(CONNECT_TIMEOUT):
                            await client.connect(device,user_input[CONF_PASSWORD],forceOffline=False)
                            if not client.connected or not client.units or not client.networkId:
                                raise RuntimeError("Network not verified")
                            result=(str(client.networkId),client.networkName)
                    except AuthenticationError:
                        errors["base"]="invalid_auth"
                    except Exception as err:
                        _LOGGER.warning("Casambi setup failed: stage=%s error_type=%s",client.stage,type(err).__name__)
                        errors["base"]="cannot_connect"
                    finally:
                        try:
                            async with asyncio.timeout(15): await client.disconnect()
                        except Exception:
                            result=None
                            errors["base"]="cannot_connect"
                    if result:
                        await self.async_set_unique_id(result[0]); self._abort_if_unique_id_configured()
                        return self.async_create_entry(title=result[1],data={CONF_ADDRESS:address,"network_id":result[0]})
        return self.async_show_form(step_id="user",data_schema=vol.Schema({vol.Required(CONF_ADDRESS):vol.In(found),vol.Required(CONF_PASSWORD):PASSWORD}),errors=errors)
