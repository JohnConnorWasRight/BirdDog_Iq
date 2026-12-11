# Bird Dog

Bird Dog is a standalone, read-only diagnostic console for data center PLC commissioning and operations. It runs on the computer in front of you. Diagnostics are ordinary Python: rung and interlock traces, alarm and permissive scans, live-tag comparisons, code search, and a plain-English field summary. There is no model and no call off the machine.

It covers chillers, CRAHs and CRACs, generators, ATS and switchgear, UPS, and EPMS/BMS. It does not download, force, or write to a controller. A person still makes the edit in the vendor's programming software.

Nothing is loaded until you import an export or connect a PLC. An optional offline sample (a chiller / ATS / generator permissive interlock, in seven vendor exports) is there for checks with no controller on the network. It is labeled as a sample and it is not a live plant.

Exports larger than 1.5 MB, IF conditions longer than 8000 characters, and a single IF that writes more than 64 coils are refused with an error on the page.

The install is a virtualenv and the Python standard library plus FastAPI. A field laptop does not need a GPU, a model download, or a network connection after the packages are on disk.

## Install on a computer (Mac, Windows, Linux)

Python 3.11 or newer is required. The running process is a small local web server, a SQLite file, and the parsers. Optional PLC packages are only needed when you read a live controller.

### Mac, including a Mac mini

```bash
chmod +x scripts/install_mac.sh scripts/run_mac.sh
scripts/install_mac.sh
scripts/run_mac.sh
```

Open the page on this computer, port 4747.

To start it at login, after the install:

```bash
sed "s|__BENCH_ROOT__|$PWD|g" scripts/com.bench.plc.plist > ~/Library/LaunchAgents/com.bench.plc.plist
launchctl load ~/Library/LaunchAgents/com.bench.plc.plist
```

### Windows

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_win.ps1
scripts\run_win.bat
```

Or double-click `install-and-run.bat`. It creates `.venv`, installs Bird Dog, and starts the page on port 4747.

### Linux

```bash
chmod +x scripts/install_linux.sh scripts/run_linux.sh
scripts/install_linux.sh
scripts/run_linux.sh
```

To run it as a service:

```bash
sed "s|__BENCH_ROOT__|$PWD|g" scripts/bench.service | sudo tee /etc/systemd/system/bench.service
sudo systemctl enable --now bench.service
```

### Docker

```bash
docker compose up --build
```

The container publishes port 4747. Stop it with `docker compose down`. Data lives in `./data` on the host.

### Air-gapped computer

Build the bundle on a machine of the same kind that still has a package index (a Mac for a Mac mini, Windows for a Windows PC, Linux for a Linux box). Wheels match that operating system. The bundle does not include a model runtime.

```bash
scripts/build_offline_bundle.sh
```

On Windows:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_offline_bundle.ps1
```

Copy `dist/plc-bench-offline.tar.gz` (or the `.zip` on Windows) to the air-gapped computer, unpack it, and run the install script for that system. The install sees the `wheels` folder and uses `pip install --no-index`, so it does not contact the network. Optional PLC packages (pylogix, python-snap7, asyncua, pymodbus, fastmcp, acd-tools) are already in the bundle.

## What you do on the page

With no program loaded, the workspace is a three-step start: load an export or the optional offline sample, optionally open the read-only plant connection, then run a diagnostic.

The status row shows the PLC, the loaded program, deterministic diagnostics, and the historian. Light, dark, and high-contrast modes stay on this browser.

Diagnostics are code:

- trace why an output or permissive is off, or why a latch is sealed
- list active alarms, trips, and holding permissives from tag names and values
- compare output coils with the logic evaluated from the latest values
- search routine text
- write a field status summary for a general-contractor handoff

Each result shows the read-only tool evidence: tag values, rung numbers, and historian timestamps. A rung trace is labeled as not a model answer.

The same reads are available as tools:

- `list_programs_and_routines`
- `search_plc_code`
- `read_routine`
- `find_tag_references`
- `list_live_tags`
- `read_live_tags`
- `query_tag_history` (a parameterized SQL time window on the local historian)

The plant-connection drawer saves a host and protocol without editing TOML by hand. Test reachability opens a TCP socket and closes it. Nothing is written. Rockwell uses EtherNet/IP (`logix` / pylogix, or `plctag`). Siemens uses S7comm or OPC UA. Schneider and CODESYS use Modbus TCP or OPC UA.

Restart is not required after saving a connection from the page. `bench.toml` is updated next to the process when the page can see that path.

## Firmware and offline upgrades

The firmware drawer shows the running version, build, Python, platform, uptime, and which optional read drivers are installed. It does not contact the network.

Upload a `.zip`, `.tar.gz`, `.tgz`, or `.whl` from this computer. Bird Dog computes the SHA-256, checks an optional expected checksum, and validates a `manifest.json` (`product` must be `bird-dog` or `plc-bench`) or a `plc-bench` wheel metadata record. Unsafe archive paths are refused. A verified package is staged under `data/upgrades`.

Apply and roll back update the local ledger only. Bird Dog does not execute the archive and does not write to a PLC. A wheel shows the offline `pip install --no-index` command for you to run yourself, then restart.

Download a diagnostics zip or an update manifest from the same drawer when you need to carry status to another air-gapped site.

