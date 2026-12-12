# escape=`

# Dockerfile
ARG BUILD_TOOLS_IMAGE=amitie10g/visualstudio2022-workload-vctools:ltsc2022

FROM ${BUILD_TOOLS_IMAGE}
LABEL org.opencontainers.image.source="https://github.com/nelu/herominer"

# Git Bash is on PATH after this install; keep a space-free copy for SHELL.
COPY ./scripts/wsh.sh C:/wsh.sh
RUN choco install git.install --version=2.56.1 --params '/NoShellIntegration /NoAutoCrlf /GitAndUnixToolsOnPath' -y; `
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; `
    Copy-Item -LiteralPath 'C:\Program Files\Git' -Destination 'C:\git' -Recurse -Force

# Run every remaining step through the historical wsh.sh wrapper.
SHELL ["C:\\git\\bin\\bash.exe", "C:\\wsh.sh"]

RUN test -x /c/git/bin/bash.exe && test -x /c/git/git-bash.exe

RUN choco install openssl.light -y && `
    choco install python --version=3.13.17 -y && `
    choco install 7zip.install -y


RUN python.exe --version

RUN find /c -maxdepth 6 -name vswhere.exe -print -quit | grep -q .

RUN find /c -maxdepth 7 -name signtool.exe -print -quit | grep -q .

COPY ./requirements.lock C:/build-tools/requirements.lock

RUN python.exe -m pip install --no-cache-dir -r C:/build-tools/requirements.lock && `
    python.exe -m pip install --no-cache-dir Nuitka==4.4.1 && `
    python.exe -m pip check

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 `
    PYTHONDONTWRITEBYTECODE=1 `
    PYTHONHASHSEED=0 `
    PYTHONPATH=C:\app\src `
    NUITKA_CACHE_DIR=C:\nuitka-cache

WORKDIR C:/app

ENTRYPOINT ["C:\\git\\bin\\bash.exe", "-lc"]
CMD ["./build.nuitka.sh"]
