# make_boot.ps1 - crea fw\boot\BOOT.BIN (FSBL + bitstream PL + applicazione) per l'avvio autonomo da QSPI.
# Uso (dalla radice del progetto, ambiente Xilinx caricato con  . .\xenv.ps1 ):  .\fw\sw\scripts\make_boot.ps1
$ErrorActionPreference = 'Stop'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..\..')
$fsbl = Join-Path $root 'fw\sw\build\lsdr_platform\zynq_fsbl\fsbl.elf'
$bit  = Join-Path $root 'fw\hw\out\libresdr_base.bit'
$app  = Join-Path $root 'fw\sw\build\lsdr_bringup\Debug\lsdr_bringup.elf'
foreach ($f in @($fsbl, $bit, $app)) { if (-not (Test-Path $f)) { throw "manca $f" } }
$out = Join-Path $root 'fw\boot'
New-Item -ItemType Directory -Force $out | Out-Null
$bif = Join-Path $out 'boot.bif'
@"
the_ROM_image:
{
    [bootloader] $fsbl
    $bit
    $app
}
"@ | Set-Content -Encoding ascii $bif
bootgen -arch zynq -image $bif -w on -o (Join-Path $out 'BOOT.BIN')
if ($LASTEXITCODE -ne 0) { throw 'bootgen fallito' }
$f = Get-Item (Join-Path $out 'BOOT.BIN')
Write-Host ("BOOT.BIN: {0} ({1:N0} byte)" -f $f.FullName, $f.Length) -ForegroundColor Green
