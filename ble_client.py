"""BLE transport and shared Bluetooth SIG decoders. No GUI dependencies."""
from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from typing import Any, Callable

BASE = "-0000-1000-8000-00805f9b34fb"


def uuid(number: int) -> str:
    return f"0000{number:04x}{BASE}"


GAP, DIS, BAS, HRS = (uuid(n) for n in (0x1800, 0x180A, 0x180F, 0x180D))
DEVICE_NAME, MANUFACTURER, FIRMWARE, BATTERY, HEART_RATE = (
    uuid(n) for n in (0x2A00, 0x2A29, 0x2A26, 0x2A19, 0x2A37)
)
UNAVAILABLE = "Unavailable"
EventSink = Callable[[str, Any], None]


class ConnectionLost(RuntimeError):
    """The connection ended before the operation finished."""


@dataclass(frozen=True)
class Device:
    name: str
    address: str
    rssi: int
    services: tuple[str, ...] = ()
    # Preserve Bleak's BLEDevice object; avoids an implicit second scan.
    native: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class HeartRate:
    bpm: int
    bits: int
    contact: bool | None
    energy_kj: int | None
    rr_seconds: tuple[float, ...]


def parse_heart_rate(data: bytes | bytearray) -> HeartRate:
    """Parse SIG HRS 2A37: flags, LE UINT8/UINT16, optional energy/RR."""
    if not data:
        raise ValueError("Empty heart rate packet")
    # Flags: bit 0 selects HR width; bits 1–2 describe contact; bits 3–4 indicate energy and RR fields.
    flags = data[0]
    size = 2 if flags & 1 else 1
    pos = 1 + size
    if len(data) < pos:
        raise ValueError("Truncated heart rate value")
    bpm = int.from_bytes(data[1:pos], "little")
    contact = bool(flags & 2) if flags & 4 else None
    energy = None
    if flags & 8:
        if len(data) < pos + 2:
            raise ValueError("Truncated energy field")
        energy = int.from_bytes(data[pos:pos + 2], "little")
        pos += 2
    rr = ()
    if flags & 16:
        if len(data) - pos < 2 or (len(data) - pos) % 2:
            raise ValueError("Invalid RR interval field")
        rr = tuple(int.from_bytes(data[i:i + 2], "little") / 1024
                   for i in range(pos, len(data), 2))
        pos = len(data)
    if len(data) != pos:
        raise ValueError("Unexpected trailing heart rate bytes")
    return HeartRate(bpm, size * 8, contact, energy, rr)


def parse_battery(data: bytes | bytearray) -> int:
    if len(data) != 1 or data[0] > 100:
        raise ValueError("Invalid Battery Level value")
    return data[0]


def parse_text(data: bytes | bytearray) -> str:
    return bytes(data).decode("utf-8", errors="replace").rstrip("\x00").strip() or UNAVAILABLE


def sort_devices(devices: list[Device]) -> list[Device]:
    return sorted(devices, key=lambda d: (-d.rssi, d.name.casefold(), d.address))


class ClientBase:
    """Both transports publish identical events; data origins remain separate."""

    def __init__(self, emit: EventSink):
        self.emit = emit
        self.device: Device | None = None

    def hr_packet(self, data: bytes | bytearray) -> None:
        try:
            self.emit("heart_rate", parse_heart_rate(data))
        except ValueError as error:
            self.emit("log", f"Ignored malformed HR packet: {error}")

    @property
    def connected(self) -> bool:
        raise NotImplementedError


