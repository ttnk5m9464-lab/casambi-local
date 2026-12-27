# Adapted from lkempf/casambi-bt 0.3.2 (Apache-2.0); modified for HA 2025.12.2.
import logging
from ._privacy import private_logger as _private_logger
import platform

from bleak import BleakScanner
from bleak.backends.client import BLEDevice
from bleak.exc import BleakDBusError, BleakError

from ._constants import CASA_UUID
from .errors import BluetoothError

_LOGGER = _private_logger()


async def discover() -> list[BLEDevice]:
    """Discover all Casambi networks in range.

    :return: A list of all discovered Casambi devices.
    :raises BluetoothError: Bluetooth isn't turned on or in a failed state.
    """

    # Discover all devices in range
    try:
        if platform.system() == "Darwin":
            _LOGGER.debug(
                "MacOS operation system detected, using undocumented IOBluetooth API to fetch MAC Address."
            )
            # https://bleak.readthedocs.io/en/latest/backends/macos.html#bleak.backends.corebluetooth.scanner.CBScannerArgs.use_bdaddr
            devices_and_advertisements = await BleakScanner.discover(
                return_adv=True, cb={"use_bdaddr": True}
            )
        else:
            devices_and_advertisements = await BleakScanner.discover(return_adv=True)
    except BleakDBusError as e:
        raise BluetoothError(e.dbus_error, e.dbus_error_details) from e
    except BleakError as e:
        raise BluetoothError from e

    # Filter out all devices that aren't primary communication endpoints for casambi networks
    discovered = []
    for _, (d, advertisement) in devices_and_advertisements.items():
        if 963 in advertisement.manufacturer_data:
            if CASA_UUID in advertisement.service_uuids:
                _LOGGER.debug(f"Discovered network at {d.address}")
                discovered.append(d)

    return discovered
