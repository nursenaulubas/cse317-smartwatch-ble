"""Offline regression tests: no Bluetooth adapter, display, or watch required."""
import asyncio
import queue
import unittest
from types import SimpleNamespace

from ble_client import (
    GAP, DIS, BAS, HRS, DEVICE_NAME, MANUFACTURER, FIRMWARE, BATTERY,
    HEART_RATE, Device, RealBLEClient, SimulationClient, ConnectionLost,
    UNAVAILABLE, parse_battery, parse_text, parse_heart_rate, sort_devices,
)
from main import AsyncWorker


class DecoderTests(unittest.TestCase):
    def test_8_bit(self):
        result = parse_heart_rate(bytes([0x06, 76]))
        self.assertEqual((result.bpm, result.bits, result.contact), (76, 8, True))

    def test_16_bit(self):
        result = parse_heart_rate(bytes([0x01, 44, 1]))
        self.assertEqual((result.bpm, result.bits, result.contact), (300, 16, None))

    def test_optional_fields(self):
        result = parse_heart_rate(bytes([0x1e, 75, 10, 0, 0, 4, 0, 2]))
        self.assertEqual(result.energy_kj, 10)
        self.assertEqual(result.rr_seconds, (1.0, 0.5))

    def test_invalid_packets(self):
        for packet in (b"", b"\x01\x20", b"\x10\x40", b"\x08\x40\x00", b"\x00\x40\x00"):
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                parse_heart_rate(packet)

    def test_battery_and_text(self):
        self.assertEqual(parse_battery(b"\x64"), 100)
        for packet in (b"", b"\x65", b"\x01\x02"):
            with self.assertRaises(ValueError):
                parse_battery(packet)
        self.assertEqual(parse_text(b"Xiaomi\0"), "Xiaomi")
        self.assertEqual(parse_text(b""), UNAVAILABLE)

    def test_rssi_sort(self):
        self.assertEqual([d.name for d in sort_devices([
            Device("weak", "a", -90), Device("strong", "b", -42)])], ["strong", "weak"])


class SimulationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.client = SimulationClient(lambda k, v: self.events.append((k, v)), interval=0.015)

    async def asyncTearDown(self):
        await self.client.disconnect()

    async def test_scan_connect_read_notifications_disconnect(self):
        devices = await self.client.scan(0)
        self.assertEqual(devices[0].address, self.client.ADDRESS)
        info = await self.client.connect(devices[0])
        self.assertEqual(info["battery"], 87)
        self.assertIn("simulated", info["manufacturer"])
        await asyncio.sleep(0.12)
        samples = [v for k, v in self.events if k == "heart_rate"]
        self.assertGreaterEqual(len(samples), 5)
        self.assertEqual({s.bits for s in samples}, {8, 16})
        self.assertTrue(all(65 <= s.bpm <= 95 for s in samples))
        await self.client.disconnect()
        count = len(self.events)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.events), count)
        self.assertFalse(self.client.connected)

    async def test_drop_and_reconnect(self):
        device = (await self.client.scan(0))[0]
        await self.client.connect(device)
        await self.client.simulate_drop()
        self.assertTrue(any(k == "lost" for k, _ in self.events))
        with self.assertRaises(ConnectionLost):
            await self.client.refresh()
        await self.client.connect(device)
        self.assertTrue(self.client.connected)

    async def test_wrong_device(self):
        with self.assertRaises(ValueError):
            await self.client.connect((await self.client.scan(0))[1])


class Service:
    def __init__(self, service, chars):
        self.uuid = service
        self.chars = {c: SimpleNamespace(uuid=c, properties=props) for c, props in chars}

    def get_characteristic(self, char):
        return self.chars.get(char)


class Services(list):
    def get_service(self, service):
        return next((s for s in self if s.uuid == service), None)


class FakeScanner:
    @staticmethod
    async def discover(**_kwargs):
        native = SimpleNamespace(name="Test band", address="01:02:03:04:05:06")
        adv = SimpleNamespace(local_name="Test band", rssi=-45, service_uuids=[HRS])
        return {native.address: (native, adv)}


