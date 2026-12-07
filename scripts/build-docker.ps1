<#
.SYNOPSIS
    Builds the HeroMiner Windows executable with a reusable, cache-warmed tooling image.

.DESCRIPTION
    The tooling image is split from the application sources:

      * base.Dockerfile    -> Windows toolchain (Visual Studio Build Tools, Python, Git).
      * windows.Dockerfile -> Python dependencies plus a warm Nuitka cache seed.

    Application sources are mounted read-only at build time, so editing the source
    never invalidates an image layer. The Nuitka cache is stored either in a
    persistent Docker volume or a host directory (for actions/cache).

.PARAMETER BaseImage
    Toolchain image tag. Defaults to herominer:builder-py313-<osSuffix>.

.PARAMETER ToolingImage
    Tooling image tag to build or use. Defaults to herominer:tooling-<osSuffix>.

.PARAMETER SkipToolingBuild
    Use the existing ToolingImage and skip its build. The image must be present
    locally.

.PARAMETER AppVersion
    Version passed to the Nuitka build. Defaults to 1.0.0.

.PARAMETER CertPass
    Password for the self-signed certificate. Defaults to $env:CERT_PASS, then
    to MyStrongPassword.

.PARAMETER BuildToolsImage
    Overrides the auto-detected Visual Studio Build Tools base image.

.PARAMETER Isolation
    Optional Docker isolation override (hyperv or process).

.PARAMETER CpuCount
    Number of CPUs assigned to the Nuitka container. Defaults to all logical
    processors reported by the host.

.PARAMETER Memory
    Memory assigned to Docker build steps and the Nuitka container. Defaults to
    half of the host's physical memory, capped at 16 GiB.

.PARAMETER CacheVolume
    Docker volume used for persistent Nuitka compiler caches. Defaults to a
    host-OS-specific volume name.

.PARAMETER CacheDirectory
    Optional host directory mounted instead of the cache volume. Use this with
    actions/cache in CI.

.PARAMETER Fingerprint
    Tooling fingerprint stored as an image label. Computed from the Dockerfiles,
    requirements.lock and nuitka-build.py when omitted.

.PARAMETER TryPullBase
    Pull BaseImage first and skip the base build when the pull succeeds.

.PARAMETER PushBase
    Push BaseImage after it has been built (never pushed when pulled/skipped).

.PARAMETER TryPullTooling
    Pull ToolingImage and reuse it when its fingerprint label matches.

.PARAMETER PushTooling
    Push ToolingImage after it has been built.

.PARAMETER ToolingOnly
    Prepare the tooling image and exit. No application sources or certificate
    are required.

.PARAMETER RunTests
    Run the unit test suite before compiling.

.PARAMETER UseBuildKit
    Use BuildKit instead of the classic builder. BuildKit is off by default
    because it cannot execute Windows RUN steps on many engines.

.PARAMETER NoCache
    Disable the Docker build cache.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-docker.ps1 -AppVersion 1.0.0

.EXAMPLE
    .\scripts\build-docker.ps1 -ToolingOnly -ToolingImage herominer:tooling-ltsc2022 -Isolation process
#>
[CmdletBinding()]
param(
    [string]$BaseImage,
    [Alias('AppImage')][string]$ToolingImage,
    [string]$AppVersion = '1.0.0',
    [string]$CertPass = $env:CERT_PASS,
    [string]$BuildToolsImage,
    [string]$Isolation,
    [int]$CpuCount,
    [string]$Memory,
    [string]$CacheVolume,
    [string]$CacheDirectory,
    [string]$Fingerprint,
    [switch]$TryPullBase,
    [switch]$PushBase,
    [switch]$TryPullTooling,
    [switch]$PushTooling,
    [switch]$SkipToolingBuild,
    [switch]$ToolingOnly,
    [switch]$RunTests,
    [switch]$UseBuildKit,
    [switch]$NoCache
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

function Invoke-Docker {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    Write-Host ("> docker " + ($Arguments -join ' '))
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $exitCode = 0
    try {
        & docker @Arguments 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) {
                $message = $_.Exception.Message
                if ($message) { Write-Output $message }
            }
            elseif ($_ -is [System.Management.Automation.RemoteException]) {
                if ($_.Message) { Write-Output $_.Message }
            }
            else {
                Write-Output $_
            }
        }
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previous
    }
    if ($exitCode -ne 0) {
        throw "docker $($Arguments[0]) failed with exit code $exitCode"
    }
}

