"""One typed configuration surface for the application.

Precedence, highest last:

1. option defaults (derived from :mod:`hm.config.paths`)
2. ``.env`` in the writable root
3. process environment (``HM_*`` names)
4. command-line options parsed by :mod:`hm.cli`
5. explicit test overrides via ``CONF.set_override(...)``

``load_config`` is called once, explicitly, by the process entry point before
any settings consumer is imported. There is no lazy, import-time fallback.
"""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from oslo_config import cfg

from . import paths

CONF = cfg.CONF

_initialized = False

DEFAULT = cfg.OptGroup('DEFAULT', title='Process-wide settings')
PATHS = cfg.OptGroup('paths', title='Writable locations')
DRIVER = cfg.OptGroup('driver', title='Browser driver and Macro Recorder')
BROWSER = cfg.OptGroup('browser', title='Selenium browser')
GAME = cfg.OptGroup('game', title='Game targets')
LOGGING = cfg.OptGroup('logging', title='Logging and log stream')

_GROUPS = (DEFAULT, PATHS, DRIVER, BROWSER, GAME, LOGGING)

_DEFAULT_APP_DIR = str(paths.get_app_dir())
_DEFAULT_LOCAL_APP_DATA = os.environ.get('LOCALAPPDATA', str(Path.home()))

_OPTS = {
    DEFAULT: [
        cfg.StrOpt('resolution', default='1440x900',
                   help='Screen resolution used to select action files. Env: HM_RESOLUTION.'),
        cfg.StrOpt('timezone', default='America/Halifax',
                   help='IANA timezone for application time and task schedules; empty uses the system zone. Env: HM_TIMEZONE.'),
        cfg.StrOpt('bus_host', default='127.0.0.1',
                   help='Interface the ZeroMQ bus binds to. Env: HM_BUS_HOST.'),
        cfg.IntOpt('bus_ctrl_port', default=0,
                   help='Control RPC port; 0 selects an ephemeral port. Env: HM_BUS_CTRL_PORT.'),
        cfg.IntOpt('bus_pub_port', default=0,
                   help='Publish port; 0 selects an ephemeral port. Env: HM_BUS_PUB_PORT.'),
        cfg.IntOpt('bus_log_port', default=0,
                   help='Log ingest port; 0 selects an ephemeral port. Env: HM_BUS_LOG_PORT.'),
    ],
    PATHS: [
        cfg.StrOpt('app_dir', default=_DEFAULT_APP_DIR,
                   help=f'Application root. Default: {_DEFAULT_APP_DIR}. Env: HM_DIR.'),
        cfg.StrOpt('data_dir', default='$app_dir/data',
                   help='Application data directory. Env: HM_DATA_DIR.'),
        cfg.StrOpt('share_dir', default='$data_dir/share',
                   help='Shared data directory. Env: HM_SHARE_DIR.'),
        cfg.StrOpt('cache_dir', default='$share_dir/session',
                   help='Session cache directory. Env: HM_DATA_CACHE_DIR.'),
         cfg.StrOpt('profile_dir', default='$data_dir/profile',
                    help='Runtime profile holding state.db and bus.json. Env: HM_PROFILE_DIR.'),
        cfg.StrOpt('config_dir', default='$data_dir/config',
                   help='Writable configuration directory. Env: HM_CONFIG_DIR.'),
        cfg.StrOpt('input_http_dir', default=str(Path(_DEFAULT_LOCAL_APP_DATA) / 'HeroMiner' / 'input-http'),
                   help='Root for the local HTTP input transport. Env: HM_INPUT_HTTP_DIR.'),
        cfg.StrOpt('log_file', default=None,
                   help='Log file path; empty disables file logging. Env: HM_LOG_FILE.'),
    ],
    DRIVER: [
        cfg.StrOpt('path',
                   default='C:\\Program Files (x86)\\MacroRecorder\\MacroRecorder.exe',
                   help='Macro Recorder executable. Env: HM_DRIVER_PATH.'),
        cfg.IntOpt('play_timeout', default=700,
                   help='Macro playback timeout in seconds. Env: HM_DRIVER_PLAY_TIMEOUT.'),
        cfg.IntOpt('idle_close', default=180,
                   help='Seconds of idle before the game is closed. Env: HM_DRIVER_IDLE_CLOSE.'),
        cfg.BoolOpt('probe_while_playing', default=False,
                    help='Refresh dashboard tabs and URL during macro playback. Env: HM_DRIVER_PROBE_WHILE_PLAYING.'),
        cfg.StrOpt('cache_dir', default='$paths.data_dir/browser/drivers',
                   help='Browser driver download cache; empty uses <data_dir>/browser/drivers. Env: HM_DRIVER_DIR.'),
    ],
    BROWSER: [
        cfg.StrOpt('binary', default='C:\\Program Files\\BraveSoftware\\Brave-Browser\\Application\\brave.exe',
                   help='Browser executable. Env: HM_BROWSER_BINARY.'),
        cfg.BoolOpt('headless', default=False,
                    help='Run the browser headless. Env: HM_HEADLESS=1.'),
        cfg.StrOpt('version', default=None,
                   help='Override the detected browser major version. Env: HM_BROWSER_VER.'),
        cfg.StrOpt('chromedriver', default=None,
                   help='Explicit chromedriver path. Env: HM_CHROMEDRIVER.'),
        cfg.StrOpt('user_data_dir', default=None,
                   help='Browser user-data directory; empty uses the default Brave profile. '
                        'Env: HM_SELENIUM_DATA.'),
    ],
    GAME: [
        cfg.StrOpt('url', default='https://apps.facebook.com/mobaheroes/',
                   help='Game URL opened by the browser worker. Env: HM_GAME_URL.'),
    ],
    LOGGING: [
        cfg.IntOpt('verbosity', default=1, min=0, max=4,
                   help='Log verbosity: 0=NOTSET, 1=DEBUG, 2=INFO, 3=WARNING, 4=ERROR. Env: HM_VERBOSITY.'),
        cfg.BoolOpt('bus_enabled', default=True,
                    help='Publish log records to the ZeroMQ bus. Env: HM_DISABLE_BUS_LOGGING=1 disables.'),
        cfg.StrOpt('ingest_endpoint', default=None,
                   help='Bus ingest endpoint for child processes; set explicitly by the spawning parent.'),
    ],
}

