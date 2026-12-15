# TornadoSDR (LibreSDR bare-metal)

*Tornado Laboratori* — firmware **senza Linux** per la **LibreSDR** (Zynq 7020 + AD9363): il processore (PS) esegue un firmware bare-metal minimale e tutta l'elaborazione del segnale sta in una **pipeline FPGA custom** (PL), comandata dal PC via Ethernet. Il PC fa FFT/IFFT, analisi e demodulazione.

**Versione attuale: firmware 0.19 + PL 0.6** (TX da DDR: sintesi e caricamento verificati, portante ciclica con DMA attivo e 0 errori; il segnale RF va ancora misurato). Ultima verificata su RF: firmware 0.17 + PL 0.5, verificata su scheda (streaming 12+12 a 38,4 MS/s, 115,8 MB/s, senza perdite). Il progetto è in sviluppo a passi; questo repository contiene l'FPGA, il firmware e le applicazioni PC.

## Hardware

- LibreSDR (ZynqSDR rev5): XC7Z020, **AD9363** pilotato come AD9361 (modo esteso 70 MHz–6 GHz, fuori specifica), DDR3L 1 GB, PHY Gigabit RTL8211E, VCTCXO 40 MHz. Inventario dei componenti, con i punti ancora da verificare sulla scheda, in `fw/HW_INVENTORY.md`.
- Console seriale 115200 baud; collegamento Ethernet punto-punto con il PC.

## Pipeline FPGA (`fw/hw/rtl`)

Catena a un canale (1R1T, FDD), `DATA_CLK = 2·fs` (61,44 MHz a 30,72 MS/s, 76,8 MHz a 38,4 MS/s). Obiettivo del PL 0.5: acquisizione alla massima banda e lavoro pesante sul PC. Nel PL non ci sono più FFT, tracce, rivelatori, medie, NCO e mixer RX: centro banda = LO, spostamenti e demodulazione si fanno sul PC.

| Blocco | Funzione |
|---|---|
| `lsdr_adif*` | interfaccia LVDS verso l'AD9363 (RX/TX, taratura) |
| `lsdr_dsp*` | **DDC**: CIC a 5 stadi (R = 1…8192), **FIR a fase lineare a 127 prese** (`lsdr_dsp_fir_sym`: 64 coefficienti Q2.16, MAC multiplexati con pre-sommatore, 2 cicli per campione), semibanda ÷2 |
| `lsdr_route` | router: sorgenti (RX grezzo, CIC, FIR, uscita DDC) → cattura / streaming |
| `lsdr_stream` | streaming dei campioni su Ethernet da anello DDR di 32 MB; I/Q a 8, 12 (impacchettato, 3 byte/campione), 16 o 32 bit |
| `lsdr_duc`, `lsdr_tx` | **DUC** (provata su scheda, passo 5a): FIR 15 prese, semibanda ×2, CIC a interpolazione, NCO + mixer |
| `lsdr_spi_*`, `lsdr_freqmeter` | SPI dell'AD9363 e del DAC5311 (tuning VCTCXO), misura di frequenza / PPS |
| `lsdr_top`, `lsdr_axil_bridge` | top-level e bus AXI-Lite verso il PS |

Ogni pagina di registri espone `ID` a `0x000`, `VERSION` a `0xFF8` e `CAPS` a `0xFFC`; la mappa è definita in `lsdr_top.v` e leggibile dal PC (`lsdr_net.py map`). Base del PL `0x43C00000`.

Utilizzo dopo la sintesi (PL 0.5, Vivado 2022.2): WNS +0,28 ns, 168/220 DSP, 25 tile di BRAM, 17.586 LUT.

Build in Vivado 2022.2:

```
cd fw/hw
vivado -mode batch -source scripts/build.tcl
```

Su Windows, in PowerShell, `. .\xenv.ps1` (dalla radice del repository) prepara l'ambiente Xilinx; se Vivado e Vitis sono installati altrove, si modificano i percorsi in `xenv.ps1` / `xenv.bat`.

Simulazioni (Icarus Verilog) in `fw/hw/sim`. Dettagli su PS7 e mappa registri in `fw/README.md`.

## Firmware (`fw/sw/ws/lsdr_bringup/src`)

Applicazione bare-metal per Vitis 2022.2 (versione 0.17): inizializzazione dell'AD9363 (driver Analog Devices `no-OS`, licenza BSD-3-Clause, intestazioni originali conservate), stack Ethernet, interprete dei comandi UDP e streaming. Compilazione da riga di comando con `xsct fw/sw/scripts/build_fw.tcl` (crea piattaforma e applicazione in `fw/sw/build`, dall'`.xsa` generato dalla sintesi). Caricamento via JTAG con `fw/sw/scripts/run_bringup.tcl` (in XSCT: `source …/run_bringup.tcl`). La console seriale è a 115200 8N1.

