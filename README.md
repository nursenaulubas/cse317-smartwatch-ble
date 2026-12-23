# Smartwatch BLE Monitor — CSE 317

**Course:** CSE 317 — Data Communication and Computer Networks  
**Target:** Xiaomi Smart Band 10  
**Platform:** Windows 11, Python 3.12, Bleak 1.1.1, Tkinter  
**Deadline:** 24 December 2026, 16:00 (Türkiye)

## 1. Aim and scope

The application demonstrates Bluetooth Low Energy (BLE) central-to-peripheral communication, including advertisement discovery, RSSI-based sorting, GATT service discovery, characteristic reads, heart-rate notifications and connection teardown. The PC acts as BLE central and GATT client; a compatible smartwatch acts as BLE peripheral and GATT server.

> **Note on Dual-Mode Design:** This application implements **Real BLE Mode** using `bleak`, targeting the Xiaomi Smart Band 10 through standard BLE GATT services. It also includes **Simulation Mode** for reproducible testing of the connection workflow, GATT data processing, heart rate packet parsing (`0x2A37`), and error and disconnection handling.
>
> Simulation Mode uses synthetic data to validate application functionality independently of physical hardware. Physical device connectivity and model-specific GATT compatibility remain subject to hardware validation.

The application has two deliberately separate modes:

- **Real BLE Mode:** accesses only data actually provided by a connected BLE device via standard Bluetooth SIG characteristics. Xiaomi officially documents a heart-rate sharing feature for Smart Band 10; the exact exposed services and permissions must be confirmed on the physical unit. Battery and Device Information are optional for this application and are not guaranteed on this model.
- **Simulation Mode:** an in-process synthetic peripheral implementing the same client interface and byte decoders. It does not use a radio or make a physical BLE connection. All data is explicitly marked simulated; the simulation firmware is not a claim about Xiaomi firmware.

**Validation status:** offline automated tests passed. No physical Xiaomi Smart Band 10 or Windows BLE adapter was available for this implementation's hardware validation. A physical integration test is still necessary to satisfy the assignment's real-world connection and data-retrieval verification objective.

## 2. Project structure

| File | Responsibility |
|---|---|
| `main.py` | Tkinter GUI, background asyncio event-loop thread, controls and event queue |
| `ble_client.py` | Real Bleak adapter, simulation adapter, shared GATT UUIDs, byte decoders and errors |
| `requirements.txt` | Pinned direct application dependency |
| `test_ble_client.py` | Offline unit and integration-style tests with injected test doubles |
| `README.md` | Design, setup, testing and limitations |
| `.gitignore` | Excludes virtual environments, cache and editor artifacts |

## 3. System architecture and connection lifecycle

```mermaid
flowchart TB
    GUI["Tkinter GUI (main thread)"] -->|"submit coroutine"| Worker["AsyncWorker (asyncio thread)"]
    Worker --> Real["RealBLEClient / Bleak"]
    Worker --> Sim["SimulationClient"]
    Real <-->|"BLE advertising / ATT / GATT"| Band["Compatible smartwatch"]
    Sim -->|"synthetic GATT payloads"| Decode["Shared byte decoders"]
    Real -->|"real GATT payloads"| Decode
    Decode --> Q["Thread-safe event queue"]
    Worker --> Q
    Q -->|"Tkinter after() polling"| GUI
```

1. **Scan:** listen to nearby BLE advertisements for five seconds in Real BLE Mode. Collect advertised name, address, service UUIDs and RSSI in dBm. The simulated scan returns two synthetic entries.
2. **Selection:** sort descending by RSSI (e.g., −45 dBm before −85 dBm). RSSI is a relative signal indicator, not a reliable distance measurement. Missing HR UUID in the advertising packet does not prove its absence from GATT. Select the intended band rather than connecting automatically to an arbitrary nearby device.
3. **Connection:** create a BleakClient with the selected BLEDevice and a disconnect callback. Use a 25-second outer connection timeout. Bleak discovers the available GATT services as part of connection. Log discovered service UUIDs.
4. **Read:** check service and characteristic availability and the read property, then perform bounded asynchronous reads (five seconds per characteristic). Decode text as UTF-8 and Battery Level as an unsigned percentage. A protected, absent, invalid or timed-out value is displayed as Unavailable; it is never replaced with a fictional number.
5. **Notify:** subscribe to Heart Rate Measurement if available and supports notifications (or indications). Bleak performs the subscription. Parse incoming payloads by flags and publish valid measurements via the event queue. Invalid packets are logged and ignored.
6. **Present:** Tkinter polls the thread-safe queue approximately every 75 ms. The GUI never performs blocking BLE operations. A lock serializes commands and prevents simultaneous connects, reads and disconnects. Controls reflect connection and operation state.
7. **Disconnect:** explicitly stop HR notifications where subscribed, disconnect the BLE client, clear displayed readings and allow reconnection. On unexpected disconnect, invalidate the connection immediately and display a recovery message. When exiting, finish the current bounded operation, request cleanup and close the worker loop. The simulation also cancels its notification task.