# The exact environment variable that overrides each option. Names follow the
# historical ``HM_*`` surface so existing deployments keep working.
_ENV_NAMES = {
    (DEFAULT.name, 'resolution'): 'HM_RESOLUTION',
    (DEFAULT.name, 'timezone'): 'HM_TIMEZONE',
    (DEFAULT.name, 'bus_host'): 'HM_BUS_HOST',
    (DEFAULT.name, 'bus_ctrl_port'): 'HM_BUS_CTRL_PORT',
    (DEFAULT.name, 'bus_pub_port'): 'HM_BUS_PUB_PORT',
    (DEFAULT.name, 'bus_log_port'): 'HM_BUS_LOG_PORT',
    (PATHS.name, 'app_dir'): 'HM_DIR',
    (PATHS.name, 'data_dir'): 'HM_DATA_DIR',
    (PATHS.name, 'share_dir'): 'HM_SHARE_DIR',
    (PATHS.name, 'cache_dir'): 'HM_DATA_CACHE_DIR',
    (PATHS.name, 'profile_dir'): 'HM_PROFILE_DIR',
    (PATHS.name, 'config_dir'): 'HM_CONFIG_DIR',
    (PATHS.name, 'input_http_dir'): 'HM_INPUT_HTTP_DIR',
    (PATHS.name, 'log_file'): 'HM_LOG_FILE',
    (DRIVER.name, 'path'): 'HM_DRIVER_PATH',
    (DRIVER.name, 'play_timeout'): 'HM_DRIVER_PLAY_TIMEOUT',
    (DRIVER.name, 'idle_close'): 'HM_DRIVER_IDLE_CLOSE',
    (DRIVER.name, 'probe_while_playing'): 'HM_DRIVER_PROBE_WHILE_PLAYING',
    (DRIVER.name, 'cache_dir'): 'HM_DRIVER_DIR',
    (BROWSER.name, 'binary'): 'HM_BROWSER_BINARY',
    (BROWSER.name, 'headless'): 'HM_HEADLESS',
    (BROWSER.name, 'version'): 'HM_BROWSER_VER',
    (BROWSER.name, 'chromedriver'): 'HM_CHROMEDRIVER',
    (BROWSER.name, 'user_data_dir'): 'HM_SELENIUM_DATA',
    (GAME.name, 'url'): 'HM_GAME_URL',
    (LOGGING.name, 'verbosity'): 'HM_VERBOSITY',
}


def env_name(group: str, option: str) -> str | None:
    """Return the environment variable that overrides ``group.option``, if any."""
    return _ENV_NAMES.get((group, option))


def is_initialized() -> bool:
    """True once :func:`load_config` has resolved configuration in this process."""
    return _initialized


def _opt_value(opt, raw: str):
    if isinstance(opt, cfg.BoolOpt):
        return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')
    if isinstance(opt, cfg.IntOpt):
        return int(raw)
    return raw


def _registered():
    for group, opts in _OPTS.items():
        for opt in opts:
            yield group, opt


def _group_arg(group):
    return None if group.name == 'DEFAULT' else group


def _set(conf, group, name, value):
    conf.set_override(name, value, group=_group_arg(group))


def _get(conf, group, name):
    return conf[name] if group.name == 'DEFAULT' else getattr(getattr(conf, group.name), name)


def register_options(conf=CONF) -> None:
    """Register every option group idempotently on ``conf``."""
    for group in _GROUPS:
        if group.name == 'DEFAULT':
            continue
        # register_group shallow-copies the object, sharing its _opts dict.
        # Register a fresh group so each ConfigOpts owns isolated options.
        conf.register_group(cfg.OptGroup(name=group.name, title=group.title))
    for group, opt in _registered():
        try:
            conf.register_opt(opt, group=_group_arg(group))
        except cfg.DuplicateOptError:
            pass


