# program_qspi.ps1 - scrive fw\boot\BOOT.BIN nella flash QSPI della scheda (via JTAG) e la verifica.
# Uso (ambiente Xilinx caricato con  . .\xenv.ps1 , scheda accesa con JTAG collegato, modo di boot JTAG per
# la programmazione):   .\fw\sw\scripts\program_qspi.ps1 [-FlashType qspi-x4-single] [-Erase]
param([string]$FlashType = 'qspi-x4-single', [switch]$Erase)
$ErrorActionPreference = 'Stop'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..\..')
$boot = Join-Path $root 'fw\boot\BOOT.BIN'
$fsbl = Join-Path $root 'fw\sw\build\lsdr_platform\zynq_fsbl\fsbl.elf'
if (-not (Test-Path $boot)) { throw 'manca BOOT.BIN: eseguire prima make_boot.ps1' }
$a = @('-f', $boot, '-offset', '0', '-flash_type', $FlashType, '-fsbl', $fsbl, '-verify')
if ($Erase) { $a += @('-erase_only') ; $a = @('-flash_type', $FlashType, '-fsbl', $fsbl, '-erase_only', '-f', $boot) }
program_flash @a
if ($LASTEXITCODE -ne 0) { throw 'program_flash fallito' }
Write-Host 'QSPI programmata e verificata. Portare la scheda in modo di boot QSPI e riaccenderla.' -ForegroundColor Green
