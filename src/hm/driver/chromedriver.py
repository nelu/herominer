import os
from pathlib import Path

from ..utils.log import logger

log = logger(__name__)


def resolve_browser_version(value):
    if value is None:
        return None
    if isinstance(value, int):
        return value or None
    raw = str(value).strip().lower()
    if raw in ('', '0', 'auto', 'detect', 'none'):
        return None
    return int(raw)


def detect_browser_major(binary_location):
    if not binary_location:
        return None
    path = Path(binary_location)
    if not path.is_file():
        log.warning(f"Browser binary not found for version detection: {path}")
        return None

    try:
        import win32api

        info = win32api.GetFileVersionInfo(str(path), '\\')
        ms = info.get('FileVersionMS')
        if ms is None:
            return None
        major = int(win32api.HIWORD(ms))
        return major or None
    except Exception as e:
        log.warning(f"Failed to detect browser version for {path}: {e}")
        return None


def resolve_driver_settings(conf):
    binary_location = conf.get('binary_location')
    driver_executable_path = conf.get('driver_executable_path') or None
    if driver_executable_path:
        driver_executable_path = str(Path(driver_executable_path))
        if not Path(driver_executable_path).is_file():
            raise FileNotFoundError(f"HM_CHROMEDRIVER not found: {driver_executable_path}")

    driver_cache_dir = conf.get('driver_cache_dir')
    if driver_cache_dir:
        driver_cache_dir = str(Path(driver_cache_dir))
        os.makedirs(driver_cache_dir, exist_ok=True)

    version_main = resolve_browser_version(conf.get('driver_version'))
    if driver_executable_path:
        # Explicit driver path wins; version_main is only advisory for UC behavior.
        if version_main is None:
            version_main = detect_browser_major(binary_location)
    else:
        if version_main is None:
            version_main = detect_browser_major(binary_location)
        if version_main is None:
            raise RuntimeError(
                "Could not detect browser version. Set HM_BROWSER_VER=<major> or HM_CHROMEDRIVER=<path> "
                f"(binary: {binary_location})"
            )

    return {
        'binary_location': binary_location,
        'driver_executable_path': driver_executable_path,
        'driver_cache_dir': driver_cache_dir,
        'version_main': version_main,
    }
