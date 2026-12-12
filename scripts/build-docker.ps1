<#
.SYNOPSIS
    Builds the HeroMiner Windows executable with a committed build-cache image.

.DESCRIPTION
    A single Dockerfile builds the builder image (Visual Studio toolchain, Python,
    Git Bash and the Python dependencies). Each successful build container is
    committed into a build-cache image whose writable layer holds the warm Nuitka
    cache, so the next build starts from the previous build's cache. The
    application sources and the build output are mounted, so only the Nuitka
    cache enters the committed layer.

    The build-cache image published by CI is the docker commit from the most
    recent build; there is no separate cache-seed stage, cache volume or
    reseeding step.

.PARAMETER BuilderImage
    Builder image tag. Defaults to herominer:builder-py313-<osSuffix>.

.PARAMETER CacheImage
    Build-cache image tag to use or produce. Defaults to
    herominer:build-cache-<osSuffix>.

.PARAMETER SkipBuild
    Resolve the builder and build-cache images, then exit.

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

.PARAMETER Fingerprint
    Build fingerprint stored as an image label. Computed from the Dockerfile,
    requirements.lock and build.nuitka.sh when omitted.

.PARAMETER TryPullBuilder
    Pull BuilderImage and reuse it when its fingerprint label matches.

.PARAMETER PushBuilder
    Push BuilderImage after it has been built (never pushed when pulled/skipped).

.PARAMETER TryPullCache
    Pull CacheImage and reuse it when its fingerprint label matches.

.PARAMETER PushCache
    Push CacheImage after a build container has been committed.

.PARAMETER ResetCache
    Remove the local CacheImage so the next build starts from the builder image
    and flattens the committed layer chain.

.PARAMETER NoCommitCache
    Run the build without committing the build container to CacheImage.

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
    .\scripts\build-docker.ps1 -TryPullBuilder -TryPullCache -PushCache -Isolation process
#>
[CmdletBinding()]
param(
    [string]$BuilderImage,
    [string]$CacheImage,
    [switch]$SkipBuild,
    [string]$AppVersion = '1.0.0',
    [string]$CertPass = $env:CERT_PASS,
    [string]$BuildToolsImage,
    [string]$Isolation,
    [int]$CpuCount,
    [string]$Memory,
    [string]$Fingerprint,
    [switch]$TryPullBuilder,
    [switch]$PushBuilder,
    [switch]$TryPullCache,
    [switch]$PushCache,
    [switch]$ResetCache,
    [switch]$NoCommitCache,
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

function Get-ImageFingerprint {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Image
    )

    $result = Invoke-DockerCapture -Arguments @('inspect', '--format', '{{json .Config.Labels}}', $Image)
    if ($result.ExitCode -ne 0) {
        return $null
    }
    $text = "$($result.Output)".Trim()
    if (-not $text -or $text -eq 'null') {
        return $null
    }
    try {
        $labels = $text | ConvertFrom-Json
    }
    catch {
        return $null
    }
    $property = $labels.PSObject.Properties['io.herominer.build.fingerprint']
    if ($null -eq $property) {
        return $null
    }
    return "$($property.Value)"
}

