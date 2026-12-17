# Pin the WSL2 VM so Windows does not reclaim it while containers are running.
#
# Symptom this fixes: containers show "Exited (255)" a couple of minutes after
# the last wsl.exe call returns, with no application log and no OOM. The VM was
# torn down, not the app.
#
# Idempotent: starts one "sleep infinity" process only when none is running, so
# repeated logon triggers do not pile up wsl.exe processes.
param([string]$Distro = 'Ubuntu')

$ka = @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*sleep*infinity*' })
$action = 'skipped'
if ($ka.Count -eq 0) {
    Start-Process -FilePath 'wsl.exe' -ArgumentList '-d', $Distro, '--', 'sleep', 'infinity' -WindowStyle Hidden
    $action = 'started'
}
$line = '{0} action={1} running={2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $action, $ka.Count
Add-Content -LiteralPath (Join-Path $PSScriptRoot 'keepalive.log') -Value $line -Encoding utf8