**Protocol distinction:** GAP defines discovery and connection behavior. ATT handles attribute access; GATT defines how attributes are organized into services and characteristics. A characteristic with the read property may still require authentication or authorization. Standard UUIDs do not mean every device exposes that service or permits access.

## 4. Bluetooth SIG UUIDs and payload formats

Each 16-bit assigned number expands into the Bluetooth Base UUID:
`0000xxxx-0000-1000-8000-00805f9b34fb`.

| Service | Characteristic | Operation | Decoding |
|---|---|---|---|
| Generic Access 0x1800 | Device Name 0x2A00 | Read, if exposed | UTF-8 |
| Device Information 0x180A | Manufacturer Name String 0x2A29 | Read, if exposed | UTF-8 |
| Device Information 0x180A | Firmware Revision String 0x2A26 | Read, if exposed | UTF-8 |
| Battery Service 0x180F | Battery Level 0x2A19 | Read, if exposed | UINT8 (0–100%) |
| Heart Rate Service 0x180D | Heart Rate Measurement 0x2A37 | Notify | Flag-dependent UINT8/UINT16, little-endian |

In Windows, some Generic Access attributes can be hidden by the system. The advertising name remains visible separately and is not incorrectly reported as a successful GATT read.

Heart Rate Measurement starts with a flags byte: bit 0 selects an 8-bit or 16-bit BPM value. Bits 1–2 convey optional sensor contact status; bit 3 indicates a two-byte energy field; bit 4 indicates RR intervals in units of 1/1024 second. For example, `00 4B` decodes as 75 BPM, and `01 2C 01` decodes as 300 BPM (a decoder test vector only). The simulator uses ordinary synthetic values, switches to 16-bit encoding every fifth sample and emits a notification approximately every two seconds. Real hardware controls its own notification frequency.

The application deliberately does not implement proprietary Xiaomi handshakes, encryption keys, step counters or firmware changes. It does not bypass authentication.

## 5. Setup on Windows 11