class FakeClient:
    def __init__(self, _native, disconnected_callback, **_kwargs):
        self.is_connected = False
        self.callback = disconnected_callback
        self.notify = None
        self.stopped = False
        self.services = Services([
            Service(GAP, [(DEVICE_NAME, ["read"])]),
            Service(DIS, [(MANUFACTURER, ["read"]), (FIRMWARE, ["read"])]),
            Service(BAS, [(BATTERY, ["read"])]),
            Service(HRS, [(HEART_RATE, ["notify"])]),
        ])

    async def connect(self):
        self.is_connected = True

    async def read_gatt_char(self, char):
        return {DEVICE_NAME: b"Test band", MANUFACTURER: b"Test supplier",
                FIRMWARE: b"1.0", BATTERY: b"\x57"}[char.uuid]

    async def start_notify(self, _char, cb):
        self.notify = cb

    async def stop_notify(self, _char):
        self.stopped = True
        self.notify = None

    async def disconnect(self):
        self.is_connected = False
        self.callback(self)


class FakePartialClient(FakeClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.services = Services([Service(BAS, [(BATTERY, ["read"])])])

    async def read_gatt_char(self, char):
        raise TimeoutError("simulated read timeout")


class FakeFailedClient(FakeClient):
    async def connect(self):
        raise TimeoutError("simulated connection timeout")


class RealAdapterTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, factory=FakeClient):
        self.events = []
        return RealBLEClient(lambda k, v: self.events.append((k, v)), FakeScanner, factory)

    async def test_real_adapter_mocked_transport(self):
        client = self.make_client()
        device = (await client.scan(0))[0]
        info = await client.connect(device)
        native = client._client
        self.assertEqual(info["battery"], 87)
        self.assertEqual(info["heart_rate_status"], "Subscribed")
        native.notify(None, b"\x01\x2c\x01")
        native.notify(None, b"")
        self.assertTrue(any(k == "heart_rate" and v.bpm == 300 for k, v in self.events))
        self.assertTrue(any(k == "log" and "malformed" in v for k, v in self.events))
        await client.disconnect()
        self.assertTrue(native.stopped)
        self.assertFalse(client.connected)
        self.assertFalse(any(k == "lost" for k, _ in self.events))

    async def test_missing_services_and_read_timeout(self):
        client = self.make_client(FakePartialClient)
        info = await client.connect((await client.scan(0))[0])
        for key in ("device_name", "manufacturer", "firmware", "battery", "heart_rate_status"):
            self.assertEqual(info[key], UNAVAILABLE)
        self.assertTrue(client.connected)
        await client.disconnect()

    async def test_unexpected_disconnect(self):
        client = self.make_client()
        await client.connect((await client.scan(0))[0])
        await client._client.disconnect()
        self.assertFalse(client.connected)
        self.assertTrue(any(k == "lost" for k, _ in self.events))
        with self.assertRaises(ConnectionLost):
            await client.refresh()

    async def test_connection_timeout(self):
        client = self.make_client(FakeFailedClient)
        with self.assertRaises(TimeoutError):
            await client.connect((await client.scan(0))[0])
        self.assertFalse(client.connected)


class WorkerTests(unittest.TestCase):
    def test_worker_scan_connect_and_clean_shutdown(self):
        events = queue.Queue()
        worker = AsyncWorker(events)
        try:
            worker.submit("scan").result(timeout=3)
            kind, data = events.get(timeout=1)
            self.assertEqual(kind, "done")
            worker.submit("connect", data[1][0]).result(timeout=3)
            found = False
            while not events.empty():
                kind, value = events.get_nowait()
                if kind == "done":
                    found = value[0] == "connect" and value[2]
            self.assertTrue(found)
        finally:
            worker.close()
            worker.thread.join(timeout=5)
        self.assertFalse(worker.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
