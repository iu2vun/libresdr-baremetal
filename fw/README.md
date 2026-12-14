# LibreSDR — firmware bare-metal

## hw/ — piattaforma FPGA (Vivado 2022.2)

```
hw/
  rtl/       lsdr_top.v, lsdr_base.v, lsdr_adif*.v, lsdr_dsp*.v, lsdr_route.v, lsdr_stream.v, lsdr_duc.v, lsdr_tx.v, ...
  constr/    libresdr.xdc
  scripts/   build.tcl
  sim/       testbench Icarus Verilog + check_*.py (modelli bit-exact)
  old/       blocchi tolti dal PL 0.5 (FFT, tracce, mixer RX): non fanno parte della build
```

Versione corrente: **PL 0.5** (firmware 0.17).

### Build

Dalla cartella `fw/hw`:

```
vivado -mode batch -source scripts/build.tcl
```

Su Windows prima si apre il prompt `Vivado 2022.2 Tcl Shell`, oppure si esegue `settings64.bat` (in PowerShell: `. .\xenv.ps1` dalla radice del repository).

Output in `hw/out/`:

| File | Contenuto |
|---|---|
| `libresdr_base.bit` | bitstream |
| `libresdr_base.xsa` | piattaforma per Vitis, bitstream incluso |
| `timing_summary.rpt`, `utilization.rpt` | report di timing e occupazione |

Per creare solo il progetto e aprirlo nella GUI senza implementare:

```
vivado -mode batch -source scripts/build.tcl -tclargs -noimpl
```

### Simulazione

```
cd hw/sim && mkdir -p run && cd run
iverilog -g2005 -o tb ../tb_lsdr_base.v ../../rtl/lsdr_base.v ../../rtl/lsdr_spi_ad9363.v \
         ../../rtl/lsdr_spi_dac5311.v ../../rtl/lsdr_freqmeter.v
vvp tb
```

## sw/ — firmware (Vitis 2022.2)

Dalla radice del repository, con l'ambiente Xilinx caricato:

```
xsct fw/sw/scripts/build_fw.tcl
```

Crea in `fw/sw/build` la piattaforma dall'`.xsa` e l'applicazione `lsdr_bringup` (sorgenti in `fw/sw/ws/lsdr_bringup/src`), poi compila. ELF: `fw/sw/build/lsdr_bringup/Debug/lsdr_bringup.elf`.

Caricamento via JTAG (programma la PL con `libresdr_base.bit`, esegue `ps7_init` e avvia l'ELF):

```
xsct
xsct% source <radice>/fw/sw/scripts/run_bringup.tcl
```

Console seriale a 115200 8N1; sul banner compaiono versione e data di build. Con la scheda collegata in Ethernet, `py pc/lsdr/lsdr_net.py map` deve riportare `firmware 0.17, PL 0.5` e 8 voci.

### Configurazione PS7

| Parametro | Valore |
|---|---|
| CPU | 666,67 MHz (massimo da specifica per lo speed grade -1) |
| DDR3L | 525 MHz, 32 bit, 1 GB (parametri del firmware funzionante) |
| FCLK0 | 100 MHz |
| UART0 | MIO 14–15, 115200 baud |
| GEM0 | RGMII su MIO 16–27, MDIO su MIO 52–53, reset PHY via GPIO MIO9 |
| USB0 | ULPI su MIO 28–39, reset su MIO47 |
| SD0 | MIO 40–45 |
| QSPI | MIO 1–6 |
| I2C0 | EMIO, pin M15/K16: AD7291 ×2 e AT24C02 |

### Mappa registri lsdr_base

Base `0x43C0_0000`. Dettaglio nell'intestazione di `rtl/lsdr_base.v`.

| Offset | Registro | Funzione |
|---|---|---|
| 0x000 | ID | `0x4C534452` ("LSDR") |
| 0x004 | VERSION | versione |
| 0x008 | BUILD | timestamp di build |
| 0x00C | SCRATCH | registro di prova |
| 0x010 | LED | PL_LED1..0 |
| 0x014–0x01C | GPIO_OUT / GPIO_OE / GPIO_IN | EXT_GPIO0..3 |
| 0x020 | AD_CTRL | RESETB, ENABLE, TXNRX, EN_AGC, SYNC_IN, CTRL_IN[3:0] |
| 0x024 | AD_CTRL_OUT | CTRL_OUT[7:0] |
| 0x030 | SPI_CFG | divisori SPI |
| 0x034 | AD_SPI_XFER | avvio transazione SPI AD9363 (istruzione 16 bit + dato 8 bit) |
| 0x038 | AD_SPI_STAT | busy, byte letto |
| 0x040 | DAC_VCTCXO | DAC5311: valore 8 bit, modo PD |
| 0x050 | FREQ_GATE | durata del gate |
| 0x054 | FREQ_CNT40 | conteggio 40 MHz |
| 0x058 | FREQ_CNT10 | conteggio 10 MHz |
| 0x05C | FREQ_SEQ | contatore dei gate conclusi |
| 0x060 | PPS_PERIOD | periodo PPS in cicli del 40 MHz |
| 0x064 | PPS_COUNT | numero di PPS ricevuti |
| 0x068 | PPS_STAT | PPS valido |

Al reset l'AD9363 resta in reset (RESETB = 0) finché il software non lo rilascia.