function Invoke-DockerCapture {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & docker @Arguments 2>$null
        return [pscustomobject]@{
            Output   = $output
            ExitCode = $LASTEXITCODE
        }
    }
    finally {
        $ErrorActionPreference = $previous
    }
}

function Wait-ContainerState {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Name
    )

    while ($true) {
        Start-Sleep -Seconds 2
        $result = Invoke-DockerCapture -Arguments @('inspect', '--format', '{{json .State}}', $Name)
        if ($result.ExitCode -ne 0) {
            throw "Could not inspect container $Name"
        }
        $state = ($result.Output | Out-String | ConvertFrom-Json)
        if (-not $state.Running) {
            return $state
        }
    }
}

function Invoke-TransientContainer {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$CreateArguments
    )

    $name = "herominer-job-$([guid]::NewGuid().ToString('N').Substring(0, 12))"
    try {
        Invoke-Docker -Arguments (@('create', '--name', $name) + $CreateArguments)
        Invoke-Docker -Arguments @('start', $name)
        $state = Wait-ContainerState -Name $name
        Invoke-Docker -Arguments @('logs', '--tail', '2000', $name)
        if ($state.Status -ne 'exited' -or [int]$state.ExitCode -ne 0) {
            throw "Container $name $($state.Status) (exit $($state.ExitCode))"
        }
    }
    finally {
        Invoke-DockerCapture -Arguments @('rm', '-f', $name) | Out-Null
    }
}

function Get-ToolingFingerprint {
    $files = @('base.Dockerfile', 'windows.Dockerfile', 'requirements.lock', 'nuitka-build.py')
    $parts = foreach ($file in $files) {
        $path = Join-Path $repoRoot $file
        if (-not (Test-Path -LiteralPath $path)) {
            throw "Fingerprint input is missing: $file"
        }
        (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    $text = $parts -join "`n"
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($text))
    }
    finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes)).Replace('-', '').ToLowerInvariant()
}

if ($env:OS -ne 'Windows_NT') {
    throw 'This script only supports Windows container builds.'
}

$info = Invoke-DockerCapture -Arguments @('info', '--format', '{{.OSType}}')
if ($info.ExitCode -ne 0) {
    throw 'Unable to query Docker. Is the Docker daemon running?'
}
$serverOs = "$($info.Output)".Trim()
if ($serverOs -ne 'windows') {
    throw "Docker is running in '$serverOs' containers mode. Switch Docker Desktop to Windows containers and retry."
}

$hostBuild = [Environment]::OSVersion.Version.Build
if ($hostBuild -lt 17763) {
    throw "Unsupported Windows host build $hostBuild. Windows 10 1809 or newer is required."
}

# Windows Server defaults to process isolation; Windows clients default to
# Hyper-V. Only Hyper-V containers accept explicit CPU and memory limits.
$isServer = (Get-CimInstance Win32_OperatingSystem).ProductType -ne 1
if (-not $Isolation) {
    $Isolation = if ($isServer) { 'process' } else { 'hyperv' }
}

if ($hostBuild -lt 20348) {
    $osSuffix = '1809'
    $detectedBuildToolsImage = 'amitie10g/visualstudio2022-workload-vctools:ltsc2019'
}
else {
    $osSuffix = 'ltsc2022'
    $detectedBuildToolsImage = 'amitie10g/visualstudio2022-workload-vctools:ltsc2022'
}

if (-not $BuildToolsImage) {
    $BuildToolsImage = $detectedBuildToolsImage
}
if (-not $BaseImage) {
    $BaseImage = "herominer:builder-py313-$osSuffix"
}
if (-not $ToolingImage) {
    $ToolingImage = "herominer:tooling-$osSuffix"
}
if (-not $CertPass) {
    $CertPass = 'MyStrongPassword'
}
if (-not $Fingerprint) {
    $Fingerprint = Get-ToolingFingerprint
}

