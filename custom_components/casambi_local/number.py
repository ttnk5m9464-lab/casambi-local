"""Occhio vertical distribution as a real reported control."""
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.helpers.device_registry import DeviceInfo
from .const import DOMAIN
from .vendor import UnitControlType as Control
from .light import supports

async def async_setup_entry(hass,entry,async_add_entities):
    c=entry.runtime_data
    async_add_entities([Vertical(c,u) for u in c.units.values() if supports(u, Control.VERTICAL)])
class Vertical(NumberEntity):
    _attr_has_entity_name=True;_attr_name="Boven-/onderlicht"
    _attr_should_poll=False;_attr_native_min_value=0;_attr_native_max_value=100;_attr_native_step=1;_attr_mode=NumberMode.SLIDER
    _attr_native_unit_of_measurement="%"
    def __init__(self,c,u):
        self.c=c;self.uid=u.uuid;self._attr_unique_id=f"{c.network_id}:{u.uuid}:vertical"
        self._attr_device_info=DeviceInfo(identifiers={(DOMAIN,f"{c.network_id}:{u.uuid}")},name=u.name,manufacturer=u.unitType.manufacturer,model=u.unitType.model)
    @property
    def available(self):
        u=self.c.units.get(self.uid);return bool(self.c.ready and u and u.online and u.state and u.state.vertical is not None)
    @property
    def native_value(self): return round(self.c.units[self.uid].state.vertical*100/255) if self.available else None
    async def async_added_to_hass(self): self.async_on_remove(self.c.subscribe(self.async_write_ha_state))
    async def async_set_native_value(self,value): await self.c.command("unit",self.uid,"vertical",round(max(0,min(100,value))*255/100))
