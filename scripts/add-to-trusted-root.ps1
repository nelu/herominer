# Define parameters
param(
    [string]$certPfxPath,
    [string]$pfxPassword
)

if (-not $certPfxPath) {
    $certDir = if ($env:CERT_DIR) { $env:CERT_DIR } else { Join-Path (Split-Path -Parent $PSScriptRoot) 'data\certs' }
    $certPfxPath = Join-Path $certDir 'myapp.pfx'
}
if (-not $pfxPassword) {
    $pfxPassword = if ($env:CERT_PASS) { $env:CERT_PASS } else { 'MyStrongPassword' }
}
$certPfxPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($certPfxPath)

# Ensure the script runs as Administrator (UAC Prompt)
$scriptPath = $MyInvocation.MyCommand.Definition
$arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -certPfxPath `"$certPfxPath`" -pfxPassword `"$pfxPassword`""

If (-Not ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole] "Administrator")) {
    Write-Host "This script requires administrator privileges. Restarting with elevated permissions..." -ForegroundColor Yellow
    Start-Process PowerShell -ArgumentList $arguments -Verb RunAs
    Exit  # Prevent the non-admin process from continuing
}


# Check if certificate file exists
if (-not (Test-Path -LiteralPath $certPfxPath -PathType Leaf)) {
    Write-Host "Error: Certificate file not found at $certPfxPath" -ForegroundColor Red
    exit 1
}

# Import the certificate into Trusted Root Authorities
Write-Host "Adding certificate to Trusted Root Authorities..."
Import-PfxCertificate -FilePath $certPfxPath -CertStoreLocation Cert:\LocalMachine\Root -Password (ConvertTo-SecureString -String $pfxPassword -Force -AsPlainText)

Write-Host "Certificate successfully added to Trusted Root Authorities!" -ForegroundColor Green
