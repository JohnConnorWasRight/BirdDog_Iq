# Bird Dog

Bird Dog is a local, read-only agent for data center PLC commissioning and operations. It runs on the computer in front of you, talks to a local Ollama model, and shows each tool call while it inspects a real controller export, live tags, and the historian on this machine.

It covers chillers, CRAHs and CRACs, generators, ATS and switchgear, UPS, and EPMS/BMS. It does not download, force, or write to a controller. A person still makes the edit in the vendor's programming software.

Nothing is loaded until you import an export or connect a PLC. An optional offline sample (a chiller / ATS / generator permissive interlock, in seven vendor exports) is there for parser checks with no controller on the network. It is labeled as a sample and it is not the app.

Exports larger than 1.5 MB, IF conditions longer than 8000 characters, and a single IF that writes more than 64 coils are refused with an error on the page.

## Install on a computer (Mac, Windows, Linux)

The install script creates a virtualenv, installs Bird Dog (the `plc-bench` package), and then checks for [Ollama](https://ollama.com). If Ollama is missing it offers to install it when you are at the keyboard, or prints the exact next step when you are not. While the computer is online it pulls `qwen2.5-coder:7b`. Use `qwen2.5-coder:14b` when the machine has the memory. After that, the agent runs with the network disconnected.

Python 3.11 or newer is required. 16 GB is tight for a 7B coder model. 24 GB is more comfortable. 32 GB is a better fit next to the 14B model, the historian, and a browser.

### Mac, including a Mac mini

```bash
chmod +x scripts/install_mac.sh scripts/run_mac.sh
scripts/install_mac.sh
scripts/run_mac.sh
```

Open http://127.0.0.1:4747.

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

Skip the Ollama step with `PLC_BENCH_SKIP_OLLAMA=1`. Force the installer with `PLC_BENCH_INSTALL_OLLAMA=1`. Pick a different model with `OLLAMA_MODEL=qwen2.5-coder:14b`.

### Docker

```bash
docker compose up --build
```

The container publishes port 4747. Stop it with `docker compose down`. Data lives in `./data` on the host. Ollama stays on the host; the native install above is the path that chats with a local model.

### Air-gapped computer

Build the bundle on a machine of the same kind that still has internet (a Mac for a Mac mini, Windows for a Windows PC, Linux for a Linux box). Wheels match that operating system. Pull the model before you disconnect.

```bash
ollama pull qwen2.5-coder:7b
scripts/build_offline_bundle.sh
```

On Windows:

```powershell
ollama pull qwen2.5-coder:7b
powershell -ExecutionPolicy Bypass -File scripts\build_offline_bundle.ps1
```

Copy `dist/plc-bench-offline.tar.gz` (or the `.zip` on Windows) to the air-gapped computer on a USB stick, unpack it, and run the install script for that system. The install sees the `wheels` folder and uses `pip install --no-index`, so it does not contact the network. It does not try to download Ollama or a model. Optional PLC packages (pylogix, python-snap7, asyncua, pymodbus, fastmcp, acd-tools) are already in the bundle.

## What you do on the page

The status row shows Ollama, the model picker (from the models installed in local Ollama), the PLC, the loaded program, and the historian.

If Ollama is not running, the page says so and lists the install and `ollama pull` steps. It does not invent an answer. You can still open the parsed logic and tags, and run a rung trace that is labeled as not a model answer.

Ask a question in the chat. The agent calls read-only tools and each call, with the evidence it returned, is shown in the transcript:

- `list_programs_and_routines`
- `search_plc_code`
- `read_routine`
- `find_tag_references`
- `list_live_tags`
- `read_live_tags`
- `query_tag_history` (a parameterized SQL time window on the local historian)

The PLC panel saves a host and protocol without editing TOML by hand. Test reachability opens a TCP socket and closes it. Nothing is written. Rockwell uses EtherNet/IP (`logix` / pylogix, or `plctag`). Siemens uses S7comm or OPC UA. Schneider and CODESYS use Modbus TCP or OPC UA.

Restart is not required after saving a connection from the page. `bench.toml` is updated next to the process when the page can see that path.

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

`logix` uses pylogix (Apache-2.0) and reads controller tags by the names in the L5X. For the libplctag wrapper (MPL-2.0), install the `plctag` package yourself and choose `plctag` on the page. The agent only calls read.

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

## Ollama

The agent talks only to loopback (`http://127.0.0.1:11434` unless `bench.toml` or `OLLAMA_HOST` names another loopback URL). The model picker lists whatever `/api/tags` returns. Preferred models, when they are installed, are `qwen2.5-coder:14b` and then `qwen2.5-coder:7b`.

```bash
ollama pull qwen2.5-coder:7b
```

## Other local clients

The same read-only tools are available over MCP:

```bash
.venv/bin/pip install -e '.[mcp]'
.venv/bin/bench mcp
```

FastMCP is Apache-2.0. `bench mcp` reads `data/bench.db`, the file `bench load` writes. The web page uses the per-browser session files instead.

Anything that is not one of the seven read tools, including a write, is refused and written to the audit log. Each tool is limited to 60 calls a minute by default (`rate_limit` in `bench.toml`). The audit log keeps the last 500 calls in that browser's session file.

## Binding the page

The default listen address is `127.0.0.1:4747`, which is only this computer. On the plant PC, bind the process NIC explicitly:

```bash
.venv/bin/bench --host 192.168.1.50 --port 4747
```

Do that only after Wi-Fi is off and that address is the process VLAN. State-changing requests from another site are refused.

## Tests

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

The tests parse every vendor sample, trace the chiller permissive, exercise the read-only drivers with stand-in clients, run the Ollama tool loop against a fake local Ollama server, and check the page, the connection form, and cross-site rejection. Optional PLC packages are not required.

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