function Get-BuildFingerprint {
    $files = @('Dockerfile', 'requirements.lock', 'build.nuitka.sh')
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
if (-not $BuilderImage) {
    $BuilderImage = "herominer:builder-py313-$osSuffix"
}
if (-not $CacheImage) {
    $CacheImage = "herominer:build-cache-$osSuffix"
}
if (-not $CertPass) {
    $CertPass = 'MyStrongPassword'
}
if (-not $Fingerprint) {
    $Fingerprint = Get-BuildFingerprint
}

$hostComputer = Get-CimInstance Win32_ComputerSystem
if ($CpuCount -le 0) {
    $CpuCount = [int]$hostComputer.NumberOfLogicalProcessors
}
if (-not $Memory) {
    $memoryGiB = [math]::Max(2, [math]::Min(16, [math]::Floor(($hostComputer.TotalPhysicalMemory / 1GB) / 2)))
    $Memory = "${memoryGiB}g"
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
Write-Host "Builder image: $BuilderImage"
Write-Host "Tools image  : $BuildToolsImage"
Write-Host "Cache image  : $CacheImage"
Write-Host "Fingerprint  : $Fingerprint"
Write-Host "App version  : $AppVersion"
Write-Host "Builder      : $(if ($useBuildKit) { 'BuildKit' } else { 'classic' })"
Write-Host "Nuitka CPUs  : $CpuCount"
Write-Host "Nuitka memory: $Memory"

try {
    $builderReady = $false
    if ($TryPullBuilder) {
        Write-Host "Trying to pull builder image $BuilderImage..."
        $pull = Invoke-DockerCapture -Arguments @('pull', $BuilderImage)
        if ($pull.ExitCode -eq 0) {
            $label = Get-ImageFingerprint -Image $BuilderImage
            if ($label -eq $Fingerprint) {
                Write-Host 'Builder fingerprint matches; skipping builder build.'
                $builderReady = $true
            }
            else {
                Write-Host 'Pulled builder fingerprint does not match; rebuilding.'
            }
        }
        else {
            Write-Host 'Builder image not available; it will be built.'
        }
    }

    if (-not $builderReady) {
        $builderArgs = $commonArgs + @(
            '-f', 'Dockerfile',
            '--build-arg', "BUILD_TOOLS_IMAGE=$BuildToolsImage",
            '--label', "io.herominer.build.fingerprint=$Fingerprint",
            '--label', 'org.opencontainers.image.source=https://github.com/nelu/herominer',
            '-t', $BuilderImage,
            '.'
        )
        $builderStart = Get-Date
        Invoke-Docker -Arguments $builderArgs
        $builderElapsed = (Get-Date) - $builderStart
        Write-Host ("Builder image built in {0:n1} min." -f $builderElapsed.TotalMinutes)
        if ($PushBuilder) {
            Invoke-Docker -Arguments @('push', $BuilderImage)
        }
    }

    if ($ResetCache) {
        Write-Host "Resetting local build-cache image $CacheImage..."
        Invoke-DockerCapture -Arguments @('rmi', '-f', $CacheImage) | Out-Null
    }

    $cacheReady = $false
    if (-not $ResetCache) {
        if ($TryPullCache) {
            Write-Host "Trying to pull build-cache image $CacheImage..."
            $pull = Invoke-DockerCapture -Arguments @('pull', $CacheImage)
            if ($pull.ExitCode -ne 0) {
                Write-Host 'Build-cache image not available; starting from the builder image.'
            }
        }

        $label = Get-ImageFingerprint -Image $CacheImage
        if ($label -eq $Fingerprint) {
            Write-Host 'Build-cache fingerprint matches; starting from the committed cache.'
            $cacheReady = $true
        }
        elseif ($label) {
            Write-Host 'Build-cache fingerprint does not match; starting from the builder image.'
        }
    }

    $baseImage = if ($cacheReady) { $CacheImage } else { $BuilderImage }
    if ($SkipBuild) {
        Write-Host "Builder image ready: $BuilderImage"
        Write-Host "Build-cache base   : $baseImage"
        return
    }

    $env:CERT_PASS = $CertPass
    $certDir = Join-Path $repoRoot 'data\certs'
    if (-not (Test-Path -LiteralPath (Join-Path $certDir 'myapp.pfx') -PathType Leaf)) {
        [void][IO.Directory]::CreateDirectory($certDir)
        Write-Host "Generating the self-signed certificate into $certDir..."
        Invoke-TransientContainer -CreateArguments @(
            '--env', 'CERT_PASS',
            '--env', 'CERT_DIR=C:/cert',
            '--mount', "type=bind,source=$repoRoot,target=C:\app,readonly",
            '--mount', "type=bind,source=$certDir,target=C:\cert",
            $baseImage,
            'bash ./scripts/generate-cert.sh'
        )
    }

    $env:APP_VERSION = $AppVersion
    $releaseDir = Join-Path $repoRoot 'release'
    [void][IO.Directory]::CreateDirectory($releaseDir)
    $staging = New-Item -ItemType Directory -Path (Join-Path $releaseDir ('.build-' + [guid]::NewGuid().ToString('N')))
    $moved = $false
    try {
        $containerName = "herominer-build-$([guid]::NewGuid().ToString('N').Substring(0, 12))"
        $buildCommand = if ($RunTests) { 'bash ./build.nuitka.sh --tests' } else { 'bash ./build.nuitka.sh' }
        $outVolume = "herominer-out-$([guid]::NewGuid().ToString('N').Substring(0, 12))"
        Invoke-Docker -Arguments @('volume', 'create', $outVolume) | Out-Null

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
            '--mount', "type=volume,source=$outVolume,target=C:/out",
            $baseImage,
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
            Write-Warning "Build output volume '$outVolume' was retained; remove the container before removing the volume."
            throw "Nuitka build container $($state.Status) (exit $($state.ExitCode))"
        }

        $copyArgs = @(
            '--mount', "type=volume,source=$outVolume,target=C:/out,readonly",
            '--mount', "type=bind,source=$($staging.FullName),target=C:\hostout"
        )
        if ($Isolation) { $copyArgs = @('--isolation', $Isolation) + $copyArgs }
        Invoke-TransientContainer -CreateArguments ($copyArgs + @($baseImage, 'cp /c/out/cli.exe /c/out/run*.cmd /c/hostout/ && MSYS_NO_PATHCONV=1 icacls C:/hostout /grant \*S-1-1-0:F /T'))

        $cliPath = Join-Path $staging.FullName 'cli.exe'
        $runPath = Join-Path $staging.FullName 'run.cmd'
        foreach ($artifact in @($cliPath, $runPath)) {
            if (-not (Test-Path -LiteralPath $artifact -PathType Leaf)) {
                throw "Missing release artifact: $artifact"
            }
        }

        $cliFileVersion = (Get-Item -LiteralPath $cliPath).VersionInfo.FileVersion
        if ($cliFileVersion -ne $AppVersion -and -not $cliFileVersion.StartsWith("$AppVersion.")) {
            throw "cli.exe version '$cliFileVersion' does not match requested version '$AppVersion'."
        }

        $signature = Get-AuthenticodeSignature -LiteralPath $cliPath
        if ($signature.SignatureType -ne 'Authenticode' -or -not $signature.SignerCertificate) {
            throw 'cli.exe does not contain an Authenticode signature.'
        }
        Write-Host "cli.exe signature: $($signature.Status) ($($signature.SignerCertificate.Subject))"

        $runCommand = Get-Content -LiteralPath $runPath -Raw
        if ($runCommand -notmatch [regex]::Escape('cli.exe')) {
            throw 'run.cmd does not reference cli.exe.'
        }

        $smokeArgs = @()
        if ($Isolation -ne 'process') {
            $smokeArgs += @('--cpu-count', '2', '--memory', '4g')
        }
        $smokeArgs += @(
            '--env', 'HM_DISABLE_DB_LOGGING=1',
            '--mount', "type=bind,source=$repoRoot,target=C:\app,readonly",
            '--mount', "type=bind,source=$($staging.FullName),target=C:\artifacts,readonly",
            $baseImage,
            'bash ./scripts/test-release.sh C:/artifacts'
        )
        Invoke-TransientContainer -CreateArguments $smokeArgs

        if (-not $NoCommitCache) {
            Write-Host "Committing build cache to $CacheImage..."
            Invoke-Docker -Arguments @(
                'commit', '--pause=false',
                '--change', "LABEL io.herominer.build.fingerprint=$Fingerprint",
                '--change', 'LABEL org.opencontainers.image.source=https://github.com/nelu/herominer',
                $containerName, $CacheImage
            )
            if ($PushCache) {
                Invoke-Docker -Arguments @('push', $CacheImage)
            }
        }

        Invoke-Docker -Arguments @('rm', $containerName)
        Invoke-Docker -Arguments @('volume', 'rm', $outVolume) | Out-Null

        foreach ($artifact in @('cli.exe', 'run.cmd')) {
            $source = Join-Path $staging.FullName $artifact
            $destination = Join-Path $releaseDir $artifact
            Copy-Item -LiteralPath $source -Destination $destination -Force
        }
        $moved = $true

        $buildElapsed = (Get-Date) - $buildStart
        Write-Host ("Nuitka artifacts built and extracted in {0:n1} min." -f $buildElapsed.TotalMinutes)
        Get-FileHash -Algorithm SHA256 -LiteralPath (
            @('cli.exe', 'run.cmd') | ForEach-Object { Join-Path $releaseDir $_ }
        ) | ForEach-Object { Write-Host "$($_.Path): $($_.Hash)" }
    }
    finally {
        if ($moved -and (Test-Path -LiteralPath $staging.FullName)) {
            Remove-Item -LiteralPath $staging.FullName -Recurse -Force
        }
        elseif (-not $moved -and (Test-Path -LiteralPath $staging.FullName)) {
            Write-Warning "Build staging directory retained for inspection: $($staging.FullName)"
        }
    }

    Write-Host ''
    Write-Host 'Done:'
    Write-Host "  builder   : $BuilderImage"
    Write-Host "  build-cache: $CacheImage"
    Write-Host "  artifacts : $releaseDir"
}
finally {
    $env:DOCKER_BUILDKIT = $oldBuildKit
}
