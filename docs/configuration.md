# Configuration

HeroMiner has one configuration surface: an `oslo.config` registry in
`src/hm/config/opts.py`. Every value is read through the shared `CONF` object;
there are no import-time constants. `load_config()` is called exactly once by the
process entry point (`hm.cli.bootstrap`) before any settings consumer is
imported.

## Precedence

From lowest to highest:

1. **Option defaults** (derived from the application directory).
2. **`.env`** in the writable root (`hm.config.paths.get_app_dir()`), never the
   current working directory.
3. **Process environment** (`HM_*` names, see the table below).
4. **Command-line options** (`--data-dir`, `--share-dir`, `--log-file`,
   `--driver-path`, `--verbosity`).
5. **Explicit test overrides** (`CONF.set_override(...)`).

`argparse` still owns the positional `package` / `method` / `args` grammar.
Parsed options are applied to `CONF` with `set_override`; the same argv is never
fed to `ConfigOpts`.

## Groups and options

### `[DEFAULT]`

| Option | Default | Environment | Meaning |
| --- | --- | --- | --- |
| `resolution` | `1440x900` | `HM_RESOLUTION` | Resolution used to select action files. |
| `bus_host` | `127.0.0.1` | `HM_BUS_HOST` | Interface the ZeroMQ bus binds to. |
| `bus_ctrl_port` | `0` | `HM_BUS_CTRL_PORT` | Control RPC port (0 = ephemeral). |
| `bus_pub_port` | `0` | `HM_BUS_PUB_PORT` | Publish port (0 = ephemeral). |
| `bus_log_port` | `0` | `HM_BUS_LOG_PORT` | Log ingest port (0 = ephemeral). |

### `[paths]`

| Option | Default | Environment | Meaning |
| --- | --- | --- | --- |
| `app_dir` | application root | `HM_DIR` | Root for writable files. |
| `data_dir` | `$app_dir/data` | `HM_DATA_DIR` | Application data. |
| `share_dir` | `$data_dir/share` | `HM_SHARE_DIR` | Shared data. |
| `cache_dir` | `$share_dir/session` | `HM_DATA_CACHE_DIR` | Session cache. |
| `profile_dir` | `$data_dir/profile` | `HM_PROFILE_DIR` | Holds `state.db` and `bus.json`. |
| `config_dir` | `$app_dir/config` | `HM_CONFIG_DIR` | Writable configuration files. |
| `input_http_dir` | `<LOCALAPPDATA>/HeroMiner/input-http` | `HM_INPUT_HTTP_DIR` | Local HTTP input transport. |
| `log_file` | none | `HM_LOG_FILE` | Log file; empty disables file logging. |

`$name` values reference another option in the same group, so changing
`data_dir` moves `share_dir`, `cache_dir` and `profile_dir` with it.

### `[driver]`

| Option | Default | Environment | Meaning |
| --- | --- | --- | --- |
| `path` | `C:\Program Files (x86)\MacroRecorder\MacroRecorder.exe` | `HM_DRIVER_PATH` | Macro Recorder executable. |
| `play_timeout` | `700` | `HM_DRIVER_PLAY_TIMEOUT` | Playback timeout (seconds). |
| `idle_close` | `180` | `HM_DRIVER_IDLE_CLOSE` | Idle seconds before closing the game. |
| `cache_dir` | none | `HM_DRIVER_DIR` | Driver download cache; empty uses `<profile>/drivers`. |

### `[browser]`

| Option | Default | Environment | Meaning |
| --- | --- | --- | --- |
| `binary` | Brave executable | `HM_BROWSER_BINARY` | Browser executable. |
| `headless` | `false` | `HM_HEADLESS=1` | Run headless. |
| `version` | none | `HM_BROWSER_VER` | Override the detected major version. |
| `chromedriver` | none | `HM_CHROMEDRIVER` | Explicit chromedriver path. |
| `user_data_dir` | none | `HM_SELENIUM_DATA` | Browser profile; empty uses the default Brave profile. |

### `[game]`

| Option | Default | Environment | Meaning |
| --- | --- | --- | --- |
| `url` | `https://apps.facebook.com/mobaheroes/` | `HM_GAME_URL` | Game URL opened by the worker. |

### `[logging]`

