"""Nuitka build entrypoint for HeroMiner containers and native Windows builds.

The same module owns the Nuitka options used for the warm-cache seed and the
real application build. Keeping them in one place means the cache keys produced
by ``--warm-cache`` are reused by ``--build-app``.
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

APP_DIR = Path("C:/app" if os.name == "nt" else "/app")
OUTPUT = Path("C:/out" if os.name == "nt" else "/out")
SEED = Path("C:/nuitka-seed" if os.name == "nt" else "/nuitka-seed")

APP_VERSION = os.environ.get("APP_VERSION", "1.0.0")
SOURCE = Path("src") / "cli.py"

# Imported by the cache-seed probe so Nuitka caches the DLL scans and downloads
# for the native dependencies the application actually bundles. Every import is
# guarded so a missing optional module cannot fail the tooling image build.
PROBE = """\
try:
    import win32api, win32con, win32gui, pywintypes  # noqa: F401
except Exception:
    pass
try:
    import pydivert  # noqa: F401
except Exception:
    pass
try:
    import cryptography  # noqa: F401
except Exception:
    pass
try:
    import zstandard  # noqa: F401
except Exception:
    pass
try:
    import psutil  # noqa: F401
except Exception:
    pass
try:
    import pylsqpack  # noqa: F401
except Exception:
    pass
try:
    import brotli  # noqa: F401
except Exception:
    pass
try:
    import bcrypt  # noqa: F401
except Exception:
    pass
try:
    import argon2  # noqa: F401
except Exception:
    pass
try:
    import cffi  # noqa: F401
    import _cffi_backend  # noqa: F401
except Exception:
    pass
try:
    import msgpack  # noqa: F401
except Exception:
    pass
try:
    import mitmproxy_rs  # noqa: F401
except Exception:
    pass
try:
    import charset_normalizer  # noqa: F401
except Exception:
    pass
try:
    import flask, jinja2, huey, requests, socketio  # noqa: F401
except Exception:
    pass
try:
    import zmq, zmq.asyncio  # noqa: F401
except Exception:
    pass
"""


def invoke_nuitka(args, *, env=None, cwd=None):
    return subprocess.run(
        [sys.executable, "-m", "nuitka", *args], env=env, cwd=cwd
    ).returncode


def nuitka_options(mode, *, output):
    options = [
        f"--{mode}",
        "--msvc=latest",
        # "--include-data-files=config/app.env.sample=.env",
        "--include-data-dir=config/default=hm/_defaults",
        "--include-data-dir=src/hm/web/static=hm/web/static",
        "--include-data-dir=src/hm/web/templates=hm/web/templates",
        "--noinclude-pytest-mode=nofollow",
        "--company-name=AutoWeb LTD",
        f"--file-version={APP_VERSION}",
        f"--product-version={APP_VERSION}",
        "--file-description=HeroMiner bundle launcher",
        "--copyright=All rights reserved \u00a9 TheNet",
        "--trademarks=AutoWeb TheNet",
        "--windows-console-mode=attach",
        "--windows-icon-from-ico=sources/herominer-icon.ico",
        f"--output-dir={Path(output).as_posix()}",
        "--include-package=hm",
    ]
    if mode == "onefile":
        options.append(r"--onefile-tempdir-spec=c:\hm\app")
    return options


def build_app(mode, extra=(), *, app_dir=APP_DIR, output=OUTPUT, env=None):
    output.mkdir(parents=True, exist_ok=True)
    source = Path(app_dir) / SOURCE
    options = nuitka_options(mode, output=output)
    return invoke_nuitka(
        [*options, *extra, source.as_posix()], env=env, cwd=app_dir
    )


def run_tests(app_dir):
    return subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=app_dir,
    ).returncode


def warm_windows_cache():
    seed = SEED
    seed.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="nuitka-seed-") as scratch:
        probe = Path(scratch) / "probe.py"
        probe.write_text(PROBE, encoding="utf-8", newline="\n")
        output = Path(scratch) / "out"
        output.mkdir()
        env = {**os.environ, "NUITKA_CACHE_DIR": str(seed)}
        args = [
            "--standalone",
            "--msvc=latest",
            "--assume-yes-for-downloads",
            f"--output-dir={output.as_posix()}",
            probe.as_posix(),
        ]
        returncode = invoke_nuitka(args, env=env, cwd=scratch)
        if returncode:
            return returncode
    # Compiler caches are host-specific and did not transfer in the reference
    # measurements; keep only the reusable DLL scan and download caches.
    for name in ("clcache", "ccache"):
        stale = seed / name
        if stale.is_dir():
            shutil.rmtree(stale, ignore_errors=True)
    return 0


def merge_windows_seed(source, target):
    if target.is_dir():
        if source.is_dir():
            for child in source.iterdir():
                merge_windows_seed(child, target / child.name)
        return
    if os.path.lexists(target):
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    # Stage on the cache volume. On Windows, rename never replaces an existing
    # destination. If a concurrent container wins, merge any missing children.
    with TemporaryDirectory(prefix=".seed-", dir=target.parent) as scratch:
        staged = Path(scratch) / "entry"
        if source.is_dir():
            shutil.copytree(source, staged)
        else:
            shutil.copy2(source, staged)
        try:
            staged.rename(target)
        except OSError:
            if not os.path.lexists(target):
                raise
            merge_windows_seed(source, target)


def merge_default_windows_seed():
    if os.name != "nt" or not SEED.is_dir():
        return
    cache_dir = os.environ.get("NUITKA_CACHE_DIR")
    if not cache_dir:
        sys.exit("NUITKA_CACHE_DIR is required to merge the cache seed")
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    merge_windows_seed(SEED, cache)


def main(args):
    if args[:1] == ["--warm-cache"]:
        if os.name != "nt" or len(args) != 1:
            sys.exit("Usage (Windows only): --warm-cache")
        return warm_windows_cache()

    modes = {"--build-app": "onefile", "--build-standalone": "standalone"}
    mode = modes.get(args[0]) if args else None
    if mode:
        parser = argparse.ArgumentParser(
            prog=f"{Path(sys.argv[0]).name} {args[0]}", allow_abbrev=False
        )
        parser.add_argument("--app-dir", type=Path, default=APP_DIR)
        parser.add_argument("--output-dir", type=Path, default=OUTPUT)
        parser.add_argument("--tests", action="store_true")
        paths, extra = parser.parse_known_args(args[1:])
        app_dir = paths.app_dir.resolve()
        output = paths.output_dir.resolve()
        if paths.tests:
            test_result = run_tests(app_dir)
            if test_result:
                return test_result
        merge_default_windows_seed()
        return build_app(mode, extra, app_dir=app_dir, output=output)

    merge_default_windows_seed()
    return invoke_nuitka(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
