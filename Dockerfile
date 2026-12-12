# escape=`

# Dockerfile
ARG BUILD_TOOLS_IMAGE=amitie10g/visualstudio2022-workload-vctools:ltsc2022

FROM ${BUILD_TOOLS_IMAGE}
LABEL org.opencontainers.image.source="https://github.com/nelu/herominer"

# Bootstrap Git Bash with the native shell; every later step runs in sh.
SHELL ["cmd", "/S", "/C"]
RUN choco install git.install --version=2.56.1 --params "/NoShellIntegration /NoAutoCrlf /GitAndUnixToolsOnPath" -y

# Docker appends each RUN command as the argument after the script string,
# which bash assigns to $0; eval it so every RUN is native sh.
SHELL ["C:\\Program Files\\Git\\bin\\bash.exe", "-c", "eval \"$0\""]

RUN test -x "/c/Program Files/Git/bin/bash.exe" && test -x "/c/Program Files/Git/git-bash.exe"

RUN choco install python --version=3.13.17 -y && `
    choco install 7zip.install -y && `
    choco install openssl.light -y

RUN python.exe --version

RUN vcpath=$("/c/Program Files (x86)/Microsoft Visual Studio/Installer/vswhere.exe" -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath) && `
    test -n "$vcpath"

RUN signtool=$(ls "/c/Program Files (x86)/Windows Kits/10/bin/"*/x64/signtool.exe 2>/dev/null | head -n 1) && `
    test -n "$signtool"

COPY ./requirements.lock C:/build-tools/requirements.lock

RUN python.exe -m pip install --no-cache-dir -r C:/build-tools/requirements.lock && `
    python.exe -m pip install --no-cache-dir "Nuitka==4.4.1" && `
    python.exe -m pip check

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 `
    PYTHONDONTWRITEBYTECODE=1 `
    PYTHONHASHSEED=0 `
    PYTHONPATH=C:\app\src `
    NUITKA_CACHE_DIR=C:\nuitka-cache

WORKDIR C:/app

ENTRYPOINT ["C:\\Program Files\\Git\\bin\\bash.exe", "-lc"]
CMD ["./build.nuitka.sh"]