| Option | Default | Environment | Meaning |
| --- | --- | --- | --- |
| `verbosity` | `1` | `HM_VERBOSITY` | See the mapping below. |
| `bus_enabled` | `true` | `HM_DISABLE_BUS_LOGGING=1` disables | Publish log records to the bus. |
| `ingest_endpoint` | none | set by the spawning parent | Bus ingest endpoint for child processes. |

## Verbosity mapping

| `--verbosity` | Root level |
| --- | --- |
| `0` | `NOTSET` (library defaults) |
| `1` | `DEBUG` (default) |
| `2` | `INFO` |
| `3` | `WARNING` |
| `4` | `ERROR` |

`oslo.log` owns levels and formatting. The application keeps two custom
handlers because they are product behaviour: `ZmqLogHandler` (dashboard log
stream) and the daily `TimedRotatingFileHandler` (seven-day local rotation).

## Runtime updates

Runtime changes are **session-only**: `hm.config.runtime.ConfigManager` applies
them with `CONF.set_override`, and they disappear when the process exits. A
restart returns to defaults, `.env`, environment, and CLI values.

Updates are classified:

| Class | Examples | Behaviour |
| --- | --- | --- |
| Hot | `game.url`, `driver.play_timeout`, `driver.idle_close`, `logging.verbosity` | Applied immediately in the daemon and propagated to the browser worker. |
| Worker restart | browser binary/version/headless/user-data, driver cache | Applied to `CONF`; the Selenium worker is respawned at the next request. |
| App restart | paths, bus ports, log file | Rejected by the runtime API with `409 restart_required`. |

The web endpoint is `PUT /configuration/runtime` with
`{"group": "game", "name": "url", "value": "..."}`. `GET` returns the current
revision, hot values, and full resolved snapshot.

## Change propagation

Every accepted update increments a monotonic revision and emits:

- the local Blinker signal `hm.config.signals.config_changed`;
- the bus topic `config.changed` with
  `{revision, source, changes, hot}`, where `hot` is the full current hot
  snapshot so a consumer that missed an earlier event can still converge.

Consumers ignore events whose revision is not newer than the last applied one.
Same-process threads share `CONF`; the browser worker is a separate process and
subscribes to `config.changed` over the bus. Its initial snapshot carries the
spawn revision, and a `config_ready`/`config_update` handshake over the existing
pipe covers the ZeroMQ slow-joiner window.

Saved JSON configuration (`JSONConfig`) uses the same event stream. The
writable file is authoritative. A save writes the file atomically, announces a
`json` change and drops the matching `_CONFIG_CACHE` entry, so the next read
comes from the file rather than a stale per-process cache.

## JSON configuration files

Component configuration such as `main-lobby.json`, `shop.json` or `game.json`
lives under `paths.config_dir`. For each name:

1. The writable file is read first.
2. If it does not exist, the bundled `config/default` copy is used.

Loading and listing component configuration do not access `state.db`.

Names are validated before any read or write: empty names, `.`/`..`, absolute
paths, drive-qualified paths, separators, reserved Windows device names,
control characters and `<>:"|?*` are rejected. `save()` uses a temporary file,
`fsync` and `os.replace`, so a crash cannot leave a partial file.

Because tasks are derived from these files, `POST`/`PUT` on
`/configuration/<name>.json` validates the task shape (dictionary entries,
parseable positive intervals, dotted function names, list arguments, valid
`at`/`before`/`after` times and `lobby_shop` entries) before writing. An invalid
edit returns `400` and leaves the existing file untouched.

## Scheduled tasks

`/tasks/` is a read-only monitor. `GET` returns the live catalog and task
details; `POST`, `PUT`, `PATCH` and `DELETE` return `405`. Persistent changes
belong in the component JSON files through `/configuration/`.

The scheduler reconciles the catalog after a `json` change, removes deleted
jobs from both the scheduler and `task_schedule`, keeps the due time when only
arguments change, and reschedules when the interval or window changes. An open
task page subscribes to the `tasks_subscribe` Socket.IO event, receives a
snapshot on connect and on every change, and reconnects without polling.

## Child processes

A spawned worker receives its resolved configuration as a snapshot
(`hm.config.opts.snapshot`) and applies it with `apply_snapshot` before importing
consumers. The bus ingest endpoint is passed explicitly; child processes do not
inherit it through `os.environ`. Runtime hot updates arrive afterwards over
`config.changed`.
