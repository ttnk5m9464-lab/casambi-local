"""One serialized transport per network; fresh BLE selection on reconnect."""
from __future__ import annotations

import asyncio
import logging
from time import monotonic
from pathlib import Path
from collections.abc import Callable

from homeassistant.components import bluetooth
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.exceptions import HomeAssistantError
from homeassistant.config_entries import ConfigEntryState

from .const import DOMAIN, COMMAND_TIMEOUT, CONNECT_TIMEOUT, RECONNECT_DELAYS
from .vendor import Casambi, Unit, Group, Scene

_LOGGER = logging.getLogger(__name__)

# A missing fixture can outlive a perfectly healthy network session. Limit
# recovery so a deliberately unpowered fixture cannot destabilize other lights.
PARTIAL_OFFLINE_GRACE = 120
PARTIAL_RETRY_GAP = 300
PARTIAL_STABLE_RESET = 60
PARTIAL_MAX_ATTEMPTS = 2
FULL_RELOAD_SETTLE = 120
FULL_RELOAD_MIN_GAP = 1800


class FixtureRecovery:
    def __init__(self):
        self.watched = set()
        self.offline_since = {}
        self.online_since = {}
        self.attempts = {}
        self.next_retry = 0
        self.reload_consumed = False
        self.next_full_reload = 0
        self.full_reloads = 0

    def observe(self, units, now):
        for uid in self.watched:
            unit = units.get(uid)
            if unit and unit.online and unit.state is not None:
                self.offline_since.pop(uid, None)
                self.online_since.setdefault(uid, now)
                if now - self.online_since[uid] >= PARTIAL_STABLE_RESET:
                    self.attempts.pop(uid, None)
            else:
                self.online_since.pop(uid, None)
                self.offline_since.setdefault(uid, now)
        # A full reload is a last resort once per outage, not a periodic reset.
        if self.watched and all(
            uid in self.online_since
            and now - self.online_since[uid] >= PARTIAL_STABLE_RESET
            for uid in self.watched
        ):
            self.reload_consumed = False

    def due(self, units, now):
        self.observe(units, now)
        if now < self.next_retry:
            return []
        return [uid for uid, since in self.offline_since.items()
                if now - since >= PARTIAL_OFFLINE_GRACE
                and self.attempts.get(uid, 0) < PARTIAL_MAX_ATTEMPTS]

    def consume(self, due, now):
        self.next_retry = now + PARTIAL_RETRY_GAP
        for uid in due:
            self.attempts[uid] = self.attempts.get(uid, 0) + 1

    def full_reload_due(self, units, now):
        self.observe(units, now)
        if self.reload_consumed or now < self.next_full_reload:
            return False
        # Give the second session refresh time to acquire actual fixture state.
        if now < self.next_retry - PARTIAL_RETRY_GAP + FULL_RELOAD_SETTLE:
            return False
        return any(now - since >= PARTIAL_OFFLINE_GRACE
                   and self.attempts.get(uid, 0) >= PARTIAL_MAX_ATTEMPTS
                   for uid, since in self.offline_since.items())

    def consume_full_reload(self, now):
        self.reload_consumed = True
        self.next_full_reload = now + FULL_RELOAD_MIN_GAP
        self.full_reloads += 1


def cache_path(hass):
    return Path(hass.config.path(".storage", DOMAIN))


def new_client(hass):
    return Casambi(get_async_client(hass), cache_path(hass))