class RealBLEClient(ClientBase):
    """Standard GATT only. Optional services may be absent or protected."""

    def __init__(self, emit: EventSink, scanner=None, client_factory=None):
        super().__init__(emit)
        self._scanner = scanner
        self._factory = client_factory
        self._client = None
        self._hr_char = None
        self._intentional = None

    def _load_bleak(self):
        if self._scanner is None or self._factory is None:
            try:
                from bleak import BleakClient, BleakScanner
            except ImportError as error:
                raise RuntimeError("Install dependencies: python -m pip install -r requirements.txt") from error
            self._scanner = self._scanner or BleakScanner
            self._factory = self._factory or BleakClient

    @property
    def connected(self) -> bool:
        return self._client is not None and bool(self._client.is_connected)

    async def scan(self, duration: float = 5.0) -> list[Device]:
        self._load_bleak()
        results = await asyncio.wait_for(
            self._scanner.discover(timeout=duration, return_adv=True),
            timeout=duration + 10)
        devices = []
        for native, adv in results.values():
            devices.append(Device(adv.local_name or native.name or "(Unknown)",
                                  native.address, adv.rssi,
                                  tuple(s.lower() for s in adv.service_uuids),
                                  native))
        return sort_devices(devices)

    def _lost(self, client) -> None:
        # Ignore callbacks from obsolete connections or intentional disconnects.
        if client is not self._client or client is self._intentional:
            return
        self._client = None
        self._hr_char = None
        self.device = None
        self.emit("lost", "BLE connection lost. Scan again and reconnect.")

    def _check(self, client):
        if client is not self._client or not client.is_connected:
            raise ConnectionLost("BLE connection is no longer active")

    @staticmethod
    def _characteristic(client, service_uuid, char_uuid):
        service = client.services.get_service(service_uuid)
        return service.get_characteristic(char_uuid) if service else None

    async def _read(self, client, service, char, decoder, label):
        self._check(client)
        try:
            characteristic = self._characteristic(client, service, char)
            if characteristic is None or "read" not in characteristic.properties:
                self.emit("log", f"{label}: not exposed as a readable characteristic")
                return UNAVAILABLE
            data = await asyncio.wait_for(client.read_gatt_char(characteristic), 5)
            self._check(client)
            return decoder(data)
        except ConnectionLost:
            raise
        # Tolerate individual GATT read failures, but propagate an actual connection loss.
        except Exception as error:
            self._check(client)
            self.emit("log", f"{label}: read failed ({type(error).__name__}: {error})")
            return UNAVAILABLE

    async def connect(self, device: Device) -> dict:
        await self.disconnect()
        self._load_bleak()
        if device.native is None:
            raise ValueError("Scan in Real BLE Mode and select a detected device")
        client = self._factory(device.native, disconnected_callback=self._lost, timeout=20)
        self._client = client
        try:
            await asyncio.wait_for(client.connect(), 25)
            self._check(client)
            self.device = device
            service_ids = [str(s.uuid) for s in client.services]
            self.emit("log", "Discovered services: " + (", ".join(service_ids) or "none"))
            info = await self.refresh()
            self._check(client)
            hr_char = self._characteristic(client, HRS, HEART_RATE)
            hr_status = "Unavailable"
            if hr_char and ({"notify", "indicate"} & set(hr_char.properties)):
                def on_hr(_sender, payload):
                    if self._client is client and client.is_connected:
                        self.hr_packet(payload)
                try:
                    await asyncio.wait_for(client.start_notify(hr_char, on_hr), 8)
                    self._check(client)
                    self._hr_char = hr_char
                    hr_status = "Subscribed"
                except ConnectionLost:
                    raise
                except Exception as error:
                    self._check(client)
                    self.emit("log", f"HR subscription failed: {error}")
            else:
                self.emit("log", "HR service unavailable. On Band 10 enable Settings > Share HR.")
            info["heart_rate_status"] = hr_status
            info["service_count"] = len(service_ids)
            return info
        except BaseException:
            await self.disconnect()
            raise

    async def refresh(self) -> dict:
        client = self._client
        if not self.connected:
            raise ConnectionLost("Connect a device first")
        info = {}
        for key, service, char, decoder in (
            ("device_name", GAP, DEVICE_NAME, parse_text),
            ("manufacturer", DIS, MANUFACTURER, parse_text),
            ("firmware", DIS, FIRMWARE, parse_text),
            ("battery", BAS, BATTERY, parse_battery),
        ):
            info[key] = await self._read(client, service, char, decoder, key)
        self._check(client)
        return info

    async def disconnect(self) -> None:
        client, hr_char = self._client, self._hr_char
        # Keep the client reference until cleanup succeeds, so callers can retry
        # if a platform disconnect fails. Suppress intentional loss callbacks.
        self._hr_char = None
        self.device = None
        if client is None:
            return
        self._intentional = client
        try:
            if client.is_connected and hr_char is not None:
                try:
                    await asyncio.wait_for(client.stop_notify(hr_char), 3)
                except Exception as error:
                    self.emit("log", f"Stop notifications: {error}")
            await asyncio.wait_for(client.disconnect(), 8)
        except Exception as error:
            self.emit("log", f"BLE cleanup issue: {error}")
            if client.is_connected:
                raise RuntimeError("Unable to disconnect; retry or close the app") from error
        finally:
            if not client.is_connected and self._client is client:
                self._client = None
            self._intentional = None


