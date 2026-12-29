$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv package manager for Windows..."
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$HOME\.local\bin;$env:Path"
}

$PyCmd = $null
if (Get-Command python -ErrorAction SilentlyContinue) {
    $PyCmd = "python"
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $PyCmd = "py"
} else {
    Write-Host "Provisioning Python 3.12 via uv..."
    uv python install 3.12
    $PyCmd = (uv python find 3.12)
}

& $PyCmd "$ScriptDir\install_blueprint.py" @args

$UserBin = "$HOME\.local\bin"
$CurrentUserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($CurrentUserPath -notlike "*$UserBin*") {
    [Environment]::SetEnvironmentVariable("Path", "$CurrentUserPath;$UserBin", "User")
    Write-Host "Added $UserBin to Windows User PATH (restart terminal to pick up sf-gates)."
}
