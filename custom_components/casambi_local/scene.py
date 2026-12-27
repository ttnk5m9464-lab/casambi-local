"""Expose already-configured Casambi scenes; never change mesh configuration."""
from homeassistant.components.scene import Scene
async def async_setup_entry(hass,entry,async_add_entities):
    c=entry.runtime_data
    async_add_entities([LocalScene(c,s) for s in c.scenes.values()])
class LocalScene(Scene):
    _attr_should_poll=False
    def __init__(self,c,s):
        self.c=c;self.sid=s.sceneId;self._attr_name=s.name;self._attr_unique_id=f"{c.network_id}:scene:{self.sid}"
    @property
    def available(self): return self.c.ready and self.sid in self.c.scenes
    async def async_added_to_hass(self): self.async_on_remove(self.c.subscribe(self.async_write_ha_state))
    async def async_activate(self,**kwargs): await self.c.command("scene",self.sid,"scene")
