# escape=`

# Dockerfile.windows
ARG BASE_IMAGE=ghcr.io/nelu/herominer:builder-py313

FROM ${BASE_IMAGE} AS dependencies
LABEL org.opencontainers.image.source="https://github.com/nelu/herominer"

SHELL ["powershell.exe", "-NoLogo", "-NoProfile", "-Command"]

WORKDIR C:/app

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 `
    PYTHONDONTWRITEBYTECODE=1 `
    PYTHONHASHSEED=0 `
    PYTHONPATH=C:\app\src `
    NUITKA_CACHE_DIR=C:\nuitka-cache

COPY ./requirements.lock C:/build-tools/requirements.lock
COPY ./nuitka-build.py C:/build-tools/nuitka-build.py

RUN python.exe -m pip install --no-cache-dir -r C:/build-tools/requirements.lock; `
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; `
    python.exe -m pip install --no-cache-dir "Nuitka==4.4.1"; `
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; `
    python.exe -m pip check; `
    exit $LASTEXITCODE

# Compile a dependency probe so the tooling image ships a warm Nuitka cache.
FROM dependencies AS cache-seed
RUN python.exe C:/build-tools/nuitka-build.py --warm-cache; exit $LASTEXITCODE

# Reusable tooling image: dependencies plus the warm cache seed. Application
# sources are mounted read-only at runtime, so they never invalidate this image.
FROM dependencies AS tooling
COPY --from=cache-seed C:/nuitka-seed/ C:/nuitka-seed/

WORKDIR C:/app
ENTRYPOINT ["C:\\Program Files\\Git\\bin\\bash.exe", "-lc"]
CMD ["./build.nuitka.sh"]
