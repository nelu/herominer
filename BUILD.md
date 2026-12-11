# Building the Windows executables

`scripts/build-docker.ps1` prepares a reusable tooling image, runs Nuitka in a
resource-sized container, and copies the release files to `release/`. The build
is split so that application sources never invalidate an image layer and Nuitka
reuses a persistent cache between runs.

## Images

| Image | Dockerfile | Contents |
| --- | --- | --- |
| Toolchain (`herominer:builder-py313-<suffix>`) | `base.Dockerfile` | Visual Studio Build Tools, Python 3.13.17, Git, 7zip, OpenSSL |
| Tooling (`herominer:tooling-<suffix>`) | `windows.Dockerfile` | Toolchain + Python dependencies + a warm Nuitka cache seed |

`windows.Dockerfile` has three stages:

1. `dependencies` installs `requirements.lock` and `Nuitka==4.4.1` with
   `pip --no-cache-dir`.
2. `cache-seed` runs `nuitka-build.py --warm-cache`, which compiles a probe that
   imports the application's native dependencies and stores the reusable DLL
   scan and download caches in `C:/nuitka-seed`.
3. `tooling` copies the seed into the final image.

Application sources are mounted **read-only** at `C:/app` when a build runs, so
editing source files does not rebuild any image layer.

## Prerequisites

- Docker Desktop running in **Windows containers** mode (`docker info` must
  report `OSType: windows`).
- Windows 10 1809+ or Windows Server 2019+.
- Enough disk space for Visual Studio Build Tools (tens of GB).

## Build stages

1. The base image caches the Visual Studio toolchain.
2. The tooling image caches dependencies and the warm Nuitka seed.
3. A temporary container mounts the source read-only and a cache (volume or
   directory) read-write. `nuitka-build.py` merges any missing seed entries into
   the cache, then compiles.
4. Artifacts are copied to a staging directory, validated (version, Authenticode
   signature, `--help` smoke test), and only then atomically replace `release/`.

The self-signed signing bundle lives in the Git-ignored `data/certs/` directory.
Builds reuse `data/certs/myapp.pfx`, even if the other bundle files are absent.
When no bundle exists, `build-docker.ps1` generates it through a writable mount
in a disposable container. The build container reads it through the read-only
source mount. If other bundle files exist without the PFX, generation stops
instead of replacing the signing identity.

For existing checkouts, copy `myapp.pfx`, `ca.key`, `ca.crt`, and `cert.pem` from
`config/` to `data/certs/` before the first build to retain the same signing
identity. Set `CERT_DIR` to use a different location for native builds or the
standalone certificate scripts.

## Configuration defaults

The shipped action defaults live in `config/default/`, including the JSON files
and `heroes-grow-list`. Python wheels and Nuitka builds bundle these files under
`hm/_defaults/`.

Writable configuration goes in `config/` at the project root for source runs,
beside the executable for Nuitka builds, or under `%LOCALAPPDATA%/HeroMiner/`
for Python installs. Set `HM_CONFIG_DIR` to use a different writable directory.
The loader checks its in-memory cache and SQLite before looking for a writable
config file and then falling back to the shipped default.

## Local build

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-docker.ps1 -AppVersion 1.0.0
```

This produces:

- `herominer:builder-py313-<suffix>` (toolchain image)
- `herominer:tooling-<suffix>` (dependencies + cache seed)
- `release/cli.exe`
- `release/run.cmd`

The default cache is the Docker volume `herominer-nuitka-cache-<suffix>`. Use a
host directory instead when the cache must be shared with CI:

```powershell
.\scripts\build-docker.ps1 -CacheDirectory .nuitka-cache -RunTests
```

The local build validates the `cli.exe` version, confirms that it contains an
Authenticode signature, and runs `--help` against the executable payload in a
disposable container. Database logging is disabled only inside that smoke-test
container. The build also prints SHA-256 hashes for the extracted artifacts.

By default, Hyper-V isolated containers receive all host logical processors and
half of the host's physical memory, capped at 16 GiB. Override these values when
the host must retain more resources:

```powershell
.\scripts\build-docker.ps1 -CpuCount 12 -Memory 16g
```

## CI-equivalent build

```powershell
.\scripts\build-docker.ps1 `
  -BaseImage ghcr.io/owner/herominer:builder-py313-vctools `
  -ToolingImage ghcr.io/owner/herominer:tooling-windows `
  -Fingerprint $env:TOOLING_FINGERPRINT `
  -AppVersion 1.0.0 `
  -TryPullBase -PushBase -TryPullTooling -PushTooling
```

