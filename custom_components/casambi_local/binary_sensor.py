"""Network availability diagnostic, including bounded reconnect counts."""
from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from homeassistant.helpers.entity import EntityCategory
async def async_setup_entry(hass,entry,async_add_entities):
    async_add_entities([Link(entry.runtime_data)])
class Link(BinarySensorEntity):
    _attr_should_poll=False;_attr_device_class=BinarySensorDeviceClass.CONNECTIVITY;_attr_entity_category=EntityCategory.DIAGNOSTIC
    _attr_name="Casambi verbinding"
    def __init__(self,c):self.c=c;self._attr_unique_id=f"{c.network_id}:connectivity"
    @property
    def is_on(self): return self.c.ready and self.c.client.connected
    @property
    def extra_state_attributes(self):return {"reconnects":self.c.reconnects,"errors":self.c.errors,"partial_reconnects":self.c.partial_reconnects,"full_reloads":self.c.fixture_recovery.full_reloads}
    async def async_added_to_hass(self):self.async_on_remove(self.c.subscribe(self.async_write_ha_state))
