"""Actual reported lamp state; no fabricated brightness or colour values."""
from homeassistant.components.light import LightEntity, ColorMode, ATTR_BRIGHTNESS, ATTR_COLOR_TEMP_KELVIN
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.exceptions import HomeAssistantError
from .const import DOMAIN
from .vendor import UnitControlType as Control


def supports(unit, control):
    c=unit.unitType.get_control(control)
    return c is not None and not c.readonly


def temperature(unit):
    c=unit.unitType.get_control(Control.TEMPERATURE)
    return c if c and not c.readonly and c.min and c.max and 1000 <= c.min < c.max <= 12750 else None


def lamp(unit):
    return bool(supports(unit, Control.DIMMER) or supports(unit, Control.ONOFF) or temperature(unit))

async def async_setup_entry(hass, entry, async_add_entities):
    c=entry.runtime_data
    async_add_entities([CasambiLight(c,u) for u in c.units.values() if lamp(u)])

class CasambiLight(LightEntity):
    _attr_should_poll=False
    _attr_has_entity_name=True
    _attr_name=None
    def __init__(self,c,u):
        self.c=c;self.uid=u.uuid
        c.fixture_recovery.watched.add(self.uid)
        self._attr_unique_id=f"{c.network_id}:{u.uuid}:light"
        self._attr_device_info=DeviceInfo(identifiers={(DOMAIN,self._attr_unique_id.rsplit(":",1)[0])},name=u.name,manufacturer=u.unitType.manufacturer,model=u.unitType.model)
        tc=temperature(u)
        if tc:
            self._attr_supported_color_modes={ColorMode.COLOR_TEMP}
            self._attr_color_mode=ColorMode.COLOR_TEMP
            self._attr_min_color_temp_kelvin=tc.min;self._attr_max_color_temp_kelvin=tc.max
        elif supports(u,Control.DIMMER):
            self._attr_supported_color_modes={ColorMode.BRIGHTNESS};self._attr_color_mode=ColorMode.BRIGHTNESS
        else:
            self._attr_supported_color_modes={ColorMode.ONOFF};self._attr_color_mode=ColorMode.ONOFF
    @property
    def unit(self): return self.c.units.get(self.uid)
    @property
    def available(self): return bool(self.c.ready and self.unit and self.unit.online and self.unit.state is not None)
    @property
    def is_on(self): return self.unit.is_on if self.available else None
    @property
    def brightness(self): return self.unit.state.dimmer if self.available else None
    @property
    def color_temp_kelvin(self): return self.unit.state.temperature if self.available else None
    async def async_added_to_hass(self): self.async_on_remove(self.c.subscribe(self.async_write_ha_state))
    async def async_turn_on(self,**kwargs):
        u=self.unit
        if not self.available: raise HomeAssistantError("Fixture unavailable")
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            tc=temperature(u); value=int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            if not tc or not tc.min<=value<=tc.max: raise HomeAssistantError("Unsupported colour temperature")
            await self.c.command("unit",self.uid,"temperature",value)
        if ATTR_BRIGHTNESS in kwargs:
            if not supports(u,Control.DIMMER): raise HomeAssistantError("Fixture is not dimmable")
            await self.c.command("unit",self.uid,"level",max(0,min(255,int(kwargs[ATTR_BRIGHTNESS]))))
        elif not u.is_on:
            await self.c.command("unit",self.uid,"on")
    async def async_turn_off(self,**kwargs): await self.c.command("unit",self.uid,"level",0)
