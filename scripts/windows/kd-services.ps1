<#
  Start / stop / inspect the Knowledge Desk container inside WSL2.

  Why this exists: on Windows the WSL2 VM is reclaimed about two minutes after
  the last wsl.exe call returns. Containers inside it then show "Exited (255)"
  even though nothing is wrong with the image or the app. A long-running
  "sleep infinity" process keeps the VM alive.

  Usage:
    .\kd-services.ps1 start    # pin the VM, start the container, wait for health
    .\kd-services.ps1 stop     # stop the container and release the pin
    .\kd-services.ps1 status   # container state, pin state, autostart state

  To pin the VM on every logon without admin rights, point a shortcut in
  shell:startup at:
    wscript.exe "<path>\kd-keepalive.vbs"
  or run kd-keepalive.ps1 from a login-triggered task.
#>
param(
    [ValidateSet('start', 'stop', 'status')]
    [string]$Action = 'start',
    [string]$Distro = 'Ubuntu',
    [string]$Container = 'knowledge-desk',
    [int]$Port = 8100,
    [int]$TimeoutSeconds = 120
)

function Get-KeepAlive {
    @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*sleep*infinity*' })
}

function Start-KeepAlive {
    if ((Get-KeepAlive).Count -eq 0) {
        Start-Process -FilePath 'wsl.exe' -ArgumentList '-d', $Distro, '--', 'sleep', 'infinity' -WindowStyle Hidden
        Start-Sleep -Seconds 4
        Write-Host '[keepalive] started, WSL2 VM pinned' -ForegroundColor DarkGray
    }
    else {
        Write-Host '[keepalive] already running' -ForegroundColor DarkGray
    }
}

function Test-Health {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/health" -UseBasicParsing -TimeoutSec 3
        return $r.StatusCode -eq 200
    }
    catch { return $false }
}

switch ($Action) {
    'start' {
        Start-KeepAlive
        wsl.exe -d $Distro -- docker start $Container | Out-Null
        Write-Host "[docker] starting $Container ..."
        $ok = $false
        for ($i = 0; $i -lt $TimeoutSeconds / 2; $i++) {
            Start-Sleep -Seconds 2
            if (Test-Health) { $ok = $true; break }
        }
        if ($ok) {
            Write-Host "[ok] http://127.0.0.1:$Port" -ForegroundColor Green
        }
        else {
            Write-Host "[!!] not healthy after $TimeoutSeconds s. Check: wsl -d $Distro -- docker logs --tail 50 $Container" -ForegroundColor Yellow
        }
    }
    'stop' {
        wsl.exe -d $Distro -- docker stop $Container | Out-Null
        Get-KeepAlive | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Write-Host '[stop] container stopped, pin released' -ForegroundColor DarkGray
    }
    'status' {
        wsl.exe -d $Distro -- sh -c "docker ps --filter name=$Container --format '{{.Names}}|{{.Status}}'"
        $ka = Get-KeepAlive
        if ($ka.Count -gt 0) {
            Write-Host ("[keepalive] running x{0}" -f $ka.Count) -ForegroundColor DarkGray
        }
        else {
            Write-Host '[keepalive] NOT running - containers die about two minutes after WSL goes idle' -ForegroundColor Yellow
        }
        if (Test-Health) {
            Write-Host "[health] http://127.0.0.1:$Port ok" -ForegroundColor Green
        }
        else {
            Write-Host "[health] http://127.0.0.1:$Port not responding" -ForegroundColor Yellow
        }
    }
}