class Controller:
    def __init__(self, hass, entry, client=None, recovery=None):
        self.hass = hass
        self.entry = entry
        self.address = entry.data["address"]
        self.network_id = entry.data["network_id"]
        self.client = client or new_client(hass)
        self.ready = False
        self.closed = False
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._listeners: list[Callable[[], None]] = []
        self._task = None
        self._attached = False
        self.units: dict[str, Unit] = {}
        self.groups: dict[int, Group] = {}
        self.scenes: dict[int, Scene] = {}
        self.errors = 0
        self.reconnects = 0
        self.partial_reconnects = 0
        self.fixture_recovery = recovery if recovery is not None else FixtureRecovery()

    def subscribe(self, callback):
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback)

    def notify(self):
        for callback in list(self._listeners):
            callback()

    def _changed(self, unit):
        # Do not publish states from a previous or failed connection.
        if self.ready and unit.uuid in self.units:
            self.units[unit.uuid] = unit
            self.notify()

    def _disconnected(self):
        self.ready = False
        self.notify()
        self._wake.set()

    def _register(self):
        if not self._attached:
            self.client.registerUnitChangedHandler(self._changed)
            self.client.registerDisconnectCallback(self._disconnected)
            self._attached = True

    async def _cleanup(self):
        self.ready = False
        self.notify()
        async with asyncio.timeout(15):
            await self.client.disconnect()

    async def connect(self, *, recover_partial=False):
        async with self._lock:
            if self.closed:
                raise HomeAssistantError("Integration is stopping")
            if recover_partial:
                # Recheck under the same lock used for commands. If a lamp
                # recovered while waiting, leave the working session untouched.
                if not self.ready or not self.client.connected:
                    return False
                now = monotonic()
                due = self.fixture_recovery.due(self.units, now)
                if not due:
                    return False
                self.fixture_recovery.consume(due, now)
                self.partial_reconnects += 1
                _LOGGER.warning("Casambi: refreshing network session for %d persistently unavailable light(s)", len(due))
            elif self.ready and self.client.connected:
                return
            self._register()
            await self._cleanup()
            device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
            if device is None:
                raise HomeAssistantError("No connectable proxy sees the network")
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT):
                    # No Internet needed after the explicit first enrollment.
                    await self.client.connect(device, "", forceOffline=True)
                    if not self.client.connected or str(self.client.networkId) != self.network_id:
                        raise HomeAssistantError("Casambi network identity was not confirmed")
                    units = {u.uuid: u for u in self.client.units}
                    groups = {g.groudId: g for g in self.client.groups}
                    scenes = {s.sceneId: s for s in self.client.scenes}
                    if not units:
                        raise HomeAssistantError("No known fixtures in cached network")
                self.units, self.groups, self.scenes = units, groups, scenes
                self.ready = True
                self.fixture_recovery.observe(self.units, monotonic())
                self.notify()
                return True
            except BaseException:
                self.ready = False
                try:
                    await self._cleanup()
                except Exception:
                    _LOGGER.warning("Casambi cleanup failed; connection remains unavailable")
                raise

    async def _schedule_full_reload(self):
        recovery = self.fixture_recovery
        if not recovery.full_reload_due(self.units, monotonic()):
            return False
        async with self._lock:
            if (self.closed or not self.ready or not self.client.connected
                or self.entry.runtime_data is not self
                or self.entry.state is not ConfigEntryState.LOADED):
                return False
            now = monotonic()
            if not recovery.full_reload_due(self.units, now):
                return False
            recovery.consume_full_reload(now)
            _LOGGER.warning("Casambi: fixture still unavailable after session recovery; scheduling reload of only this integration")
            try:
                # HA 2025.12.2 schedules reload in an independent HA-owned task.
                # Never await async_reload inside the entry-owned watchdog: unloading
                # cancels that watchdog and needs the command lock to disconnect.
                self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
                return True
            except Exception as err:
                self.errors += 1
                _LOGGER.warning("Casambi integration reload scheduling failed (%s); automatic reload budget retained", type(err).__name__)
                return False

    def start(self):
        if self._task is None:
            self._task = self.entry.async_create_background_task(self.hass, self._watch(), "Casambi reconnect")

    async def _watch(self):
        failures = 0
        try:
            while not self.closed:
                if self.ready and self.client.connected:
                    failures = 0
                    if self.fixture_recovery.due(self.units, monotonic()):
                        try:
                            if await self.connect(recover_partial=True):
                                self.reconnects += 1
                                self.notify()
                        except Exception as err:
                            self.errors += 1
                            _LOGGER.warning("Casambi partial recovery failed (%s); regular reconnect will retry", type(err).__name__)
                        continue
                    await self._schedule_full_reload()
                    self._wake.clear()
                    try:
                        async with asyncio.timeout(5):
                            await self._wake.wait()
                    except TimeoutError:
                        pass
                    continue
                self.ready = False
                self.notify()
                await asyncio.sleep(RECONNECT_DELAYS[min(failures, len(RECONNECT_DELAYS)-1)])
                if self.closed:
                    return
                try:
                    await self.connect()
                    self.reconnects += 1
                    failures = 0
                except Exception as err:
                    failures += 1
                    self.errors += 1
                    _LOGGER.warning("Casambi reconnect failed: stage=%s error_type=%s; retry scheduled", self.client.stage, type(err).__name__)
        except asyncio.CancelledError:
            raise

    async def command(self, kind, ident, operation, *args):
        # Never use None (the library treats None as the entire network).
        async with self._lock:
            if not self.ready or not self.client.connected or self.closed:
                raise HomeAssistantError("Casambi is unavailable; wait for reconnect")
            target = {"unit": self.units, "group": self.groups, "scene": self.scenes}.get(kind, {}).get(ident)
            if target is None:
                raise HomeAssistantError("Unknown target; reload the integration")
            if kind == "unit" and not target.online:
                raise HomeAssistantError("Fixture is offline")
            methods = {"on": self.client.turnOn, "level": self.client.setLevel,
                       "temperature": self.client.setTemperature, "vertical": self.client.setVertical,
                       "scene": self.client.switchToScene}
            if operation not in methods:
                raise HomeAssistantError("Unsupported action")
            try:
                async with asyncio.timeout(COMMAND_TIMEOUT):
                    await methods[operation](target, *args)
            except Exception as err:
                # Ambiguous write must never replay. Mark offline until a clean session.
                self._disconnected()
                self.errors += 1
                _LOGGER.warning("Casambi command not confirmed (%s)", type(err).__name__)
                raise HomeAssistantError("Casambi command not confirmed; check actual light") from None

    async def close(self):
        self.closed = True
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        async with self._lock:
            if self._attached:
                self.client.unregisterUnitChangedHandler(self._changed)
                self.client.unregisterDisconnectCallback(self._disconnected)
                self._attached = False
            try:
                await self._cleanup()
            except Exception:
                _LOGGER.warning("Casambi disconnect not confirmed")