`-TryPullBase` pulls the toolchain image and skips rebuilding it.
`-TryPullTooling` reuses a tooling image whose fingerprint label matches.
`-ToolingOnly` stops after preparing the tooling image; no sources or
certificate are required.

## CI caching

`.github/actions/tooling` is a composite action shared by both jobs:

- It fingerprints `base.Dockerfile`, `windows.Dockerfile`, `requirements.lock`,
  and `nuitka-build.py`.
- It pulls `ghcr.io/<owner>/herominer:tooling-windows` and checks the
  `io.herominer.tooling.fingerprint` label. A match skips the image build.
- It restores `.nuitka-cache` with `actions/cache`, keyed by the tooling
  fingerprint under the `nuitka-v1-windows-amd64-` prefix. A tooling change
  starts a fresh cache instead of reusing stale entries.
- On a push to the default branch (`base`), the `prepare-tooling` job builds and
  publishes the tooling image and saves a warmed cache. On a published release,
  `build-and-package` restores the newest cache and compiles the tagged commit.

If the published image or cache is unavailable, the job builds locally from
scratch, so a first run is slower but still correct. Increase the cache prefix
version in `.github/actions/tooling/action.yml` after an incompatible change to
the toolchain or Nuitka options.

## Inspect the build image

The tooling image opens Bash by default and does not automatically start a
Nuitka build:

```powershell
docker run --rm -it herominer:tooling-ltsc2022
```

If the Nuitka build or artifact extraction fails, the script retains the stopped
build container and prints its name. Use `docker logs`, `docker inspect`,
`docker diff`, or `docker cp` to investigate it, then remove it manually.

## Timeouts

These builds are slow, and CI runner resources vary. Do not impose a fixed
timeout on the Nuitka application build:

- First base image build (Visual Studio Build Tools download/install):
  typically 30-60 minutes.
- First tooling image build (dependencies + cache seed): several minutes.
- Nuitka application build: typically 10-20 minutes cold, less with a warm
  cache.

## Measured Nuitka cache result

Validated on this host (24 logical CPUs, built with `-CpuCount 12 -Memory 12g`;
the uncapped 31 GiB half-RAM value exceeded this machine's 1 GB page file, so
the default is now capped at 16 GiB):

| Scenario | Wall time | clcache result |
| --- | ---: | --- |
| Fresh `herominer-nuitka-cache-1809` volume | 26.8 min | 0 hits, 1,195 misses |
| Warm `herominer-nuitka-cache-1809` volume | 12.3 min | 1,190 hits, 5 misses |

The fresh build performed no dependency-walker download, so the seed's download
and DLL-scan caches were merged into the empty volume. `clcache` entries are
intentionally excluded from the seed because their keys include source paths;
the persistent volume (or `actions/cache` in CI) supplies the warm `clcache`
result. The generated onefile bootstrap is a separate single-file compilation
and accounts for one additional hit/miss per build.

## Useful options

- `-NoCache` - rebuild without the Docker layer cache.
- `-BuildToolsImage <image>` - override the auto-detected Visual Studio Build
  Tools base image.
- `-CpuCount <count>` - CPUs assigned to the Nuitka container. Defaults to all
  host logical processors (Hyper-V isolation only).
- `-Memory <size>` - memory assigned to image build steps and the Nuitka
  container. Defaults to half of host RAM, capped at 16 GiB (Hyper-V isolation
  only).
- `-CacheVolume <name>` - persistent Docker volume for Nuitka caches. Defaults
  to `herominer-nuitka-cache-<osSuffix>`.
- `-CacheDirectory <path>` - host directory mounted instead of the cache volume.
- `-Fingerprint <hash>` - tooling fingerprint label. Computed automatically when
  omitted.
- `-ToolingOnly` - prepare the tooling image and exit.
- `-ToolingImage <image>` - tooling image tag to build or use.
- `-SkipToolingBuild` - use an existing local tooling image and skip its build.
- `-TryPullBase`, `-PushBase` - pull/reuse or publish the toolchain image.
- `-TryPullTooling`, `-PushTooling` - pull/reuse or publish the tooling image.
- `-RunTests` - run the unit test suite before compiling.
- `-Isolation hyperv|process` - override isolation. Defaults to Hyper-V on
  Windows clients and process on Windows Server.
- `-CertPass <password>` - certificate password. Defaults to `$env:CERT_PASS`,
  then `MyStrongPassword`.