Install [Python 3.12](https://www.python.org/downloads/) with the Windows Python launcher, pip and Tcl/Tk selected. The standard Windows Python installer includes Tkinter. Real BLE Mode additionally requires a functioning Bluetooth LE adapter and Windows Bluetooth enabled.

Extract the project and open PowerShell inside the directory containing main.py. Then run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m tkinter
.\.venv\Scripts\python.exe main.py
```

The Tkinter command opens a small diagnostic window; close it before running the application. These commands avoid PowerShell execution-policy issues by using the virtual environment's interpreter directly. Simulation can run without a Bluetooth adapter; the Bleak import is deferred until real mode is used.

### Simulation demonstration

1. Launch the program; Simulation Mode is selected by default.
2. Click **Scan**, select **Xiaomi Smart Band 10 (simulated)** and click **Connect**.
3. Observe synthetic device name, manufacturer, firmware, initial battery percentage (87%) and four simulated services.
4. Wait 12 seconds to observe successive heart-rate values, timestamps and both HR encodings.
5. After approximately 30 seconds of receiving notifications, click **Refresh data**. The synthetic battery decreases by one percentage point after every 15 notifications.
6. Click **Simulate drop**, verify the disconnected status and cleared values, and reconnect.
7. Click **Disconnect**; ensure the notification stream stops. Switch modes only while disconnected. Close the window to release resources.

### Physical Xiaomi Smart Band 10 (pending hardware verification)

1. Charge the band. Complete manufacturer's normal first-time setup in Mi Fitness if required by its firmware. No proprietary key is needed by this program.
2. On the band's app list, open **Settings → Share HR → Turn on**. On a Turkish-language band the option is **Ayarlar → HR Paylaş → Aç** (wording can vary with firmware).
3. Wear the band and keep it close to the PC. Turn on Windows Bluetooth. If the phone or another app holds an exclusive connection, temporarily disconnect that client or disable phone Bluetooth after setup; do not factory reset without need.
4. Launch the monitor, choose **Real BLE Mode**, click **Scan** and select the actual band based on its observed name and identity. Connect and check the event log for the discovered service UUIDs.
5. Wait for actual HR notifications. A successful subscription is not proof of data receipt: verify that multiple real values and timestamps appear.
6. Refresh data. Record whichever optional characteristics are actually readable. If the band requests normal system pairing/authentication, follow the supported Windows/device prompt if appropriate; the app does not force pairing or implement proprietary authentication.
7. Disconnect, reconnect, repeat the test, and close the program. Disable HR sharing on the band when finished.

Troubleshooting:

| Symptom | Action |
|---|---|
| No device found | Enable Bluetooth and Share HR; ensure the band is in range; rescan |
| Connection fails/times out | Close competing clients; check adapter and Windows driver; retry |
| Missing Battery or Device Information | Check the discovery log; mark unavailable rather than assume support |
| HR service missing / no actual notification | Re-enable Share HR; check band activity, firmware and competing clients; reconnect |
| Unexpected disconnect | Return within range, scan and reconnect |
| Bluetooth permission or access denied | Check the OS/device access settings; use supported pairing only |
| Simulation works; real mode fails | The software simulation does not establish physical interoperability; record the cause |

## 6. Testing and results

To reproduce the offline suite:

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

The suite uses the Python standard library and no real BLE radio. It covers:
- UINT8/UINT16 HR decoding, contact, energy/RR, malformed packets, battery and UTF-8.
- RSSI ordering; simulated scanning, reads, repeated notifications, disconnect, loss and reconnect.
- Real adapter control flow with injected fake scanner/client, characteristic discovery/read/notify, simulated failures and cleanup.
- Background asyncio worker scan, connect and shutdown.

**Observed result (23 December 2026):** all 14 automated tests passed in the development environment (Python 3.12 on Linux). Python sources compiled successfully. The actual Tkinter window, Windows WinRT backend, radio behavior and Band 10 were not exercised by these automated tests.

| Acceptance test | Expected result | Status |
|---|---|---|
| Decoder regression tests | Correct values and safe rejection of malformed payloads | PASS — automated |
| Simulated scan/connect/read | Synthetic data only, sorted discovery | PASS — automated |
| Simulated HR and lost connection | Notifications stop on disconnect; reconnect works | PASS — automated |
| Real adapter with test doubles | Read optional services and recover from errors | PASS — automated, mocked |
| Async worker cleanup | Worker thread terminates | PASS — automated |
| GUI visual/manual demonstration | Controls and readings display correctly | Pending manual Windows test |
| Real Band 10 advertising, connection and discovery | Actual watch connects; actual services logged | Not tested — hardware required |
| Real Band 10 data retrieval | Actual readable data or real HR values received | Not tested — hardware required |
| Repeated physical connection and teardown | No stale connection or readings | Not tested — hardware required |

For a physical test, record watch model/firmware, Windows version, date, advertised name (redact the address if publishing), found service UUIDs, characteristic values or failure messages, and a screenshot of successive actual HR notifications. Do not label simulated or mocked data as measurements from a physical band. Obtain instructor approval if substituting a simulation for physical hardware testing.

## 7. GitHub publication

Install Git and [GitHub CLI](https://cli.github.com/) on Windows. In PowerShell, from the project folder:

```powershell
git init -b main
git add .
git commit -m "Implement dual-mode BLE smartwatch monitor"
gh auth login
gh repo create cse317-smartwatch-ble --public --source=. --remote=origin --push
gh repo view --json url --jq .url
```

If Git requests an identity, configure your own name and GitHub-associated email with git config before committing. Choose GitHub.com, HTTPS, and browser authentication when prompted. The final command prints your actual repository URL; share that URL with the instructor. 

## 8. Assignment objective mapping

| Objective | Evidence |
|---|---|
| Plan BLE connection | Architecture, lifecycle and UUID table above |
| Implement Bluetooth connection | RealBLEClient using Bleak; AsyncWorker |
| Retrieve/display information | GATT reads, HR decoder, notification subscription and GUI |
| Test/confirm | 14 passing offline tests; physical acceptance test is pending |
| GitHub upload | Exact repository publication commands; student must run them |

## 9. Technical references

- Xiaomi. [Xiaomi Smart Band 10 FAQ — Share HR](https://www.mi.com/global/support/faq/details/KA-579104/).
- Bluetooth SIG. [Heart Rate Profile and characteristic payload overview](https://www.bluetooth.com/blog/part-2-the-wheels-on-the-bike-are-bluetooth-smart-bluetooth-smart-bluetooth-smart/).
- Bluetooth SIG. [Assigned Numbers](https://www.bluetooth.com/specifications/assigned-numbers/).
- Bleak. [Client API](https://bleak.readthedocs.io/en/stable/api/client.html) and [Scanner API](https://bleak.readthedocs.io/en/stable/api/scanner.html).
- PyPI. [Bleak 1.1.1](https://pypi.org/project/bleak/1.1.1/).
- Python. [Tkinter threading model](https://docs.python.org/3.12/library/tkinter.html#threading-model).
- GitHub CLI. [gh repo create](https://cli.github.com/manual/gh_repo_create).