$hostComputer = Get-CimInstance Win32_ComputerSystem
if ($CpuCount -le 0) {
    $CpuCount = [int]$hostComputer.NumberOfLogicalProcessors
}
if (-not $Memory) {
    $memoryGiB = [math]::Max(2, [math]::Min(16, [math]::Floor(($hostComputer.TotalPhysicalMemory / 1GB) / 2)))
    $Memory = "${memoryGiB}g"
}
if (-not $CacheVolume) {
    $CacheVolume = "herominer-nuitka-cache-$osSuffix"
}

$useBuildKit = $false
$oldBuildKit = $env:DOCKER_BUILDKIT
if ($UseBuildKit) {
    $buildx = Invoke-DockerCapture -Arguments @('buildx', 'version')
    if ($buildx.ExitCode -ne 0) {
        throw 'BuildKit requested but the buildx plugin is not available.'
    }
    $useBuildKit = $true
    $env:DOCKER_BUILDKIT = '1'
}
else {
    $env:DOCKER_BUILDKIT = '0'
}

$commonArgs = @('build')
if ($useBuildKit) {
    $commonArgs += '--progress=plain'
}
if ($Isolation -and -not $useBuildKit) {
    $commonArgs += @('--isolation', $Isolation)
}
if ($Isolation -ne 'process') {
    $commonArgs += @('--memory', $Memory)
}
if ($NoCache) {
    $commonArgs += '--no-cache'
}

Write-Host "Host build   : $hostBuild"
Write-Host "Base image   : $BaseImage"
Write-Host "Tools image  : $BuildToolsImage"
Write-Host "Tooling image: $ToolingImage"
Write-Host "Fingerprint  : $Fingerprint"
Write-Host "App version  : $AppVersion"
Write-Host "Builder      : $(if ($useBuildKit) { 'BuildKit' } else { 'classic' })"
Write-Host "Nuitka CPUs  : $CpuCount"
Write-Host "Nuitka memory: $Memory"
Write-Host "Nuitka cache : $(if ($CacheDirectory) { $CacheDirectory } else { $CacheVolume })"

$skipToolingBuild = $false
if ($SkipToolingBuild) {
    $inspect = Invoke-DockerCapture -Arguments @('image', 'inspect', $ToolingImage)
    if ($inspect.ExitCode -ne 0) {
        throw "Tooling image is not available locally: $ToolingImage"
    }
    Write-Host 'Skipping tooling build; using the existing image.'
    $skipToolingBuild = $true
}
elseif ($TryPullTooling) {
    Write-Host "Trying to pull tooling image $ToolingImage..."
    $pull = Invoke-DockerCapture -Arguments @('pull', $ToolingImage)
    if ($pull.ExitCode -eq 0) {
        $label = Invoke-DockerCapture -Arguments @(
            'inspect', '--format',
            '{{ index .Config.Labels "io.herominer.tooling.fingerprint" }}',
            $ToolingImage
        )
        $labelText = "$($label.Output)".Trim()
        if ($label.ExitCode -eq 0 -and $labelText -eq $Fingerprint) {
            Write-Host 'Tooling fingerprint matches; skipping tooling build.'
            $skipToolingBuild = $true
        }
        else {
            Write-Host 'Pulled tooling image fingerprint does not match; rebuilding.'
        }
    }
    else {
        Write-Host 'Tooling image not available; it will be built.'
    }
}