def load_config(argv_options: dict | None = None, conf=CONF) -> cfg.ConfigOpts:
    """Resolve configuration once. See the module docstring for precedence."""
    global _initialized
    from oslo_log import log as oslo_logging

    register_options(conf)
    try:
        oslo_logging.register_options(conf)
    except cfg.ArgsAlreadyParsedError:
        pass

    # 2. ``.env`` from the writable root, never the current directory.
    load_dotenv(os.path.join(paths.get_app_dir(), '.env'))

    # 3. Process environment.
    conf([])
    for group, opt in _registered():
        name = env_name(group.name, opt.name)
        if name is None or name not in os.environ:
            continue
        raw = os.environ[name]
        if raw == '' and not isinstance(opt, cfg.BoolOpt):
            continue
        try:
            value = _opt_value(opt, raw)
        except ValueError:
            raise ValueError(f'Invalid value for {name}: {raw!r}') from None
        _set(conf, group, opt.name, value)

    if any(os.environ.get(name) == '1' for name in
           ('HM_DISABLE_BUS_LOGGING', 'HM_DISABLE_DB_LOGGING', 'HM_DISABLE_REDIS_LOGGING')):
        _set(conf, LOGGING, 'bus_enabled', False)

    # 4. Command-line options (argparse already converted their types).
    for key, value in (argv_options or {}).items():
        if key in ('package', 'method', 'args', 'classname', 'runtests') or value is None:
            continue
        _apply_cli(conf, key, value)

    if conf.timezone:
        try:
            ZoneInfo(conf.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError(f'Invalid HM_TIMEZONE {conf.timezone!r}: use an IANA name such as Europe/Bucharest.') from None

    _initialized = True
    return conf


def _apply_cli(conf, key, value):
    mapping = {
        'verbosity': (LOGGING, 'verbosity'),
        'log_file': (PATHS, 'log_file'),
        'data_dir': (PATHS, 'data_dir'),
        'share_dir': (PATHS, 'share_dir'),
        'driver_path': (DRIVER, 'path'),
    }
    if key not in mapping:
        return
    group, name = mapping[key]
    _set(conf, group, name, value)


def snapshot(conf=CONF) -> dict:
    """Serializable copy of resolved values, for handing to a spawned child."""
    register_options(conf)
    values = {}
    for group, opt in _registered():
        key = opt.name if group.name == 'DEFAULT' else f'{group.name}.{opt.name}'
        values[key] = _get(conf, group, opt.name)
    return values


def describe_options(conf=CONF) -> list[dict]:
    """Describe effective settings and defaults resolved without overrides."""
    register_options(conf)
    defaults = cfg.ConfigOpts()
    register_options(defaults)
    return [
        {'group': group.name, 'name': opt.name,
         'value': _get(conf, group, opt.name), 'default': _get(defaults, group, opt.name),
         'env': env_name(group.name, opt.name),
         'type': ('boolean' if isinstance(opt, cfg.BoolOpt) else
                  'integer' if isinstance(opt, cfg.IntOpt) else 'string')}
        for group, opt in _registered()
    ]


def apply_snapshot(values: dict, conf=CONF) -> None:
    """Apply a snapshot in a freshly spawned child before any consumer imports."""
    register_options(conf)
    for group, opt in _registered():
        key = opt.name if group.name == 'DEFAULT' else f'{group.name}.{opt.name}'
        if key in values:
            _set(conf, group, opt.name, values[key])


def _driver_cache_dir(conf) -> str:
    return conf.driver.cache_dir or str(Path(conf.paths.data_dir) / 'browser' / 'drivers')


def driver_conf(conf=CONF) -> dict:
    """Return the Selenium driver settings resolved from configuration."""
    register_options(conf)
    user_data_dir = conf.browser.user_data_dir or str(
        Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'BraveSoftware' / 'Brave-Browser' / 'User Data')
    return {
        'driver_version': conf.browser.version,
        'headless': conf.browser.headless,
        'binary_location': conf.browser.binary,
        'driver_executable_path': conf.browser.chromedriver or None,
        'driver_cache_dir': _driver_cache_dir(conf),
        'user_data_dir': user_data_dir,
        'seleniumwire_options': {
            'auto_config': True,
            'disable_capture': False,
            'exclude_hosts': [],
            'request_storage': 'memory',
            'request_storage_max_size': 100,
            'storage_base_dir': conf.paths.data_dir,
            'verify_ssl': False,
        },
    }


def check_settings(conf=CONF) -> None:
    """Create every writable directory the configuration references."""
    browser_user_data = conf.browser.user_data_dir
    directories = [
        conf.paths.profile_dir,
        conf.paths.data_dir,
        conf.paths.config_dir,
        conf.paths.cache_dir,
        str(Path(conf.paths.share_dir) / 'social'),
        browser_user_data,
        _driver_cache_dir(conf),
    ]
    for path in directories:
        if path:
            os.makedirs(path, exist_ok=True)
