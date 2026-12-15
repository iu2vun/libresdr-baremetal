# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: APP_ONEFILE=1 -> file unico, altrimenti cartella (default, usata dall'installer).
import os

onefile = os.environ.get("APP_ONEFILE", "0") == "1"

# moduli caricati dentro le funzioni (apertura dei moduli dell'app unica): elencati per sicurezza
hidden = ["lsdr_rx", "lsdr_sa", "lsdr_wifi", "lsdr_syn", "lsdr_tx", "fir_panel", "rf_panel", "rx_chain", "sa_core",
          "scan24_core", "scan24_sim", "rx_core", "dsp_pc", "demod_core", "digital_core", "adsb_core", "rf433_core",
          "rds_core", "rds_gen", "fir_design", "lsdr_net", "tx_ddr", "tx_engine", "tx_mod", "tornado_brand", "hp9845",
          "scipy.signal", "scipy.special", "sounddevice"]

a = Analysis(
    ["tornado_sdr.py"],
    pathex=["."],
    binaries=[],
    datas=[("assets", "assets")],
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PyQt5", "PyQt6", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

if onefile:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="TornadoSDR", debug=False, strip=False, upx=False,
              console=False, icon="assets/TornadoSDR.ico")
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="TornadoSDR", debug=False, strip=False, upx=False,
              console=False, icon="assets/TornadoSDR.ico")
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="TornadoSDR")
