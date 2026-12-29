import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from importlib.metadata import version
from homeassistant.exceptions import HomeAssistantError
from custom_components.casambi_local import controller as mod
from custom_components.casambi_local.light import CasambiLight, lamp
from custom_components.casambi_local.number import Vertical
from custom_components.casambi_local.config_flow import candidates
from custom_components.casambi_local.vendor import Unit,UnitType,UnitControl,UnitControlType as C,UnitState,Casambi
from custom_components.casambi_local.const import SERVICE_UUID, MANUFACTURER_ID
from custom_components.casambi_local.vendor._constants import ConnectionState
from custom_components.casambi_local.vendor._client import CasambiClient
from custom_components.casambi_local.vendor._privacy import private_logger
from custom_components.casambi_local.vendor.errors import ConnectionStateError


def fake_unit(online=True):
    controls=[UnitControl(C.DIMMER,0,8,0,False),UnitControl(C.TEMPERATURE,8,8,0,False,2700,4000),UnitControl(C.VERTICAL,16,8,0,False)]
    u=Unit(123,1,"synthetic-lamp","00:00:00:00:00:01","Mito Test","1",UnitType(123,"Mito","Occhio","test",3,controls))
    st=UnitState();st.dimmer=127;st.temperature=3000;st.vertical=64
    u._state=st;u._online=online;u._on=True
    return u


def make_controller():
    client=MagicMock();client.connected=True;client.networkId="synthetic-network";client.units=[fake_unit()];client.groups=[];client.scenes=[]
    for key in ("connect","disconnect","setLevel","setTemperature","setVertical","turnOn","switchToScene"):
        setattr(client,key,AsyncMock())
    c=mod.Controller(MagicMock(),SimpleNamespace(data={"address":"00:00:00:00:00:02","network_id":"synthetic-network"}),client)
    return c,client


def test_ha_environment():
    assert version('homeassistant')=='2025.12.2'
    assert version('bleak')=='1.0.1'

def test_discovery_requires_vendor_and_service():
    info=SimpleNamespace(address="00:00:00:00:00:02",name="Network",manufacturer_data={MANUFACTURER_ID:b''},service_uuids=[SERVICE_UUID])
    other=SimpleNamespace(address="00:00:00:00:00:03",name="Other",manufacturer_data={},service_uuids=[SERVICE_UUID])
    with patch.object(mod.bluetooth,'async_discovered_service_info',return_value=[info,other]):
        assert list(candidates(MagicMock()))==[info.address]

@pytest.mark.asyncio
async def test_connection_is_local_and_no_motion_on_setup():
    c,m=make_controller();d=MagicMock()
    with patch.object(mod.bluetooth,'async_ble_device_from_address',return_value=d): await c.connect()
    assert c.ready and len(c.units)==1
    m.connect.assert_awaited_once_with(d,"",forceOffline=True)
    m.setLevel.assert_not_called();m.turnOn.assert_not_called()
    await c.close();assert not c.ready

@pytest.mark.asyncio
async def test_wrong_network_never_available():
    c,m=make_controller();m.networkId="wrong"
    with patch.object(mod.bluetooth,'async_ble_device_from_address',return_value=MagicMock()):
        with pytest.raises(HomeAssistantError): await c.connect()
    assert not c.ready and not c.units

@pytest.mark.asyncio
async def test_state_and_commands_are_exact_target():
    c,m=make_controller()
    with patch.object(mod.bluetooth,'async_ble_device_from_address',return_value=MagicMock()): await c.connect()
    u=c.units['synthetic-lamp'];assert lamp(u)
    l=CasambiLight(c,u);n=Vertical(c,u)
    assert l.available and l.brightness==127 and l.color_temp_kelvin==3000 and n.native_value==25
    await l.async_turn_on(brightness=80,color_temp_kelvin=3500)
    m.setTemperature.assert_awaited_once_with(u,3500);m.setLevel.assert_awaited_once_with(u,80)
    assert l.brightness==127 # no optimistic change
    await n.async_set_native_value(50);m.setVertical.assert_awaited_once_with(u,128)
    c._disconnected();assert not l.available and not n.available
    with pytest.raises(HomeAssistantError): await l.async_turn_on(brightness=100)
    assert m.setLevel.await_count==1

