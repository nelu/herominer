# Building the Windows executables

`scripts/build-docker.ps1` builds a reusable Windows builder image, runs Nuitka
in a resource-sized container, commits that container into a build-cache image,
and copies the release files to `release/`. The build-cache image is the seed for
the next build, so there is no separate cache-seed stage, cache volume or
reseeding step.

## Images

| Image | Produced by | Contents |
| --- | --- | --- |
| Builder (`herominer:builder-py313-<suffix>`) | `Dockerfile` | Visual Studio Build Tools, Python 3.13.17, Git Bash, 7zip, OpenSSL, `requirements.lock`, Nuitka 4.4.1 |
| Build cache (`herominer:build-cache-<suffix>`) | `docker commit` of a successful build container | Builder + warm `C:\nuitka-cache` from that build |

The single `Dockerfile` installs the Git Chocolatey package with the native
shell, then switches `SHELL` to Git Bash with an inline `eval`, so all other
instructions are native sh syntax. Application sources are mounted **read-only**
at `C:/app` and the build output is bind-mounted at `C:/out`, so neither enters
the committed layer; only the Nuitka cache is captured.

## Prerequisites

- Docker Desktop running in **Windows containers** mode (`docker info` must
  report `OSType: windows`).
- Windows 10 1809+ or Windows Server 2019+.
- Enough disk space for Visual Studio Build Tools (tens of GB).

## Build stages

1. The builder image caches the Visual Studio toolchain, Python and the Python
   dependencies.
2. A temporary container mounts the source read-only, the output directory
   read-write, and runs `build.nuitka.sh`. Nuitka writes its cache to
   `C:\nuitka-cache` inside the container.
3. On a clean, validated build the stopped container is committed to the
   build-cache image. The next build starts from that image and reuses the warm
   cache.
4. Artifacts in the mounted output directory are validated (version, Authenticode
   signature, `--help` smoke test) and only then atomically replace `release/`.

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

## Local Python package build

From the project root, use Python 3.13 to build the source archive and wheel:

```powershell
python -m pip install build
python -m build --sdist --wheel --outdir release
```

The `.tar.gz` source archive and `.whl` wheel go directly into `release/`.
Passing both flags builds both artifacts from the checkout, so Setuptools stages
the wheel under `release/build-package/`.

## Local Nuitka build

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-docker.ps1 -AppVersion 1.0.0
```

This produces:

- `herominer:builder-py313-<suffix>` (builder image)
- `herominer:build-cache-<suffix>` (committed build-cache image)
- `release/cli.exe`
- `release/run.cmd`

The first build runs cold. Each subsequent build starts from the committed
build-cache image, so Nuitka reuses the warm cache. Every build commits another
layer on top of the previous cache image. Use `-ResetCache` to discard the local
cache image and start a fresh, single-layer cache from the builder image (old
layers can then be pruned):

```powershell
.\scripts\build-docker.ps1 -ResetCache -RunTests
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

## CI build

The `build-cache-windows` image published to GHCR is the docker commit from the
most recent CI build, so no `actions/cache` or warm-cache probe is needed:

```powershell
.\scripts\build-docker.ps1 `
  -BuilderImage ghcr.io/owner/herominer:builder-py313-vctools `
  -CacheImage ghcr.io/owner/herominer:build-cache-windows `
  -Fingerprint $env:BUILD_FINGERPRINT `
  -TryPullBuilder -PushBuilder -TryPullCache -PushCache `
  -AppVersion 1.0.0
```

`.github/actions/tooling` is a composite action shared by both jobs:

- It fingerprints `Dockerfile`, `requirements.lock`, and `build.nuitka.sh`.
- It signs in to GHCR and exposes the builder and build-cache image references.
- On a push to the default branch (`base`), the `prepare-tooling` job runs a
  build and pushes the resulting committed image as
  `ghcr.io/<owner>/herominer:build-cache-windows`.
- On a published release, `build-and-package` pulls the image, builds and
  validates the tagged commit, and refreshes the published cache image.

When the builder or build-cache fingerprint does not match (toolchain,
dependencies or `build.nuitka.sh` changed), the script rebuilds the builder and
starts the next cache from it. If the published image is unavailable, the build
falls back to the builder image and runs cold.

## Inspect the build image

The images open Bash by default and do not automatically start a Nuitka build:

```powershell
docker run --rm -it herominer:build-cache-ltsc2022
```

If the Nuitka build or artifact extraction fails, the script retains the stopped
build container and the staging directory and prints their names. Use
`docker logs`, `docker inspect`, `docker diff`, or `docker cp` to investigate the
container, then remove it manually.

## Timeouts

These builds are slow, and CI runner resources vary. Do not impose a fixed
timeout on the Nuitka application build:

- First builder image build (Visual Studio Build Tools download/install):
  typically 30-60 minutes.
- Nuitka application build: typically 10-20 minutes cold, less with a warm
  cache.

## Useful options

- `-NoCache` - rebuild the builder image without the Docker layer cache.
- `-BuildToolsImage <image>` - override the auto-detected Visual Studio Build
  Tools base image.
- `-BuilderImage <image>` - builder image tag to build or use.
- `-CacheImage <image>` - build-cache image tag to use or produce.
- `-CpuCount <count>` - CPUs assigned to the Nuitka container. Defaults to all
  host logical processors (Hyper-V isolation only).
- `-Memory <size>` - memory assigned to image build steps and the Nuitka
  container. Defaults to half of host RAM, capped at 16 GiB (Hyper-V isolation
  only).
- `-Fingerprint <hash>` - builder/build-cache fingerprint label. Computed
  automatically when omitted.
- `-SkipBuild` - resolve the builder and build-cache images and exit.
- `-TryPullBuilder`, `-PushBuilder` - pull/reuse or publish the builder image.
- `-TryPullCache`, `-PushCache` - pull/reuse or publish the build-cache image.
- `-ResetCache` - remove the local build-cache image before building.
- `-NoCommitCache` - build without committing the container to the cache image.
- `-RunTests` - run the unit test suite before compiling.
- `-Isolation hyperv|process` - override isolation. Defaults to Hyper-V on
  Windows clients and process on Windows Server.
- `-CertPass <password>` - certificate password. Defaults to `$env:CERT_PASS`,
  then `MyStrongPassword`.
