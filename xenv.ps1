# xenv.ps1 - ambiente Xilinx 2022.2 per LibreSDR (PowerShell). Uso:  . .\xenv.ps1   (con il punto iniziale!)
$bats = @('F:\VITIS\Vitis\2022.2\settings64.bat', 'F:\VITIS\Vivado\2022.2\settings64.bat')
foreach ($b in $bats) {
    if (-not (Test-Path $b)) { Write-Host "MANCA $b" -ForegroundColor Red; return }
    cmd /c "call $b >nul 2>&1 && set" | ForEach-Object {
        if ($_ -match '^([^=]+)=(.*)$') { Set-Item -Path ("env:" + $matches[1]) -Value $matches[2] }
    }
}
$env:LSDR = $PSScriptRoot
Set-Location $PSScriptRoot
Write-Host "Ambiente pronto in $PSScriptRoot" -ForegroundColor Green
foreach ($t in 'xsct', 'vivado') {
    $c = Get-Command $t -ErrorAction SilentlyContinue
    if ($c) { Write-Host ("{0,-7} {1}" -f $t, $c.Source) } else { Write-Host "$t NON TROVATO" -ForegroundColor Red }
}
