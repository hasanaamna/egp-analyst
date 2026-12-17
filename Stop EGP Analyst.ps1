# VDT EGP Analyst: stops the offline engine and closes the app window.
# The engine is the python program that listens on the port (8765, or EGP_PORT) and runs egp_engine.py.
$port = 8765
if ($env:EGP_PORT) { $port = [int]$env:EGP_PORT }

# 1. Close the app window. Only for the normal port, only a window titled exactly "VDT EGP Analyst", and only by asking it to close.
if ($port -eq 8765) {
    try {
        Get-Process -Name msedge, chrome -ErrorAction SilentlyContinue |
            Where-Object { $_.MainWindowTitle -eq 'VDT EGP Analyst' } |
            ForEach-Object { [void]$_.CloseMainWindow() }
    } catch { }
}

# 2. Stop the engine and anything it started.
$stopped = 0
$other = 0
$ids = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
foreach ($id in $ids) {
    $p = Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = ' + $id) -ErrorAction SilentlyContinue
    if ($p -and $p.CommandLine -like '*egp_engine.py*') {
        & taskkill.exe /PID $id /T /F | Out-Null
        $stopped++
    } elseif ($p) {
        $other++
        Write-Host ('Port ' + $port + ' is used by another program (' + $p.Name + '). It was left alone.')
    }
}
if ($stopped -gt 0) { Write-Host 'EGP Analyst stopped.' } elseif ($other -eq 0) { Write-Host 'EGP Analyst was not running.' }
Start-Sleep -Seconds 2
if ($other -gt 0) { exit 1 }
exit 0
