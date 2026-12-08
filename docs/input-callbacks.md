# `input.exe` callback baseline (v1) — historical

> **Removed.** The executable callback transport (`input.exe`, `hm-input`, `src/input.py`, `src/hm/input.py`) and the `cli.path` entrypoint have been removed. Recordings must send callbacks through the always-on HTTP API. See [GET/XML playback callbacks](input-http.md). This document is retained only as the pre-migration baseline used to identify and convert legacy callbacks.

Macro Recorder used to call `input.exe` to send results **back** to HeroMiner. The completion signal that unblocks playback is a SQLite playback result. A process exit, a state write alone, or an HTTP response alone is not equivalent to that result.

The remainder of this document describes the historical baseline and the inventory used to migrate the deployed recording pack.

**Scope:** Python behavior at `1cba47d916b6cbe8ffab2cf14de003d7c6244774` and a static inventory of the local `data/1440x900` recordings. The packaged configuration points to `Z:\data\1440x900` by default; that volume was unavailable for comparison. Deployed pack identity and enabled actions are **unconfirmed**. [Compare a deployment with v1](#verify-a-deployment) before using this as its migration checklist.

## From installer to callback

1. [`build.nuitka.sh`](../build.nuitka.sh) compiles [`src/input.py`](../src/input.py) → `hm.input.main` as a standalone distribution, `release/input.dist/input.exe`, including `hm.result`, `hm.utils`, and `config/cli.env` as `.env`. The build signs the payload, archives the distribution, and signs a 7-Zip self-extractor named **`release/input.exe`**. [`config/sfx.txt`](../config/sfx.txt) extracts and runs **`C:\hm\cli\input.exe`**, the executable recordings use. `cli.exe` is the separate onefile daemon launcher. Source installs expose `hm-input` and `hm` respectively in [`pyproject.toml`](../pyproject.toml).
2. [`run.cmd`](../scripts/run.cmd) and [`run-dev.cmd`](../scripts/run-dev.cmd) clean the application directory, run the installer, set `HM_ENTRYPOINT_PATH`, and launch `cli.exe daemon start`. On driver initialization, [`write_action_config`](../src/hm/driver/macrorecorder.py) loads `cli.path` via [`JSONConfig`](../src/hm/driver/config.py): SQLite hash `config_data` first, then `APP_ACTIONS_CONFIG_DIR`, then the [packaged default](../src/hm/config/cli.path). It saves to SQLite and writes the path into the session cache. The assignment from `APP_ACTIONS_ENTRYPOINT_PATH` is commented out: changing the environment variable alone does not override this file. The default packaged cache is `Z:\share\session`; both processes must see the same cache and the same `PROFILE_DIR` (default `profile` beside the executable). See [`settings.py`](../src/hm/settings.py).
3. [`play_action`](../src/hm/driver/macrorecorder.py) writes run-input files, polls once for stray events, registers a one-time `macro_result` handler, then starts `MacroRecorder.exe -play <recording>.mrf`. Shared recordings and legacy direct calls are indexed below. For example, the result helpers contain `result|1` or `result|0` and reference `return.mrf`; that recording contains a `noresponse` branch, `cli.path`, and `result action -a "{#get result}"`. `output.mrf` contains the generic `output_write` forwarding path, used for non-completion callbacks.
4. The driver polls roughly every 250 ms until the handler receives a non-`None` result, or terminates the recorder on timeout (`start()` uses `HM_DRIVER_PLAY_TIMEOUT`, default 700 seconds). The SQLite ledger stores the terminal result atomically with the run state and is scoped to the run token.

### Command-line interface

```text
C:\hm\cli\input.exe result action -a "0"
hm-input result stats --args status last-battle victory
```

[`hm.input`](../src/hm/input.py) takes `package`, a positional method or `--method`, optional `--classname`, and zero or more **strings** following `-a`/`--args`. It also parses `--log-file` and `-v`/`--verbosity` (0–4, default 3); the logger is initialized before argument parsing. Non-`None` arguments are exported as `HM_*`. [`run_package`](../src/hm/utils/service.py) imports `hm.<package>` and calls the named attribute, or looks it up on the named class without constructing an instance. The executable can thus address more than the callback contract below; this is not a list of methods to expose by reflection over HTTP.

Normal dispatch prints the function return value. Dispatch errors are generally logged and return `False`. `sys.exit(r and 0 or 1)` yields **1** even after a successful call (`--help` exits through argparse). A macro outcome of `0`, zero event listeners, and SQLite reporting an overwritten field are three different conditions; none alone means a callback failed.

## Result operations: observable contract

Sources: [`hm.result`](../src/hm/result.py), [`session`](../src/hm/utils/session.py), [`store`](../src/hm/utils/store.py), and [`events`](../src/hm/utils/events.py). Effects in each row are in execution order; terminal playback results are transactional, other effects are not. The channel name is the event name. SQLite events store JSON data; the listener unpacks lists as positional arguments. Plain values and hash fields below are JSON-encoded. An undated hash is named `<set>`; a daily hash is `<set>:YYYY-MM-DD` (host local date), with expiry refreshed to 48 hours on each write.

| `result` method and CLI arguments | State and event in order | Printed return on normal dispatch |
|---|---|---|
| `action [value=1]` | Convert numeric text to integer; store `macro_result`, then publish `macro_result [value]` and set the terminal playback result. | Event row id |
| `out name data` | `out [name,data]`, then store `name`; numeric text stays a string. | SQLite result |
| `incr name [amount=1] [set=status]` | Numeric text only: `incr [name,integerAmount,set]`, then read/modify/write daily field `name` (missing or unparsable starts at 0). | SQLite hash result, not the new count; `False` for nonnumeric input |
| `day [set=status] key value …` | Write parsed pairs to daily hash, then `daily [set,pairs]`. | Number of distinct fields processed |
| `stats [set=status] key value …` | Write parsed pairs to undated hash, then `stats [set,pairs]`. | Number of distinct fields processed |
| `append set entry word …` | Read undated field (default empty), append the words joined with spaces, with **no** space before the first word. Write field, then `append [set,entry,[words…]]`. | SQLite hash result; `False` if entry missing |
| `complete name [set=status]` | `complete [name,set]`, then set daily field `completed_<name>` to local timestamp `YYYY-MM-DD HH:MM:SS`. | SQLite hash result |
| `file filename value …` | `file [pairs]`, then overwrite each named cache file as text. An empty string writes a newline. | Count of nonempty writes |
| `file_b64 filename value …` | `file_img [pairs]` with encoded values, then base64-decode and pass bytes to the same text writer. File contains Python `str(bytes)`, **not binary content**. | Count of nonempty writes |
| `menu name [value=1]` | `menu [name,originalString]`, then convert numeric text and write undated hash `menu`, field `name`. | SQLite hash result |

For `day`, `stats`, `file`, and `file_b64`, `_get_arg_pairs` requires an even number of trailing tokens, converts numeric values to integers, and applies `value.encode('utf-8').decode('unicode_escape')` to other values. Duplicate keys keep the last value. `append` does not apply that decoder. SQLite hash writes return `1` for a new field and `0` for an overwrite. For `day`/`stats` the result counts fields processed regardless of that distinction.

### Parity examples

Expected effects from the implementation, suitable for comparison with a future transport. Values below are shown **after JSON decoding**; event examples show `channel: data`. Each case starts with the stated precondition and an otherwise empty namespace.

| Arguments following `result` | Expected state or file content | Expected publication |
|---|---|---|
| `action -a 0` | `store.get_value("macro_result")` → integer `0`; the waiting driver receives `0`. | `macro_result: [0]` |
| `out -a is_on_main_screen 0` | `store.get_value("is_on_main_screen")` → string `"0"`. | `out: ["is_on_main_screen","0"]` |
| `day -a status tower-level 01` | `daily("status").get("tower-level")` → integer `1`; expiry ≈ 172800 s. | `daily: ["status",{"tower-level":1}]` |
| `append -a hero skins red blue`, starting with `hero.skins = "base"` | `status("hero").get("skins")` → `"basered blue"`; return `0` on overwrite. | `append: ["hero","skins",["red","blue"]]` |
| `file -a position.txt 12x34` | `<cache>/position.txt` contains exactly `12x34`, no final newline. | `file: [{"position.txt":"12x34"}]` |
| `file_b64 -a sample.bin SGk=` | `<cache>/sample.bin` contains the five text characters `b'Hi'`. | `file_img: [{"sample.bin":"SGk="}]` |

[`tests/test_input.py`](../tests/test_input.py) supplies existing integration assertions for `complete`, `day`, `stats`, `append`, and `file`; [`tests/test_events.py`](../tests/test_events.py) checks delivery of `"x"` and integer `0`. They are opt-in live tests. [`scripts/test-release.sh`](../scripts/test-release.sh) checks SFX integrity, extraction, and `--help`, not the callback side effects.

## Macro inventory v1

| File | How to use it |
|---|---|
| [recordings.csv](macro-inventory/v1/recordings.csv) | One row per `.mrf`: pack-relative path, SHA-256 over the entire binary, result method literals, shared-helper names, and entrypoint markers. Includes files with no hits and duplicate content at different paths. |
| [callback-sites.csv](macro-inventory/v1/callback-sites.csv) | Filter `kind=result` for command candidates; `kind=entrypoint` for `cli.path` or hard-coded executable candidates; `kind=helper` for shared-helper references; `match=daily` for discrepancies. Each row gives the containing string, its byte offset in that exact recording, and enablement status. A single string can match more than one category. |

The snapshot covers **189 recordings**, **121** with indexed evidence, and **307** evidence rows. The remaining 68 can still reach callbacks through nested recordings. [The scanner](../scripts/inventory-input.py) indexes printable ASCII runs encoded as UTF-16LE. It looks for the listed result methods plus `daily`, known entrypoint names, six named helpers, and `result_endpoint`; it does not parse instructions, follow all nested recordings, expand variables, or inspect assets/backups. In particular, a `result …` literal may be data passed to `output.mrf`, a command in an executable action, or a notification. `enabled=unknown` means no recorder/editor evidence of that action's state. Absence of a literal is not proof of absence at runtime.

| Evidence in v1 | Distinct recordings (counts overlap) |
|---|---|
| Shared-helper reference | `return.mrf` 56; `output.mrf` 30; `result-true.mrf` 37; `result-false.mrf` 36; `set_complete.mrf` 6; `config.mrf` 1 |
| Entrypoint string | `cli.path` 13; `cli.exe` 16 (including `M:\app` and `Z:\app` paths); literal `input.exe` 0 |
| Result command string | `stats` 22; `daily` 12; `file` 9; `complete` 7; `day` 3; `action` 2; `append` 2; `out` 1; `incr` 1; `menu` and `file_b64` 0 |

`config.mrf` contains two API base URL literals and a `/result?` endpoint template. `return.mrf` contains a query against `result_endpoint`. Neither establishes an enabled HTTP callback: [`WebServer`](../src/hm/web/__init__.py) registers `/heroes`, `/tasks`, and `/configuration`, but no `/result` route. The daemon uses the [Socket.IO subclass](../src/hm/web/websocket_server.py) of that same Flask app.

### The `daily` discrepancy

There are **22 `result daily` literals in 12 recordings**. `hm.result.daily` resolves to the imported session factory `daily(entry="status")`, which returns a manager; `hm.result.day` is the actual writer, and its **event** is named `daily`. The observed multi-argument `daily` forms cannot invoke the writer. Inspect each action in the editor before translating it:

| Token shape after `daily -a` | Sites | Question to resolve |
|---|---:|---|
| `status "guild-disabled" 1` | 1 | Matches the writer's set/key/value shape. Confirm the intended daily write. |
| `hero-err not-available` or `hero-err {#get hero-err}` | 16 | Only key/value appear after expansion as intended by the text; confirm the set and whether the legacy `cli.exe` steps are enabled. |
| `season_events "…"` | 3 | Confirm the destination set and preservation of the pipe-separated value. |
| `tower-level …` or `tower-disabled …` | 2 | Compare the old `tower/collect-points.mrf` with the explicit `day -a status …` literals in `lobby/tower/collect-points.mrf`. |

## Verify a deployment

The authoritative pack for a particular daemon is its effective `APP_ACTIONS_DIR`: `HM_DATA_DIR` (default `<HM_DIR>/data`) joined with `HM_RESOLUTION` (default `1440x900`). Verify those values on the running host/account, including its loaded `.env` and drive mappings. This repository does not track the local `.mrf` binaries. A backup archive, source revision, or matching resolution alone does not identify the deployed pack.

From the repo root, using project Python (standard library only):

```powershell
# Default: verify the local pack against v1, without writing anything.
python scripts/inventory-input.py
# On the deployment host, substitute the effective pack path.
python scripts/inventory-input.py 'Z:\data\1440x900' --check docs/macro-inventory/v1
```

Exit `0` means all recording paths, file digests and extracted evidence match. A missing, changed or additional recording fails comparison. If different, create a **new** directory and compare by path and digest; keep v1 as the pre-migration reference:

```powershell
python scripts/inventory-input.py 'Z:\data\1440x900' --write docs/macro-inventory/v2
git diff --no-index -- docs/macro-inventory/v1/recordings.csv docs/macro-inventory/v2/recordings.csv
```

Record the host/pack identifier, effective path, comparison result and recorder version alongside the reviewed snapshot. In Macro Recorder, inspect matching executable actions, helper calls, and the `noresponse`/HTTP branches on that pack. Record findings separately from the generated CSV using **recording SHA-256 + byte offset**, editor step/label, enabled/disabled (or text only), branch condition, and reviewer/date. Confirm runtime reachability separately. Until that review, v1 is a local static baseline, not a list of confirmed active calls.