@pytest.mark.asyncio
async def test_no_broadcast_or_retry_after_ambiguous_write():
    c,m=make_controller()
    with patch.object(mod.bluetooth,'async_ble_device_from_address',return_value=MagicMock()): await c.connect()
    with pytest.raises(HomeAssistantError): await c.command('unit','missing','level',1)
    m.setLevel.assert_not_called()
    m.setLevel=AsyncMock(side_effect=TimeoutError())
    with pytest.raises(HomeAssistantError): await c.command('unit','synthetic-lamp','level',100)
    assert not c.ready and m.setLevel.await_count==1
    with pytest.raises(HomeAssistantError): await c.command('unit','synthetic-lamp','level',100)
    assert m.setLevel.await_count==1

@pytest.mark.asyncio
async def test_reconnect_resolves_fresh_proxy_and_unit_object():
    c,m=make_controller();d1,d2=MagicMock(),MagicMock()
    with patch.object(mod.bluetooth,'async_ble_device_from_address',side_effect=[d1,d2]):
        await c.connect();original=c.units['synthetic-lamp'];c._disconnected();m.units=[fake_unit()];await c.connect()
    assert c.ready and c.units['synthetic-lamp'] is not original
    assert [call.args[0] for call in m.connect.await_args_list]==[d1,d2]

@pytest.mark.asyncio
async def test_vendor_no_hidden_resend():
    casa=Casambi(MagicMock());casa._casaClient=MagicMock()
    casa._casaClient.send=AsyncMock(side_effect=ConnectionStateError(ConnectionState.AUTHENTICATED,ConnectionState.NONE))
    casa._connectClient=AsyncMock()
    with pytest.raises(ConnectionStateError): await casa.setLevel(fake_unit(),100)
    casa._casaClient.send.assert_awaited_once();casa._connectClient.assert_not_called()

@pytest.mark.asyncio
async def test_proxy_start_notify_compatible_with_old_bleak_signature():
    c=CasambiClient(MagicMock(),MagicMock(),MagicMock(),SimpleNamespace(protocolVersion=11))
    c._connectionState=ConnectionState.CONNECTED
    # Stop at start_notify; no live radio.
    c._gattClient=MagicMock();c._gattClient.read_gatt_char=AsyncMock(return_value=bytes([1,11,20])+bytes(20))
    async def stop_here(uuid,callback): raise TimeoutError('probe only')
    c._gattClient.start_notify=AsyncMock(side_effect=stop_here)
    with pytest.raises(TimeoutError): await c.exchangeKey()
    assert c._gattClient.start_notify.await_count==1
    assert c._gattClient.start_notify.await_args.kwargs=={}

def test_protocol_logs_no_raw_secrets(caplog):
    log=private_logger();log.error('PRIVATE-TEST-KEY');log.info('PRIVATE-TEST-KEY')
    assert 'PRIVATE-TEST-KEY' not in caplog.text

@pytest.mark.asyncio
async def test_offline_fixture_metadata_never_refetches_expired_type():
    from custom_components.casambi_local.vendor._network import Network
    from custom_components.casambi_local.vendor.errors import NetworkOnlineUpdateNeededError
    from datetime import datetime
    http=MagicMock();http.get=AsyncMock();n=Network('synthetic',http,MagicMock())
    fixture=fake_unit().unitType;n._unitTypes[123]=(fixture,datetime(2000,1,1))
    assert await n._fetchUnitInfo(123,forceOffline=True) is fixture
    with pytest.raises(NetworkOnlineUpdateNeededError): await n._fetchUnitInfo(124,forceOffline=True)
    http.get.assert_not_called()

@pytest.mark.asyncio
async def test_watch_does_not_replay_command_and_closes():
    c,m=make_controller();c._disconnected()
    c.connect=AsyncMock(side_effect=[TimeoutError(),None]);seen=[]
    async def sleep(value):
        seen.append(value)
        if len(seen)==3:c.closed=True
    with patch.object(mod.asyncio,'sleep',side_effect=sleep): await c._watch()
    assert seen==[2,5,2] and c.connect.await_count==2
    assert c.reconnects==1 and c.errors==1
    m.setLevel.assert_not_called()