class SimulationClient(ClientBase):
    """Deterministic artificial GATT peripheral; never accesses Bluetooth."""
    ADDRESS = "SIM:00:00:00:00:10"

    def __init__(self, emit: EventSink, interval: float = 2.0):
        super().__init__(emit)
        self.interval = interval
        self._task: asyncio.Task | None = None
        self._rng = random.Random(317)
        self._samples = 0
        self._battery = 87
        self._bpm = 76

    @property
    def connected(self) -> bool:
        return self.device is not None

    async def scan(self, duration: float = 5.0) -> list[Device]:
        await asyncio.sleep(min(duration, 0.65))
        return sort_devices([
            Device("Demo speaker (simulated)", "SIM:00:00:00:00:01", -82),
            Device("Xiaomi Smart Band 10 (simulated)", self.ADDRESS, -48, (HRS,)),
        ])

    async def connect(self, device: Device) -> dict:
        await self.disconnect()
        if device.address != self.ADDRESS:
            raise ValueError("Select the simulated Xiaomi Smart Band 10")
        await asyncio.sleep(0.35)
        self.device = device
        self._samples, self._battery, self._bpm = 0, 87, 76
        self._rng.seed(317)
        info = await self.refresh()
        info.update(heart_rate_status="Subscribed (simulated)", service_count=4)
        self.emit("log", "Simulated service discovery: GAP, DIS, BAS, HRS")
        self._task = asyncio.create_task(self._notify())
        return info

    async def refresh(self) -> dict:
        if not self.connected:
            raise ConnectionLost("Connect the simulated band first")
        await asyncio.sleep(0.08)
        # These are synthetic byte values decoded by the same functions as real BLE.
        return {"device_name": parse_text(b"Xiaomi Smart Band 10 (simulated)"),
                "manufacturer": parse_text(b"Xiaomi (simulated)"),
                "firmware": parse_text(b"SIM-1.0 (not real firmware)"),
                "battery": parse_battery(bytes([self._battery]))}

    async def _notify(self) -> None:
        while self.connected:
            await asyncio.sleep(self.interval)
            self._samples += 1
            self._bpm = max(65, min(95, self._bpm + self._rng.randint(-3, 3)))
            # Alternate 8-bit and 16-bit encodings, with supported contact flags.
            if self._samples % 5 == 0:
                packet = b"\x07" + self._bpm.to_bytes(2, "little")
            else:
                packet = bytes([0x06, self._bpm])
            self.hr_packet(packet)
            if self._samples % 15 == 0:
                self._battery = max(0, self._battery - 1)

    async def disconnect(self) -> None:
        self.device = None
        task, self._task = self._task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def simulate_drop(self) -> None:
        if not self.connected:
            raise ConnectionLost("Connect the simulated band first")
        await self.disconnect()
        self.emit("lost", "Simulated connection drop. Scan again and reconnect.")