## Protocollo di rete (solo UDP)

- **Comandi** sulla porta `50000`, intestazione 12 byte: magic `0x534C`, comando, sequenza, indirizzo, conteggio. Lettura fino a 360 parole, scrittura fino a 365; i duplicati sono memorizzati per peer.
- Comandi: PING, INFO, STATS, **MAP** (mappa del PL), lettura/scrittura registri PL, STREAM_START/STOP/STATUS, comandi AD9363 (init, LO RX/TX, rate, banda, guadagno, attenuazione, stato, SPI), taratura LVDS.
- **Streaming RX** dalla porta `50001`: buffer DDR di 32 MB inviato senza copie a pacchetti da 1456 byte con intestazione di 16 byte (sequenza, offset). Misurato senza perdite: **115,8 MB/s in 12+12 a 38,4 MS/s** (97 % del gigabit), 92,6 MB/s in 12+12 a 30,72 MS/s, 118,4 MB/s a 16 bit e 61,7 MB/s a 8 bit (PL 0.4).
- La porta `50002` è riservata ai dati TX (in sviluppo).

## Applicazioni PC (`pc/lsdr`)

```bash
pip install -r pc/lsdr/requirements_sa.txt     # PySide6, pyqtgraph, numpy
cd pc/lsdr
python lsdr_sa.py
```

