param(
    [ValidateSet("exec", "start", "stop", "status", "health")]
    [string]$Action = "exec"
)
$ErrorActionPreference = "Stop"
$HostAddr = if ($env:GLIDE_HOST) { $env:GLIDE_HOST } else { "127.0.0.1" }
$Port = if ($env:GLIDE_PORT) { [int]$env:GLIDE_PORT } else { 11435 }
if (@("127.0.0.1", "localhost", "::1") -notcontains $HostAddr) {
    Write-Error "loopback host required"
    exit 2
}
$HarnessHome = if ($env:SF_HARNESS_HOME) { $env:SF_HARNESS_HOME } else { Join-Path $HOME ".software-factory" }
$Model = if ($env:GLIDE_MODEL) { $env:GLIDE_MODEL } else { Join-Path $HarnessHome "models\fastino_GLiDE-9B-Q5_K_S.gguf" }
$CmdObj = Get-Command llama-server.exe -ErrorAction SilentlyContinue
if (-not $CmdObj) { $CmdObj = Get-Command llama-server -ErrorAction SilentlyContinue }
$Bin = if ($env:GLIDE_SERVER_BIN) { $env:GLIDE_SERVER_BIN } elseif ($CmdObj) { $CmdObj.Source } else { Join-Path $HOME ".local\bin\llama-server.exe" }
$LogFile = if ($env:GLIDE_LOG_FILE) { $env:GLIDE_LOG_FILE } else { Join-Path $env:TEMP "llama-glide-9b.log" }
$HealthUrl = "http://${HostAddr}:${Port}/health"
$ServerArgs = @("-m", $Model, "--host", $HostAddr, "--port", "$Port", "-ngl", "99", "-fa", "on", "-c", "4096", "-np", "4", "-kvu", "--cache-ram", "0", "--no-webui", "--no-reasoning-preserve")

switch ($Action) {
    { $_ -in @("status", "health") } {
        $resp = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2
        Write-Output $resp.Content
        exit 0
    }
    "stop" {
        $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $conns) {
            if ($c.OwningProcess -gt 0) {
                Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
            }
        }
        exit 0
    }
    "start" {
        try {
            $null = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2
            Write-Output (@{ status = "already_running"; host = $HostAddr; port = $Port } | ConvertTo-Json -Compress)
            exit 0
        } catch {
        }
        Start-Process -FilePath $Bin -ArgumentList $ServerArgs -RedirectStandardOutput $LogFile -RedirectStandardError ($LogFile + ".err") -WindowStyle Hidden
        for ($i = 0; $i -lt 60; $i++) {
            try {
                $null = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 1
                Write-Output (@{ status = "started"; host = $HostAddr; port = $Port } | ConvertTo-Json -Compress)
                exit 0
            } catch {
                Start-Sleep -Milliseconds 250
            }
        }
        Write-Error ("timeout waiting for " + $HealthUrl + " (see " + $LogFile + ")")
        exit 1
    }
    "exec" {
        & $Bin @ServerArgs
        exit $LASTEXITCODE
    }
}