## One-command run from a checkout

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/bench
```

On Windows, create the venv with `py -3 -m venv .venv` and run `.venv\Scripts\bench`.

```bash
.venv/bin/bench load path/to/export.L5X
```

## Program import

Drop an export on the page, or load one from the command line. Files over 1.5 MB are refused before they are parsed.

| Vendor | Formats |
| --- | --- |
| Rockwell ControlLogix / CompactLogix | `.L5X`. Optional `.ACD` with `pip install -e '.[acd]'`, then `bench load file.ACD`. If that library cannot recover routines, export L5X from Studio 5000. The page cannot read a binary ACD. |
| Siemens S7-1200 / 1500 / 300 / 400 (TIA Portal) | IEC 61131-3 SCL or Structured Text (`.scl`, `.st`), and TIA Portal SimaticML XML block exports (`.xml`). |
| Schneider Electric Modicon M340 / M580 / M221 / M241 / M251 / M262 | EcoStruxure Control Expert XML (`.XEF` / `.ZEF`), PLCopen XML, Structured Text (`.st`). |
| CODESYS V3.5+ | PLCopen XML, Structured Text (`.st`), and `.exp`. |

Ladder is read as NeutralText (`XIC`, `XIO`, `OTE`, `OTL`, `OTU`, and parallel branches). Structured Text is read as `IF … THEN tag := TRUE` (a coil when the `ELSE` clears it, a latch when it does not) and `IF … THEN tag := FALSE` (an unlatch).

The optional sample lives in `bench/samples/chiller_permissive.*`. Load it from the page when you have no PLC. It is the same interlock in each vendor's export: a generator run latch stays sealed after the ATS returns to utility, and the chiller permissive stays off until reset.

## Live tags

You can set the driver on the page, or in `bench.toml`. Copy `bench.toml.example`. The page only accepts a host name or IP and the protocols listed above.

The process polls about every two seconds when a driver is configured, stores a sample only when the value moves by more than `deadband`, and drops samples older than `retention_days`. Each browser keeps its own SQLite file under `data/sessions`. `bench load` and `bench mcp` use `data/bench.db`.

### Rockwell (EtherNet/IP)

```bash
.venv/bin/pip install -e '.[rockwell]'
```

`logix` uses pylogix (Apache-2.0) and reads controller tags by the names in the L5X. For the libplctag wrapper (MPL-2.0), install the `plctag` package yourself and choose `plctag` on the page. Reads only.

### Siemens (OPC UA or S7comm)

OPC UA is the better path on an S7-1200 or S7-1500 that already serves it. PUT/GET is a fallback: enabling it weakens CPU protection, and it cannot read optimized data blocks. Use a non-optimized DB if you take the S7comm path.

```bash
.venv/bin/pip install -e '.[opcua]'    # asyncua, LGPL-3.0, optional
# or
.venv/bin/pip install -e '.[siemens]'  # python-snap7, MIT, pure Python
```

Use `python-snap7` 3.2 or newer (`from s7 import Client`). That release is pure Python and MIT. Do not link the older Snap7 C++ library, which is LGPL-3.0.

Map each tag on the page, for example `Gen_Run_Latch = DB10.DBX0.0` or `Gen_Run_Latch = ns=3;s=Gen_Run_Latch`.

### Schneider Electric (Modbus TCP or OPC UA)

```bash
.venv/bin/pip install -e '.[modbus]'   # pymodbus, BSD-3-Clause
```

Modbus addresses look like `coil:0`, `discrete:10`, `holding:4`, and `input:2`.

### CODESYS V3.5+ (OPC UA or Modbus TCP)

Point the tag map at the symbols in the PLCopen or `.exp` export, then choose `opcua` or `modbus`.

## Other local clients

The same read-only tools are available over MCP for a program on this computer:

```bash
.venv/bin/pip install -e '.[mcp]'
.venv/bin/bench mcp
```

FastMCP is Apache-2.0. `bench mcp` reads `data/bench.db`, the file `bench load` writes. The web page uses the per-browser session files instead.

Anything that is not one of the seven read tools, including a write, is refused and written to the audit log. Each tool is limited to 60 calls a minute by default (`rate_limit` in `bench.toml`). The audit log keeps the last 500 calls in that browser's session file.

## Binding the page

The default listen address is loopback port 4747, which is only this computer. On the plant PC, bind the process NIC explicitly:

```bash
.venv/bin/bench --host 192.168.1.50 --port 4747
```

Do that only on the process VLAN. State-changing requests from another site are refused.

## Tests

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

The tests parse every vendor sample, trace the chiller permissive, exercise the read-only drivers with stand-in clients, run the deterministic diagnostics, check the firmware ledger, and check the page, the connection form, and cross-site rejection. Optional PLC packages are not required.

## Licenses

The core is MIT. The default install (`pip install .`) pulls FastAPI (MIT) and uvicorn (BSD). SQLite is in the Python standard library. These stay out of the default install:

| Extra | Package | License | Use |
| --- | --- | --- | --- |
| `rockwell` | pylogix | Apache-2.0 | EtherNet/IP reads |
| (install yourself) | plctag | MPL-2.0 | libplctag EtherNet/IP reads |
| `siemens` | python-snap7 ≥ 3.2 | MIT | S7comm reads. Avoid the older LGPL Snap7 C++ build. |
| `opcua` | asyncua | LGPL-3.0 | OPC UA reads. Optional so the core can stay permissive. |
| `modbus` | pymodbus | BSD-3-Clause | Modbus TCP reads |
| `mcp` | fastmcp | Apache-2.0 | MCP tools for a local client |
| `acd` | acd-tools | Apache-2.0 | Best-effort `.ACD` open |

Do not add jvalenzuela/l5x, Grafana, TDengine, or another GPL or AGPL dependency if you want to keep the core commercially usable. asyncua is the one copyleft extra, and only the OPC UA extra imports it.