| File | Ruolo |
|---|---|
| `lsdr_sa.py` | finestra principale: **Analizzatore di spettro**, **Sinottico FPGA**. *Da rifare per il PL 0.5: usava l'FFT del PL, ora tolta* |
| `fir_panel.py` | pannello FIR (GUI HP 9845C): progetto remez/minimi quadrati/Kaiser, risposta di FIR/CIC/semibanda/catena, leggi/scrivi/applica sulla scheda con verifica, salva/carica JSON; si apre da `lsdr_sa.py` (SISTEMA, F6) o da solo (`py fir_panel.py [--sim]`); prove: `check_fir_panel.py` |
| `lsdr_syn.py` | sinottico della catena RX (ADC -> CIC -> FIR -> semibanda -> flusso): legge i registri 2 volte al secondo, mostra R/SH/C, fs in ogni punto, saturazioni e tap dello streaming; comandi catena on/off, semibanda, R del CIC (calcola SH e C), azzera saturazioni; si apre da `lsdr_sa.py` (SISTEMA, F7) o da solo (`py lsdr_syn.py [--sim]`) |
| `demod_core.py` | nucleo di demodulazione analogica senza grafica (AM, NFM, WFM mono con de-enfasi, USB, LSB, CW): mixer a fase continua, decimatori a stadi con stato, filtro fine, AGC, squelch, S-meter, audio 48 kHz; prove: `check_demod_core.py` (segnali sintetici, continuita' tra blocchi) |
| `digital_core.py` | nucleo delle modulazioni digitali senza grafica: modulatori (PSK/QAM con RRC, 2FSK/4FSK/GFSK/GMSK, OOK/ASK) e demodulatori a burst: PSK/QAM (BPSK, QPSK, 8PSK, 16QAM, 64QAM: clock Gardner, frequenza per potenza M-esima, anello di fase decision-directed, EVM, BER su PRBS con rotazione e allineamento), FSK (discriminatore, clock a blocchi, soglie k-means), OOK/ASK, `ook_pulses()` per telecomandi 433 MHz; prove: `check_digital_core.py` |
| `adsb_core.py` | ADS-B / Mode S a 1090 MHz senza grafica: inviluppo a 8 MS/s da qualunque fs >= 2 MS/s, preambolo, PPM, CRC24 con correzione di 1 bit, DF17/18 (identificazione, quota, posizione CPR globale e locale, velocita'), DF11, `Tracker` degli aerei; prove: `check_adsb_core.py` (messaggi noti, flusso sintetico a 2-8 MS/s con rumore, continua del ricevitore, falsi allarmi) |
| `rf433_core.py` | telecomandi e sensori a 433 MHz: pacchetti dagli impulsi OOK, riconoscimento di PWM, PPM e Manchester, bit, tempo base, ripetizioni, EV1527/PT2262 (indirizzo e tasti); prove: `check_rf433_core.py` |
| `rx_chain.py` | catena di ricezione decimata del PL: piani (audio R=64 a 240 kS/s, WFM e 433 MHz R=16 a 960 kS/s, ADS-B R=4 a 3,84 MS/s, digitale R=32 a 480 kS/s, largo R=2 a 7,68 MS/s), CIC/CTRL/FIR/APPLY, `BoardRxSource` (flusso dall'uscita finale, sorgente 6) e `SimRxSource` |
| `rx_core.py` | motore di ricezione senza grafica: sceglie il piano, sintonizza LO e canale (LO = f - scostamento), sintonia fine, demodula (audio, aerei, pacchetti 433) e fornisce `capture()` per `digital_core`; prove: `check_rx_core.py` (scheda finta, segnali sintetici AM/NFM/WFM/ADS-B/EV1527/QPSK) |
| `check_rx_board.py` | verifica sulla scheda vera della catena decimata (velocita' del flusso, saturazioni, guadagno rispetto al flusso grezzo, picchi, WAV demodulato, elenco aerei): `py check_rx_board.py --freq 100.0e6 --mode wfm --wav fm.wav` |
| `sa_engine.py` | piani dell'analizzatore e API della catena. *Da rifare (FFT, medie e rivelatori passano al PC, in numpy)* |
| `sa_synoptic.py` | schema a blocchi cliccabile, versioni lette dalla mappa. *Da adeguare alla catena senza FFT* |
| `dsp_pc.py` | motore numpy: decodifica 12+12, finestre, FFT a blocchi, rivelatori, medie delle tracce, spostamento in frequenza (prove: `check_dsp_pc.py`) |
| `fir_design.py` | progetto del FIR a 127 prese (remez, minimi quadrati, Kaiser; compensazione del CIC), quantizzazione Q2.16, modello intero del PL, `apply`/`read` sulla scheda (prove: `check_fir_design.py`; prova su scheda: `check_fir_board.py`) |
| `sa_core.py` | motore dell'analizzatore senza grafica: parametri, piano FFT (RBW, span), sorgenti `BoardSource` (UDP) e `SimSource`, spazzolata, marcatori, CSV (prove: `check_sa_core.py`) |
| `hp9845.py` | tema Tornado HP 9845C per PySide6: 8 colori puri, softkey in video inverso, console a colori, riga di comando, effetto CRT |
| `rf_panel.py` | pannello RF della scheda per l'app unica (F9): banda analogica RX 0,2-28 MHz con preset, modo guadagno (manuale / AGC lento / rapido / ibrido), guadagno 0-73 dB, lettura di LO, fs, RSSI e temperatura; tiene coerenti le impostazioni del modulo attivo |
| `tornado_sdr.py` | **applicazione unica TornadoSDR**: v1.0: menu softkey (F1-F6) con ricevitore, analizzatore, WiFi/BLE, FIR, sinottico e trasmettitore (F6, `lsdr_tx.py`) incorporati (F9 = pannello RF della scheda, F12 = ritorno al menu, riga di comandi sempre visibile sotto il modulo; una sola connessione alla scheda alla volta); `py tornado_sdr.py [--sim] [--fast] [--open rx\|sa\|wifi\|fir\|syn\|tx]`, prova: `check_tornado_sdr.py` |
| `lsdr_sa.py` | analizzatore di spettro (GUI HP 9845C): `py lsdr_sa.py` (scheda) o `py lsdr_sa.py --sim`; vecchi `lsdr_sa/sa_engine/sa_synoptic` (FFT nel PL, non piu' valida) in `old/` |
| `lsdr_net.py` | libreria e CLI di rete (`map`, `test`, `test-ad`, `stream`), formato 12+12 incluso |
| `tx_engine.py`, `tx_duc.py` | generazione TX: portante CW, rumore, DUC |
| `tornado_ui/` | stile grafico condiviso con gli altri programmi Tornado |

Rete: PC in `192.168.50.x/24` senza gateway (provato con `.10`), scheda `192.168.50.2`.

## Stato e piano

- Verificati su scheda (firmware 0.17 / PL 0.5): sintesi con timing rispettato, mappa del PL a 8 voci, streaming 12+12 a 38,4 MS/s senza perdite. La DUC TX (passo 5a) è provata dalla versione 0.16.
- App PC: fatti il motore numpy (`dsp_pc.py`) e il progetto del FIR (`fir_design.py`, provato su scheda: errore medio 0,16 dB rispetto al modello). Pavimento di quantizzazione Q2.16 in banda oscura circa 77 dB. GUI HP 9845C complete (analizzatore, pannello FIR, sinottico); resti USB del PC in `pc/lsdr/old/` (nel firmware il codice USB resta ma spento, `LSDR_WITH_USB 0`). Prossimo: TX 5b (riproduzione dalla DDR), 5c (flusso PC -> DAC, UDP 50002), QSPI per ultimo.
- Da fare, in ordine: GUI in stile HP 9845C (analizzatore, pannello FIR, sinottico), TX 5b (riproduzione da DDR) e 5c (streaming dal PC, UDP 50002), avvio autonomo da QSPI (`BOOT.BIN`, con backup della QSPI originale).
- Aperti: riferimento esterno 10 MHz / PPS assente (il VCTCXO è circa +10 ppm rispetto al quarzo del PS); AD7291 da verificare; USB OTG abbandonata.

## Avvio autonomo da QSPI (firmware 0.19)

La scheda parte da sola da `BOOT.BIN` scritto nella flash QSPI (Winbond W25Q256, ID `EF4019`; il Linux originale e' stato
sostituito). `program_flash` di Vitis 2022.2 non funziona con la scheda in boot QSPI, quindi la scrittura la fa il firmware
stesso (`lsdr_qspi.c`, comandi UDP 0x50..0x54, I/O singolo, indirizzi a 3 byte = primi 16 MB). Procedura, da PowerShell:

```
. .\xenv.ps1
& "F:\VITIS\Vitis\2022.2\bin\xsct.bat" fw\sw\scripts\build_fw.tcl     # compila il firmware
.\fw\sw\scripts\make_boot.ps1                                            # fw\boot\BOOT.BIN (FSBL + bitstream + ELF)
xsct                                                                      # poi: source fw/sw/scripts/run_bringup.tcl ; exit
cd pc\lsdr ; py qspi_prog.py write                                        # cancella, scrive, verifica CRC + rilettura
```

Verifica: reset di sistema da xsct (`connect`, `rst -system`) senza caricare nulla: sulla seriale (115200 8N1) ricompare il
banner e `py qspi_prog.py info` risponde. `qspi_prog.py` ha anche `verify`, `dump` e `probe`; `check_qspi_prog.py` prova il
tool con una flash finta. Nota: il driver XQspiPs >= 3.7 manda dummy al posto dei dati se nelle scritture il buffer RX non e'
NULL (corretto in `lsdr_qspi.c`).

## TX da DDR (PL 0.6 + firmware 0.18)

Il PC manda campioni I/Q (16+16 o 8+8 bit) su **UDP 50002** al firmware, che li scrive nel buffer TX in DDR (`0x2C000000`, 256 MB). Il blocco `lsdr_txdma` del PL li legge con la porta AXI HP0 e li passa alla DUC come sorgente 2. Modi: **una volta**, **ciclico**, **flusso** (anello con contatori PROD/CONS e controllo di flusso). Il comando 0x40 (UDP 50000) legge i contatori del firmware e del DMA. Utilizzo dopo la sintesi: 17.873 LUT, 26 BRAM, 168 DSP, WNS +0,26 ns.

| File | Funzione |
|---|---|
| `fw/hw/rtl/lsdr_txdma.v` | DMA di lettura DDR → DUC (burst da 128 B, FIFO asincrona, 3 modi) |
| `fw/sw/ws/lsdr_bringup/src/lsdr_txnet.c/.h` | ingresso UDP 50002, buffer TX, stato |
| `pc/lsdr/tx_ddr.py` | carica/riproduce forme d'onda, flusso, stato (`py tx_ddr.py tone|file|stream|status|off`) |
| `pc/lsdr/tx_mod.py` | genera AM, NFM, WFM, SSB, CW, OOK, FSK, BPSK, QPSK e le trasmette |
| `pc/lsdr/lsdr_rx.py`, `lsdr_wifi.py` | ricevitore multimodo con RDS, AGC/guadagno RX; scanner 2,4 GHz (WiFi/BLE) |
| `fw/sw/scripts/make_boot.ps1`, `program_qspi.ps1` | `BOOT.BIN` e programmazione della QSPI per l'avvio autonomo |

## Pacchetto Windows (v1.0)

In `pc/lsdr`: `build.bat` (venv, PyInstaller, installer Inno Setup; `build.bat onefile`, `build.bat skipdeps`), `installer.iss`, `TornadoSDR.spec`, `requirements.txt`, manuale in `docs/Manuale_TornadoSDR.pdf` (si rigenera con `py tools\make_manual.py`, screenshot con `py tools\make_screenshots.py`). Registrazioni e salvataggi in Documenti\TornadoSDR. Stato: eseguibile congelato provato su Linux; build Windows e trasmettitore in aria ancora da verificare.

## Licenza

Vedi `LICENSE`. I file del driver AD9363 sotto `fw/sw/ws/lsdr_bringup/src/ad9361*` restano sotto la loro licenza originale (BSD-3-Clause, Analog Devices).
