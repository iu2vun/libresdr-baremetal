@echo off
rem xenv.bat - ambiente Xilinx 2022.2 per LibreSDR. Uso: call xenv.bat  (da cmd)
call F:\VITIS\Vitis\2022.2\settings64.bat
call F:\VITIS\Vivado\2022.2\settings64.bat
set LSDR=%~dp0
cd /d %LSDR%
echo Ambiente pronto in %LSDR%
where xsct
where vivado