try {
    if (-not $skipToolingBuild) {
        $skipBaseBuild = $false
        if ($TryPullBase) {
            Write-Host "Trying to pull base image $BaseImage..."
            $pulled = Invoke-DockerCapture -Arguments @('pull', $BaseImage)
            if ($pulled.ExitCode -eq 0) {
                Write-Host 'Base image pulled; skipping base build.'
                $skipBaseBuild = $true
            }
            else {
                Write-Host 'Base image not available; it will be built.'
            }
        }

        if (-not $skipBaseBuild) {
            $baseArgs = $commonArgs + @(
                '-f', 'base.Dockerfile',
                '--build-arg', "BUILD_TOOLS_IMAGE=$BuildToolsImage",
                '-t', $BaseImage,
                '.'
            )
            $baseStart = Get-Date
            Invoke-Docker -Arguments $baseArgs
            $baseElapsed = (Get-Date) - $baseStart
            Write-Host ("Base image built in {0:n1} min." -f $baseElapsed.TotalMinutes)
            if ($PushBase) {
                Invoke-Docker -Arguments @('push', $BaseImage)
            }
        }

        $toolingArgs = $commonArgs + @(
            '-f', 'windows.Dockerfile',
            '--target', 'tooling',
            '--build-arg', "BASE_IMAGE=$BaseImage",
            '--label', "io.herominer.tooling.fingerprint=$Fingerprint",
            '--label', 'org.opencontainers.image.source=https://github.com/nelu/herominer',
            '-t', $ToolingImage,
            '.'
        )
        $toolingStart = Get-Date
        Invoke-Docker -Arguments $toolingArgs
        $toolingElapsed = (Get-Date) - $toolingStart
        Write-Host ("Tooling image built in {0:n1} min." -f $toolingElapsed.TotalMinutes)

        if ($PushTooling) {
            Invoke-Docker -Arguments @('push', $ToolingImage)
        }
    }

    if ($ToolingOnly) {
        Write-Host "Tooling image ready: $ToolingImage"
        return
    }

    $configDir = Join-Path $repoRoot 'config'
    if (-not (Test-Path -LiteralPath $configDir)) {
        [void][IO.Directory]::CreateDirectory($configDir)
    }
    $certFiles = @('myapp.pfx', 'ca.crt', 'ca.key')
    $missingCert = @($certFiles | Where-Object { -not (Test-Path -LiteralPath (Join-Path $configDir $_)) })
    if ($missingCert.Count -gt 0) {
        Write-Host "Generating the self-signed certificate into $configDir..."
        Invoke-TransientContainer -CreateArguments @(
            '--env', "CERT_PASS=$CertPass",
            '--env', 'CERT_DIR=C:/cert',
            '--mount', "type=bind,source=$repoRoot,target=C:\app,readonly",
            '--mount', "type=bind,source=$configDir,target=C:\cert",
            $ToolingImage,
            'bash ./scripts/generate-cert.sh'
        )
    }

    $cacheMount = "type=volume,source=$CacheVolume,target=C:\nuitka-cache"
    if ($CacheDirectory) {
        $cachePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($CacheDirectory)
        [void][IO.Directory]::CreateDirectory($cachePath)
        $cacheMount = "type=bind,source=$cachePath,target=C:\nuitka-cache"
        Write-Host "Nuitka cache directory: $cachePath"
    }

    $env:APP_VERSION = $AppVersion
    $env:CERT_PASS = $CertPass
    $containerName = "herominer-build-$([guid]::NewGuid().ToString('N').Substring(0, 12))"
    $buildCommand = if ($RunTests) { 'bash ./build.nuitka.sh --tests' } else { 'bash ./build.nuitka.sh' }

    $createArgs = @('create', '--name', $containerName)
    if ($Isolation) {
        $createArgs += @('--isolation', $Isolation)
    }
    if ($Isolation -ne 'process') {
        $createArgs += @('--cpu-count', "$CpuCount", '--memory', $Memory)
    }
    $createArgs += @(
        '--env', 'APP_VERSION',
        '--env', 'CERT_PASS',
        '--env', 'NUITKA_CACHE_DIR=C:\nuitka-cache',
        '--env', 'RELEASE_DIR=C:/out',
        '--mount', "type=bind,source=$repoRoot,target=C:\app,readonly",
        '--mount', $cacheMount,
        $ToolingImage,
        $buildCommand
    )

    $buildStart = Get-Date
    Invoke-Docker -Arguments $createArgs
    Invoke-Docker -Arguments @('start', $containerName)
    $state = Wait-ContainerState -Name $containerName
    Invoke-Docker -Arguments @('logs', '--tail', '2000', $containerName)
    if ($state.Status -ne 'exited' -or [int]$state.ExitCode -ne 0) {
        Write-Warning "Build container '$containerName' was retained for inspection."
        Write-Host "  docker logs $containerName"
        Write-Host "  docker inspect $containerName"
        Write-Host "  docker diff $containerName"
        Write-Host "  docker rm $containerName"
        throw "Nuitka build container $($state.Status) (exit $($state.ExitCode))"
    }

    $releaseDir = Join-Path $repoRoot 'release'
    [void][IO.Directory]::CreateDirectory($releaseDir)
    $staging = $null
    $staging = New-Item -ItemType Directory -Path (Join-Path $releaseDir ('.build-' + [guid]::NewGuid().ToString('N')))
    try {
        foreach ($artifact in @('cli.exe', 'run.cmd')) {
            Invoke-Docker -Arguments @(
                'cp', "${containerName}:C:/out/$artifact", (Join-Path $staging.FullName $artifact)
            )
        }

        $cliPath = Join-Path $staging.FullName 'cli.exe'
        $cliFileVersion = (Get-Item -LiteralPath $cliPath).VersionInfo.FileVersion
        if ($cliFileVersion -ne $AppVersion -and -not $cliFileVersion.StartsWith("$AppVersion.")) {
            throw "cli.exe version '$cliFileVersion' does not match requested version '$AppVersion'."
        }

        $signature = Get-AuthenticodeSignature -LiteralPath $cliPath
        if ($signature.SignatureType -ne 'Authenticode' -or -not $signature.SignerCertificate) {
            throw 'cli.exe does not contain an Authenticode signature.'
        }
        Write-Host "cli.exe signature: $($signature.Status) ($($signature.SignerCertificate.Subject))"

        $runCommand = Get-Content -LiteralPath (Join-Path $staging.FullName 'run.cmd') -Raw
        if ($runCommand -notmatch [regex]::Escape('cli.exe')) {
            throw 'run.cmd does not reference cli.exe.'
        }

        $smokeArgs = @()
        if ($Isolation -ne 'process') {
            $smokeArgs += @('--cpu-count', '2', '--memory', '4g')
        }
        $smokeArgs += @(
            '--env', 'HM_DISABLE_REDIS_LOGGING=1',
            '--mount', "type=bind,source=$repoRoot,target=C:\app,readonly",
            '--mount', "type=bind,source=$($staging.FullName),target=C:\artifacts,readonly",
            $ToolingImage,
            'bash ./scripts/test-release.sh C:/artifacts'
        )
        Invoke-TransientContainer -CreateArguments $smokeArgs

        foreach ($artifact in @('cli.exe', 'run.cmd')) {
            $source = Join-Path $staging.FullName $artifact
            $destination = Join-Path $releaseDir $artifact
            if ([IO.File]::Exists($destination)) {
                [IO.File]::Replace(
                    $source,
                    $destination,
                    [System.Management.Automation.Language.NullString]::Value
                )
            }
            else {
                [IO.File]::Move($source, $destination)
            }
        }
    }
    finally {
        if ($staging -and (Test-Path -LiteralPath $staging.FullName)) {
            Remove-Item -LiteralPath $staging.FullName -Recurse -Force
        }
    }

    Invoke-Docker -Arguments @('rm', $containerName)

    $buildElapsed = (Get-Date) - $buildStart
    Write-Host ("Nuitka artifacts built and extracted in {0:n1} min." -f $buildElapsed.TotalMinutes)
    Get-FileHash -Algorithm SHA256 -LiteralPath (
        @('cli.exe', 'run.cmd') | ForEach-Object { Join-Path $releaseDir $_ }
    ) | ForEach-Object { Write-Host "$($_.Path): $($_.Hash)" }

    Write-Host ''
    Write-Host 'Done:'
    Write-Host "  base image : $BaseImage"
    Write-Host "  tooling    : $ToolingImage"
    Write-Host "  artifacts  : $releaseDir"
}
finally {
    $env:DOCKER_BUILDKIT = $oldBuildKit
}
