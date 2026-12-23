"""CSE 317 desktop GUI. Tk owns the UI; an asyncio thread owns BLE I/O."""
from __future__ import annotations

import asyncio
import datetime as dt
import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Any

from ble_client import Device, RealBLEClient, SimulationClient, UNAVAILABLE

SIM = "Simulation Mode"
REAL = "Real BLE Mode"


class AsyncWorker:
    """Execute serialized operations on one long-lived asyncio event loop."""

    def __init__(self, events: queue.Queue):
        self.events = events
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="BLE asyncio", daemon=True)
        self.thread.start()
        self.ready.wait()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.lock = asyncio.Lock()
        self.backend = SimulationClient(self.emit)
        self.ready.set()
        try:
            self.loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            if pending:
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            self.loop.close()

    def emit(self, kind: str, data: Any):
        self.events.put((kind, data))

    async def _perform(self, action, payload):
        async with self.lock:
            try:
                if action == "mode":
                    await self.backend.disconnect()
                    self.backend = (SimulationClient(self.emit) if payload == SIM
                                    else RealBLEClient(self.emit))
                    result = payload
                elif action == "scan":
                    result = await self.backend.scan()
                elif action == "connect":
                    result = await self.backend.connect(payload)
                elif action == "refresh":
                    result = await self.backend.refresh()
                elif action == "disconnect":
                    result = await self.backend.disconnect()
                elif action == "drop":
                    result = await self.backend.simulate_drop()
                else:
                    raise ValueError(f"Unknown action {action}")
                self.emit("done", (action, result, self.backend.connected))
            except Exception as error:
                message = ("Operation timed out. Check Bluetooth and device range."
                           if isinstance(error, TimeoutError)
                           else f"{type(error).__name__}: {error}")
                self.emit("error", (action, message, self.backend.connected))

    def submit(self, action, payload=None):
        return asyncio.run_coroutine_threadsafe(self._perform(action, payload), self.loop)

    def close(self):
        async def shutdown():
            async with self.lock:
                try:
                    await self.backend.disconnect()
                except Exception as error:
                    self.emit("log", f"Shutdown cleanup: {error}")
                finally:
                    self.loop.call_soon(self.loop.stop)
        asyncio.run_coroutine_threadsafe(shutdown(), self.loop)


class SmartwatchApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.worker = AsyncWorker(self.events)
        self.mode = SIM
        self.mode_var = tk.StringVar(value=SIM)
        self.status = tk.StringVar(value="Disconnected")
        self.source = tk.StringVar(value="SIMULATION — all readings are synthetic")
        self.notice = tk.StringVar(value="Scan, select the simulated band, then connect.")
        self.values = {key: tk.StringVar(value="—") for key in (
            "advertised_name", "address", "device_name", "manufacturer", "firmware",
            "battery", "service_count", "heart_rate_status", "bpm", "encoding", "received")}
        self.devices: list[Device] = []
        self.connected = False
        self.busy = False
        self.closing = False
        self.samples = 0
        self._build()
        self._controls()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(75, self._poll)

    def _build(self):
        self.root.title("CSE 317 | Smartwatch BLE Monitor")
        self.root.geometry("960x730")
        self.root.minsize(810, 665)
        self.root.configure(bg="#f1f5f9")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background="#f1f5f9")
        style.configure("TLabel", background="#f1f5f9", foreground="#172b40",
                        font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI", 20, "bold"))
        style.configure("Source.TLabel", font=("Segoe UI", 11, "bold"), foreground="#815300")
        style.configure("BPM.TLabel", background="#e5eef9", foreground="#124780",
                        font=("Segoe UI", 44, "bold"))
        style.configure("HR.TFrame", background="#e5eef9")
        style.configure("HR.TLabel", background="#e5eef9", foreground="#124780")
        style.configure("TButton", padding=7)
        style.configure("Treeview", rowheight=27, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"))

        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Smartwatch BLE Monitor", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="CSE 317 • Data Communication and Computer Networks").pack(anchor="w")
        ttk.Label(outer, textvariable=self.source, style="Source.TLabel").pack(anchor="w", pady=(9, 5))

        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="Mode").pack(side="left", padx=(0, 5))
        self.mode_box = ttk.Combobox(bar, textvariable=self.mode_var, values=(SIM, REAL),
                                     state="readonly", width=19)
        self.mode_box.pack(side="left", padx=(0, 8))
        self.mode_box.bind("<<ComboboxSelected>>", self._switch)
        self.scan_button = ttk.Button(bar, text="Scan", command=lambda: self._start("scan"))
        self.connect_button = ttk.Button(bar, text="Connect", command=self._connect)
        self.disconnect_button = ttk.Button(bar, text="Disconnect", command=lambda: self._start("disconnect"))
        self.refresh_button = ttk.Button(bar, text="Refresh data", command=lambda: self._start("refresh"))
        self.drop_button = ttk.Button(bar, text="Simulate drop", command=lambda: self._start("drop"))
        for button in (self.scan_button, self.connect_button, self.disconnect_button,
                       self.refresh_button, self.drop_button):
            button.pack(side="left", padx=3)

        ttk.Label(outer, text="Nearby devices (strongest RSSI first)").pack(anchor="w")
        table_frame = ttk.Frame(outer)
        table_frame.pack(fill="x", pady=(4, 8))
        self.table = ttk.Treeview(table_frame, columns=("name", "address", "rssi", "hrs"),
                                  show="headings", height=5, selectmode="browse")
        for col, label, width in (("name", "Device", 320), ("address", "Address / ID", 235),
                                  ("rssi", "RSSI (dBm)", 90), ("hrs", "HR advertised", 110)):
            self.table.heading(col, text=label)
            self.table.column(col, width=width, anchor="w", stretch=col in ("name", "address"))
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.table.bind("<<TreeviewSelect>>", lambda _: self._controls())

        ttk.Label(outer, textvariable=self.status, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(outer, textvariable=self.notice, wraplength=770).pack(anchor="w", pady=(2, 7))

        panel = ttk.Frame(outer)
        panel.pack(fill="x")
        details = ttk.LabelFrame(panel, text="Device data (GATT reads)", padding=10)
        details.pack(side="left", fill="both", expand=True, padx=(0, 10))
        details.columnconfigure(1, weight=1)
        fields = (("advertised_name", "Advertising name"), ("address", "Address / ID"),
                  ("device_name", "Device Name"), ("manufacturer", "Manufacturer"),
                  ("firmware", "Firmware"), ("battery", "Battery"),
                  ("service_count", "Services discovered"))
        for i, (key, caption) in enumerate(fields):
            ttk.Label(details, text=caption + ":").grid(row=i, column=0, sticky="nw", padx=(0, 9), pady=2)
            ttk.Label(details, textvariable=self.values[key], wraplength=365).grid(row=i, column=1, sticky="nw", pady=2)
        hr = ttk.Frame(panel, padding=14, style="HR.TFrame")
        hr.pack(side="right", fill="both")
        ttk.Label(hr, text="LIVE HEART RATE (BPM)", style="HR.TLabel").pack(anchor="center")
        ttk.Label(hr, textvariable=self.values["bpm"], style="BPM.TLabel").pack(anchor="center")
        for key in ("heart_rate_status", "encoding", "received"):
            ttk.Label(hr, textvariable=self.values[key], style="HR.TLabel").pack(anchor="center")

        ttk.Label(outer, text="Event log").pack(anchor="w", pady=(10, 3))
        lf = ttk.Frame(outer)
        lf.pack(fill="both", expand=True)
        self.log = tk.Text(lf, height=5, font=("Consolas", 9), bg="#ffffff",
                           fg="#223449", relief="flat", state="disabled", wrap="word")
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._log("Started in Simulation Mode. No physical device data is collected here.")

    def _log(self, message):
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{stamp}] [{self.mode}] {message}\n")
        # Keep the session log bounded.
        if int(self.log.index("end-1c").split(".")[0]) > 500:
            self.log.delete("1.0", "101.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _controls(self):
        idle = not self.busy and not self.closing
        self.mode_box.configure(state="readonly" if idle and not self.connected else "disabled")
        for button, enabled in (
            (self.scan_button, idle and not self.connected),
            (self.connect_button, idle and not self.connected and bool(self.table.selection())),
            (self.disconnect_button, idle and self.connected),
            (self.refresh_button, idle and self.connected),
            (self.drop_button, idle and self.connected and self.mode == SIM),
        ):
            button.configure(state="normal" if enabled else "disabled")

    def _reset_data(self):
        for var in self.values.values():
            var.set("—")
        self.samples = 0

    def _clear_scan(self):
        self.devices.clear()
        self.table.delete(*self.table.get_children())

    def _start(self, action, data=None):
        if self.busy or self.closing:
            return
        self.busy = True
        self.notice.set({"scan": "Scanning for BLE advertisements...", "connect": "Connecting and discovering GATT services...",
                         "refresh": "Reading available GATT characteristics...", "disconnect": "Disconnecting...",
                         "drop": "Simulating an unexpected disconnect...", "mode": "Switching transport..."}[action])
        if action == "scan":
            self._clear_scan()
        if action == "connect":
            self._reset_data()
            self.values["advertised_name"].set(data.name)
            self.values["address"].set(data.address)
            self.status.set("Connecting")
        self._controls()
        self.worker.submit(action, data)

    def _connect(self):
        selection = self.table.selection()
        if selection:
            self._start("connect", self.devices[int(selection[0])])

    def _switch(self, _event=None):
        if self.mode_var.get() != self.mode:
            self._start("mode", self.mode_var.get())

    def _data(self, data):
        for key, value in data.items():
            if key in self.values:
                self.values[key].set(f"{value}%" if key == "battery" and isinstance(value, int) else str(value))

    def _poll(self):
        if self.closing:
            return
        # Process worker events on the Tkinter thread in bounded batches to keep the GUI responsive.
        for _ in range(100):
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._log(payload)
            elif kind == "lost":
                self.connected = False
                self._reset_data()
                self.status.set("Disconnected — connection lost")
                self.notice.set(payload)
                self._log(payload)
            elif kind == "heart_rate":
                if (self.connected or self.status.get() == "Connecting") and not self.closing:
                    self.samples += 1
                    self.values["bpm"].set(str(payload.bpm))
                    self.values["encoding"].set(f"{payload.bits}-bit • sample {self.samples}")
                    self.values["received"].set(dt.datetime.now().strftime("Received %H:%M:%S"))
            elif kind == "error":
                action, message, connected = payload
                self.busy = False
                self.connected = connected
                self.mode_var.set(self.mode)
                if not connected:
                    self._reset_data()
                self.status.set("Connected" if connected else "Disconnected")
                self.notice.set(message)
                self._log(f"{action} failed: {message}")
            elif kind == "done":
                action, result, connected = payload
                self.busy = False
                self.connected = connected
                if action == "mode":
                    self.mode = result
                    self._reset_data()
                    self._clear_scan()
                    self.source.set("SIMULATION — all readings are synthetic" if result == SIM
                                    else "REAL BLE — only actual device data; unavailable fields stay unavailable")
                    self.notice.set("Scan for devices." if result == SIM else "Enable Bluetooth and Share HR on the watch, then scan.")
                    self._log("Transport switched.")
                elif action == "scan":
                    self.devices = result
                    for i, device in enumerate(result):
                        self.table.insert("", "end", iid=str(i), values=(device.name, device.address,
                                           device.rssi, "Yes" if "0000180d-0000-1000-8000-00805f9b34fb" in device.services else "Not advertised"))
                    self.notice.set(f"Found {len(result)} device(s). Select one." if result else "No BLE devices found. Check Bluetooth, range and sharing mode.")
                    self._log(self.notice.get())
                elif action in ("connect", "refresh"):
                    if connected:
                        self._data(result)
                        self.notice.set("Connected. Unavailable fields are not fabricated.")
                        self._log("GATT data processed.")
                    else:
                        self._reset_data()
                        self.notice.set("Connection ended; reconnect to retrieve data.")
                elif action in ("disconnect", "drop"):
                    self._reset_data()
                    if action == "disconnect":
                        self.notice.set("Disconnected cleanly.")
                    else:
                        self.notice.set("Simulated connection drop. Reconnect to continue.")
                    self._log(self.notice.get())
                self.status.set("Connected" if connected else "Disconnected")
            self._controls()
        self.root.after(75, self._poll)

    def _close(self):
        if self.closing:
            return
        self.closing = True
        self.notice.set("Closing: finishing BLE operation and releasing the connection...")
        self._controls()
        self.worker.close()
        self.root.after(100, self._wait_closed)

    def _wait_closed(self):
        if self.worker.thread.is_alive():
            self.root.after(100, self._wait_closed)
        else:
            self.root.destroy()


def main():
    root = tk.Tk()
    SmartwatchApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
