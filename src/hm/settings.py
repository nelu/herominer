import os
from dotenv import load_dotenv
import sys
from pathlib import Path

IS_COMPILED = getattr(sys, 'frozen', False) or '__compiled__' in globals()
PACKAGE_DIR = Path(__file__).resolve().parent
PACKAGE_CONFIG_DIR = PACKAGE_DIR / 'config'


def get_app_dir():
    """Return the runtime root for source and compiled execution."""
    if IS_COMPILED:
        return Path(sys.executable).resolve().parent

    source_root = PACKAGE_DIR.parents[1]
    if (source_root / 'pyproject.toml').is_file():
        return source_root
    local_app_data = Path(os.environ.get('LOCALAPPDATA', Path.home()))
    return local_app_data / 'HeroMiner'


BASE_DIR = get_app_dir()  # Path(os.getcwd()).resolve()

# Load environment variables
load_dotenv(os.path.join(BASE_DIR, '.env'))

# Build paths inside the project like this: BASE_DIR / 'subdir'.
APP_DIR = os.environ.get('HM_DIR', BASE_DIR)



APP_GAME_URL = os.environ.get('HM_GAME_URL', "https://apps.facebook.com/mobaheroes/")
BONUS_PAGE_URL = os.environ.get('HM_BONUS_PAGE_URL', 'https://www.facebook.com/herowarsdominion')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = True

RESOLUTION = os.environ.get('HM_RESOLUTION', "1440x900")

APP_DATA_DIR = os.environ.get('HM_DATA_DIR', os.path.join(APP_DIR, 'data'))
APP_SHARE_DIR = os.environ.get('HM_SHARE_DIR', os.path.join(APP_DATA_DIR, "share"))  # "data/share"

APP_DATA_CACHE_DIR = os.environ.get('HM_DATA_CACHE_DIR', os.path.join(APP_SHARE_DIR, "session"))

# Portable runtime state lives beside the executable (or repo in source mode).
PROFILE_DIR = Path(os.environ.get('HM_PROFILE_DIR') or (APP_DATA_DIR + '/profile'))
STATE_DB_PATH = PROFILE_DIR / 'state.db'
JOBS_DB_PATH = PROFILE_DIR / 'jobs.db'

#APP_LOG_FILE = os.environ.get('HM_LOG_FILE', os.path.join(APP_SHARE_DIR, "logs/herominer.log"))
APP_LOG_FILE = os.environ.get('HM_LOG_FILE')
APP_LOG_VERBOSITY = os.environ.get('HM_VERBOSITY', 1)
APP_SOCIAL_DIR = os.path.join(APP_SHARE_DIR, "social")
APP_ACTIONS_DIR = os.path.join(APP_DATA_DIR, RESOLUTION)
#APP_ACTIONS_CONFIG_DIR = os.path.join(APP_DATA_DIR, 'config')
if IS_COMPILED:
    DEFAULT_CONFIG_DIR = BASE_DIR / 'config'
elif (BASE_DIR / 'pyproject.toml').is_file():
    DEFAULT_CONFIG_DIR = PACKAGE_CONFIG_DIR
else:
    DEFAULT_CONFIG_DIR = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'HeroMiner' / 'config'
APP_ACTIONS_CONFIG_DIR = os.environ.get('HM_CONFIG_DIR', str(DEFAULT_CONFIG_DIR))
ACTION_DRIVER_LOCATION = os.path.normpath(os.environ.get('HM_DRIVER_PATH',
                                        "C:\\Program Files (x86)\\MacroRecorder\\MacroRecorder.exe")
                                          )
ACTION_DRIVER_PLAY_TIMEOUT = int(os.environ.get('HM_DRIVER_PLAY_TIMEOUT', 700))
ACTION_DRIVER_IDLE_CLOSE = int(os.environ.get('HM_DRIVER_IDLE_CLOSE', 180))

def _resolve_browser_version(value=None):
    raw = os.environ.get('HM_BROWSER_VER') if value is None else value
    if raw is None:
        return None
    raw = str(raw).strip().lower()
    if raw in ('', '0', 'auto', 'detect'):
        return None
    return int(raw)


def _resolve_driver_cache_dir():
    raw = os.environ.get('HM_DRIVER_DIR')
    return Path(raw) if raw else (PROFILE_DIR / 'drivers')


SELENIUM_DRIVER = {
    "driver_version": _resolve_browser_version(),
    "headless": os.environ.get('HM_HEADLESS', '0') == '1',
    "binary_location": os.environ.get(
        'HM_BROWSER_BINARY',
        "C:\\Program Files\\BraveSoftware\\Brave-Browser\\Application\\brave.exe",
    ),
    "driver_executable_path": os.environ.get('HM_CHROMEDRIVER') or None,
    "driver_cache_dir": str(_resolve_driver_cache_dir()),
    "user_data_dir": os.environ.get('HM_SELENIUM_DATA',
                                    # os.path.join(APP_SHARE_DIR, 'selenium')
                                    os.path.join(os.environ['LOCALAPPDATA'], 'BraveSoftware\\Brave-Browser\\User Data')
                                    ),
    "seleniumwire_options": {
        'auto_config': True,
        'disable_capture': False,
        'exclude_hosts': [],
        'request_storage': 'memory',
        'request_storage_max_size': 100,  # Store no more than 100 requests in memory
        'storage_base_dir': APP_DATA_DIR,
        'verify_ssl': False,
    }
}

INPUT_HTTP_DIR = Path(os.environ.get('HM_INPUT_HTTP_DIR',
                      Path(os.environ['LOCALAPPDATA']) / 'HeroMiner' / 'input-http'))
BUS_HOST = os.environ.get('HM_BUS_HOST', '127.0.0.1')
BUS_CTRL_PORT = int(os.environ.get('HM_BUS_CTRL_PORT', 0))
BUS_PUB_PORT = int(os.environ.get('HM_BUS_PUB_PORT', 0))
BUS_LOG_PORT = int(os.environ.get('HM_BUS_LOG_PORT', 0))



def check_settings():
    # # Ensure the directories exists
    paths = [
        PROFILE_DIR, APP_DATA_DIR, APP_DATA_CACHE_DIR, APP_SOCIAL_DIR,
        SELENIUM_DRIVER['user_data_dir'],
        SELENIUM_DRIVER['driver_cache_dir'],
    ]
    for path in paths:
        os.path.exists(path) or os.makedirs(path, exist_ok=True)


LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'Europe/Bucharest'

USE_TZ = True
