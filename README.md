# LibreSDR bare-metal

*Tornado Laboratori* — firmware **senza Linux** per la **LibreSDR** (Zynq 7020 + AD9363): il processore (PS) esegue un firmware bare-metal minimale e tutta l'elaborazione del segnale sta in una **pipeline FPGA custom** (PL), comandata dal PC via Ethernet. Il PC fa FFT/IFFT, analisi e demodulazione.

Il progetto è in sviluppo a passi; questo repository contiene l'FPGA, il firmware e le applicazioni PC.

## Hardware

- LibreSDR (ZynqSDR rev5): XC7Z020, **AD9363** (non AD9361), DDR3L 1 GB, PHY Gigabit RTL8211E, VCTCXO 40 MHz. Inventario dei componenti, con i punti ancora da verificare sulla scheda, in `fw/HW_INVENTORY.md`.
- Console seriale 115200 baud; collegamento Ethernet punto-punto con il PC.

## Pipeline FPGA (`fw/hw/rtl`)

Catena a un canale (1R1T, FDD), `DATA_CLK = 2·fs` (61,44 MHz a 30,72 MS/s).

| Blocco | Funzione |
|---|---|
| `lsdr_adif*` | interfaccia LVDS verso l'AD9363 (RX/TX, taratura) |
| `lsdr_dsp*` | **DDC**: NCO + mixer, CIC a 5 stadi (R = 1…8192), FIR a 15 prese, semibanda ÷2 |
| `lsdr_route` | router: sorgenti (RX grezzo, mixer, CIC, FIR, uscita DDC) → cattura / FFT / streaming |
| `lsdr_fft*` | FFT 64–8192 punti, finestre, IFFT, tracce / rivelatori / medie |
| `lsdr_stream` | streaming dei campioni su Ethernet con doppio buffer |
| `lsdr_duc`, `lsdr_tx` | **DUC** (in prova): FIR 15 prese, semibanda ×2, CIC a interpolazione, NCO + mixer |
| `lsdr_spi_*`, `lsdr_freqmeter` | SPI dell'AD9363 e del DAC5311 (tuning VCTCXO), misura di frequenza / PPS |
| `lsdr_top`, `lsdr_axil_bridge` | top-level e bus AXI-Lite verso il PS |

Ogni pagina di registri espone `ID` a `0x000`, `VERSION` a `0xFF8` e `CAPS` a `0xFFC`; la mappa è definita in `lsdr_top.v` e leggibile dal PC (`lsdr_net.py map`). Base del PL `0x43C00000`.

Build in Vivado 2022.2:

```
cd fw/hw
vivado -mode batch -source scripts/build.tcl
```

Simulazioni (Icarus Verilog) in `fw/hw/sim`. Dettagli su PS7 e mappa registri in `fw/README.md`.

## Firmware (`fw/sw/ws/lsdr_bringup/src`)

Applicazione bare-metal per Vitis 2022.2: inizializzazione dell'AD9363 (driver Analog Devices `no-OS`, licenza BSD-3-Clause, intestazioni originali conservate), stack Ethernet, interprete dei comandi UDP e streaming. Caricamento via JTAG con `fw/sw/scripts/run_bringup.tcl`.

## Protocollo di rete (solo UDP)

- **Comandi** sulla porta `50000`, intestazione 12 byte: magic `0x534C`, comando, sequenza, indirizzo, conteggio. Lettura fino a 360 parole, scrittura fino a 365; i duplicati sono memorizzati per peer.
- Comandi: PING, INFO, STATS, **MAP** (mappa del PL), lettura/scrittura registri PL, STREAM_START/STOP/STATUS, comandi AD9363 (init, LO RX/TX, rate, banda, guadagno, attenuazione, stato, SPI), taratura LVDS.
- **Streaming RX** dalla porta `50001`: buffer DDR di 32 MB inviato senza copie a pacchetti da 1456 byte con intestazione di 16 byte (sequenza, offset). Misurato: **118,4 MB/s a 16 bit** e **61,7 MB/s a 8 bit**, senza perdite.
- La porta `50002` è riservata ai dati TX (in sviluppo).

## Applicazioni PC (`pc/lsdr`)

```bash
pip install -r pc/lsdr/requirements_sa.txt     # PySide6, pyqtgraph, numpy
cd pc/lsdr
python lsdr_sa.py
```

| File | Ruolo |
|---|---|
| `lsdr_sa.py` | finestra principale: connessione, **Analizzatore di spettro**, **Sinottico FPGA** |
| `sa_engine.py` | piani dell'analizzatore e API della catena (lettura/applicazione, stato, cattura) |
| `sa_synoptic.py` | schema a blocchi cliccabile, versioni lette dalla mappa, stato periodico, spettro/cattura |
| `lsdr_net.py` | libreria e CLI di rete (`map`, `test`, `test-ad`, `stream`) |
| `tx_engine.py`, `tx_duc.py`, `tx_test.py` | generazione TX: portante CW, rumore, DUC |
| `tornado_ui/` | stile grafico condiviso con gli altri programmi Tornado |

Rete: PC `192.168.50.1/24` senza gateway, scheda `192.168.50.2`.

## Stato e piano

- Provati su scheda: catena RX/DDC, FFT, streaming, taratura LVDS, analizzatore (LO spostato + NCO su un nullo del CIC, senza continua al centro).
- In prova: **DUC** (TX). Verifica del modello bit-exact in simulazione su 8 scenari.
- Da fare: lettore DDR con buffer TX da 256 MB, streaming TX continuo dal PC (UDP 50002), blocchi TX nel sinottico, avvio autonomo da QSPI (`BOOT.BIN`).
- Aperti: AD7291 non rilevato su I²C; VCTCXO circa +10 ppm rispetto al quarzo del PS (manca un riferimento 10 MHz / PPS); USB OTG abbandonata.

## Licenza

Vedi `LICENSE`. I file del driver AD9363 sotto `fw/sw/ws/lsdr_bringup/src/ad9361*` restano sotto la loro licenza originale (BSD-3-Clause, Analog Devices).