@pytest.mark.asyncio
async def test_enrollment_caches_network_but_not_password():
    from custom_components.casambi_local import config_flow as cf
    f=cf.CasambiLocalConfigFlow(); f.hass=MagicMock();f.hass.config_entries.async_entries.return_value=[]
    f._async_current_entries=MagicMock(return_value=[]);f.async_set_unique_id=AsyncMock();f._abort_if_unique_id_configured=MagicMock()
    f.async_create_entry=MagicMock(return_value={'type':'create_entry'})
    addr='00:00:00:00:00:02';client=MagicMock();client.connected=True;client.units=[fake_unit()];client.networkName='test';client.networkId='network';client.connect=AsyncMock();client.disconnect=AsyncMock()
    d=MagicMock()
    with patch.object(cf,'candidates',return_value={addr:'test'}),patch.object(cf,'new_client',return_value=client),patch.object(cf.bluetooth,'async_ble_device_from_address',return_value=d):
        assert await f.async_step_user({'address':addr,'password':'PRIVATE-PASSWORD'})=={'type':'create_entry'}
    client.connect.assert_awaited_once_with(d,'PRIVATE-PASSWORD',forceOffline=False);client.disconnect.assert_awaited_once()
    assert f.async_create_entry.call_args.kwargs['data']=={'address':addr,'network_id':'network'}
    client.setLevel.assert_not_called();client.turnOn.assert_not_called()


def test_fixture_recovery_is_delayed_bounded_and_rearms_after_stable_online():
    tracker=mod.FixtureRecovery();tracker.watched.add('synthetic-lamp')
    units={'synthetic-lamp':fake_unit(False)}
    assert tracker.due(units,0)==[]
    assert tracker.due(units,119)==[]
    due=tracker.due(units,120);assert due==['synthetic-lamp'];tracker.consume(due,120)
    assert tracker.due(units,419)==[]
    due=tracker.due(units,420);assert due==['synthetic-lamp'];tracker.consume(due,420)
    assert tracker.due(units,10000)==[]
    units['synthetic-lamp']=fake_unit();tracker.observe(units,10001);tracker.observe(units,10061)
    units['synthetic-lamp']=fake_unit(False)
    assert tracker.due(units,10062)==[]
    assert tracker.due(units,10182)==['synthetic-lamp']

@pytest.mark.asyncio
async def test_partial_recovery_refreshes_session_without_commands():
    c,m=make_controller();d1,d2=MagicMock(),MagicMock()
    other=fake_unit();other.uuid='other-lamp';other.deviceId=2;m.units.append(other)
    with patch.object(mod.bluetooth,'async_ble_device_from_address',side_effect=[d1,d2]):
        await c.connect();l=CasambiLight(c,c.units['synthetic-lamp']); healthy=CasambiLight(c,other);c.units[l.uid]._online=False
        assert healthy.available and not l.available
        c.fixture_recovery.offline_since[l.uid]=mod.monotonic()-mod.PARTIAL_OFFLINE_GRACE-1
        m.units=[fake_unit(),other]
        assert await c.connect(recover_partial=True)
    assert l.available and healthy.available and c.partial_reconnects==1
    assert [call.args[0] for call in m.connect.await_args_list]==[d1,d2]
    m.turnOn.assert_not_called();m.setLevel.assert_not_called();m.setVertical.assert_not_called()

@pytest.mark.asyncio
async def test_partial_recovery_skips_if_fixture_has_already_recovered():
    c,m=make_controller()
    with patch.object(mod.bluetooth,'async_ble_device_from_address',return_value=MagicMock()):
        await c.connect(); l=CasambiLight(c,c.units['synthetic-lamp'])
        c.fixture_recovery.offline_since[l.uid]=mod.monotonic()-mod.PARTIAL_OFFLINE_GRACE-1
        assert not await c.connect(recover_partial=True)
    assert m.connect.await_count==1 and l.available and c.partial_reconnects==0

@pytest.mark.asyncio
async def test_connected_watchdog_notices_one_unavailable_fixture():
    c,m=make_controller();c.ready=True;c.units={'synthetic-lamp':fake_unit(False)}
    l=CasambiLight(c,c.units['synthetic-lamp'])
    c.fixture_recovery.offline_since[l.uid]=mod.monotonic()-mod.PARTIAL_OFFLINE_GRACE-1
    async def simulated_recovery(**kwargs):
        c.closed=True;return True
    c.connect=AsyncMock(side_effect=simulated_recovery)
    await c._watch()
    c.connect.assert_awaited_once_with(recover_partial=True)
    assert c.reconnects==1
    m.turnOn.assert_not_called();m.setLevel.assert_not_called()
