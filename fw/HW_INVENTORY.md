# LibreSDR (ZynqSDR rev5) — Inventario hardware

> ⚠️ La scheda fisica NON corrisponde esattamente allo schema rev5 (U30 = secondo AD7291 assente a schema). Ogni pin va riconfermato in bring-up.

Fonte: `zynqsdr_rev5.pdf` (Altium, 2022/11/8) + verifica incrociata con `patches/hdl.diff` (hz12opensource/libresdr).

## 1. Componenti principali

| Ref | Parte | Funzione |
|---|---|---|
| U2 | XC7Z020-1CLG400I | SoC (PS dual Cortex-A9 + PL Artix-7 85k LC, 220 DSP48, 140 BRAM36) |
| U5 | **AD9363** | Transceiver 2T2R (NON AD9361) |
| U7 ×2 | MT41K256M16TW | DDR3L 2×512 MB, bus 32 bit, 1,35 V |
| U21 | W25Q256JVEIQ | QSPI NOR 32 MB |
| U4 | RTL8211E-VB | PHY Gigabit, RGMII |
| U23 | FT2232HQ | USB-C #1: canale A = JTAG FPGA, canale B = UART console |
| — | USB3320C + TUSB321 + TPS2065 | USB-C #2: USB 2.0 OTG (ULPI), CC detect, VBUS switch |
| U12 | DAC5311 | DAC 8 bit SPI → tuning VCTCXO 40 MHz |
| Y2 | VCTCXO 40 MHz | Riferimento unico AD9363 + FPGA |
| Y1 | 50 MHz | PS_CLK |
| U29 | AD7291 | ADC 8 canali I²C, monitor tensioni rail — **montato (verificato a vista)** |
| U30 | AD7291 (2°) | **Presente sulla scheda ma NON nello schema rev5**: ingressi e indirizzo I²C sconosciuti |
| U32 | AT24C02 | EEPROM I²C 2 kbit — montaggio non verificato |
| T1–T4 | TCM1-63AX+ | Balun RF |
| — | SY8003, ADP1755, TPS51200, TLV70033 | Alimentazioni |

## 2. Front-end RF

- Usate solo le porte **A**: RX1A, RX2A, TX1A, TX2A → balun TCM1-63AX+ → condensatore DC-block 0,1 µF → SMA.
- Diodi ESD8472 su ogni SMA. Polarizzazione TX tramite 330 nH verso +1,3 V_B.
- **Non ci sono** filtri, LNA, PA, switch o attenuatori esterni.
- Tutto il controllo di guadagno e attenuazione è interno all'AD9363:
  - RX: guadagno 0–73 dB, MGC/AGC
  - TX: attenuazione 0–89,75 dB a passi di 0,25 dB
- Porte RX B/C e TX B a massa o non usate. GPO_0..3, AUXADC e AUXDAC1/2 non collegati.

## 3. Clock

- **VCTCXO 40 MHz (Y2)** → 74AHC1G14 (U35), poi due rami:
  - U10 → `CLK-40M-CAT` → AD9363 XTALP (accoppiato 0,1 µF, terminato 49,9 Ω)
  - U18 → `CLK-40M-FPGA` → **H16** (IO_L13P_T2_MRCC_35)
- Tensione di controllo `VCTCXO_VFC` da DAC5311 (8 bit), pilotato da PL:

  | Segnale | Pin |
  |---|---|
  | CS# | H18 |
  | SCLK | F19 |
  | SDI | F20 |

- **Ingresso 10 MHz esterno**: MMCX RF2 → Schmitt 74AHC1G14 → `CLKIN_10MHz` → **K17** (MRCC_35).
- **Ingresso PPS**: MMCX RF1 → Schmitt → `PPS_IN` → **K18**.
- Il 10 MHz arriva **solo alla FPGA**, non all'AD9363. Il riferimento esterno si usa disciplinando il VCTCXO tramite il DAC (loop tipo GPSDO nel PL).
- Limite del loop: DAC a 8 bit, serve dithering o ΣΔ.
- CLK_OUT dell'AD9363 non collegato.

## 4. Bank I/O PL

| Bank | VCCO | Contenuto |
|---|---|---|
| 34 | 2,5 V | AD9363: LVDS dati/clock/frame, SPI, controllo, CTRL_OUT |
| 35 | 3,3 V | Clock 40 M/10 M, PPS, DAC VCTCXO, LED, EXT_GPIO, I²C |
| 13 | 2,5 V | AD9363 CTRL_IN1..3 |

### AD9363 ↔ PL (bank 34, LVDS_25, modalità LVDS 2R2T)

| Segnale | P | N |
|---|---|---|
| DATA_CLK (rx_clk_in) | N20 | P20 |
| RX_FRAME | U18 | U19 |
| RX_D0 | Y18 | Y19 |
| RX_D1 | V17 | V18 |
| RX_D2 | V20 | W20 |
| RX_D3 | R16 | R17 |
| RX_D4 | W18 | W19 |
| RX_D5 | V16 | W16 |
| FB_CLK (tx_clk_out) | N18 | P19 |
| TX_FRAME | Y16 | Y17 |
| TX_D0 | W14 | Y14 |
| TX_D1 | T12 | U12 |
| TX_D2 | U14 | U15 |
| TX_D3 | T16 | U17 |
| TX_D4 | V12 | W13 |
| TX_D5 | V15 | W15 |

### Controllo AD9363

| Segnale | Pin | I/O std |
|---|---|---|
| SPI_CLK | R14 | LVCMOS25 |
| SPI_DI (MOSI) | P15 | LVCMOS25 |
| SPI_DO (MISO) | R19 | LVCMOS25 |
| SPI_ENB | P18 | LVCMOS25, pull-up |
| RESETB | N17 | LVCMOS25 |
| ENABLE | R18 | LVCMOS25 |
| TXNRX | P14 | LVCMOS25 |
| EN_AGC | P16 | LVCMOS25 |
| SYNC_IN | U20 | LVCMOS25 |
| CTRL_IN0 | T10 | LVCMOS25 |
| CTRL_IN1 / IN2 / IN3 | Y11 / V10 / U9 | **LVCMOS25** (bank 13) |
| CTRL_OUT0..7 | T11, T14, T15, T17, T19, T20, U13, V13 | LVCMOS25 |

CTRL_OUT0..7 arrivano al PL in tempo reale. Contengono stato AGC, indice di guadagno, overload, ecc., selezionabili via registro 0x035/0x036.

### Altri segnali PL (bank 35, LVCMOS33)

| Segnale | Pin |
|---|---|
| CLK-40M-FPGA | H16 |
| CLKIN_10MHz | K17 |
| PPS_IN | K18 |
| CLK_DAC_CS# | H18 |
| CLK_DAC_SCLK | F19 |
| CLK_DAC_SDI | F20 |
| PL_LED0 | J20 |
| PL_LED1 | H20 |
| EXT_GPIO0 | G15 |
| EXT_GPIO1 | K14 |
| EXT_GPIO2 | J14 |
| EXT_GPIO3 | N15 |
| EXP_SCL (AD7291/AT24C02, se montati) | M15 (pull-up 4,7 k) |
| EXP_SDA | K16 (pull-up 4,7 k) |

EXT_GPIO0..3 vanno al connettore CN1 (1734261-6) con protezione ESD. Sono l'unico punto per pilotare hardware esterno: banchi di filtri, attenuatori, switch, PA o LNA.

## 5. PS — MIO

**Bank 500 = 3,3 V.**

| MIO | Funzione |
|---|---|
| 1–6 | QSPI (CS, IO0..3, CLK) |
| 7, 8 | Strap VMODE |
| 9 | ETH_RESET# (GPIO) |
| 10 | ETH_INT_B |
| 11 | USB_OC# |
| 12 | DFU_KEY (pulsante) |
| 14 / 15 | UART0 RX / TX → FT2232H canale B |

**Bank 501 = 2,5 V.**

| MIO | Funzione |
|---|---|
| 16–27 | GEM0 RGMII → RTL8211E |
| 28–39 | USB0 ULPI → USB3320 |
| 40–45 | SD0 (CLK, CMD, D0..D3) tramite level shifter TXS02612 |
| 47 | USB_RESET# |
| 52 / 53 | MDC / MDIO |

### Boot strap

| Pin | Strap | Stato |
|---|---|---|
| MIO5 (QSPI_IO3) | BOOT_MODE0 | pull-up = 1 |
| MIO4 (QSPI_IO2) | BOOT_MODE2 | SD_DETECT invertito: SD inserita = 1 |
| MIO2 / MIO3 / MIO6 | — | pull-down |

- Con SD inserita il boot è da **SD**.
- Senza SD il boot è da **QSPI**.
- JTAG in cascata, PLL abilitate.

## 6. Anomalie trovate nel firmware esistente

1. **XDC**: CTRL_IN1..3 (Y11, V10, U9, bank 13) sono dichiarati LVCMOS33, ma VCCO_13 = 2,5 V. Vanno dichiarati LVCMOS25.
2. **PS7**:
   - `ENET0_RESET_IO = MIO 46`, ma MIO46 non è collegato: il reset reale del PHY è su MIO9.
   - CLKIN_10MHz, PPS_IN, DAC VCTCXO, LED ed EXT_GPIO non sono usati affatto.
   - Il bus I²C (M15/K16) è vincolato nell'XDC, ma i nodi `axi_i2c0` e `adm1177` nel device tree sono commentati: nessun dispositivo I²C viene usato, quindi la presenza di AD7291/AT24C02 non è confermata dal firmware.
3. **AD9363 usato come AD9361**: il firmware Pluto lo configura in modalità AD9364/AD9361.
   - Range nominale AD9363: 325–3800 MHz e banda di 20 MHz.
   - In modalità AD9361 si estende a 70–6000 MHz e 56 MHz, fuori specifica da datasheet.
   - Va deciso esplicitamente nel nostro driver.

## 7. Implicazioni per il progetto

- **Bare-metal senza ostacoli hardware**:
  - Ethernet su GEM0 via MIO, driver standard XEmacPs + lwIP.
  - UART e JTAG su un unico USB-C tramite FT2232H.
  - Boot da SD o QSPI.
- **Accesso SPI all'AD9363**: tutto il controllo è su pin PL, quindi lo SPI passa da EMIO SPI0 oppure da AXI-Quad-SPI. Meglio un master SPI custom nel PL, che può anche essere comandato a tempo dalla pipeline (fast-lock, frequency hopping).
- **Disciplina della frequenza**: è possibile con 10 MHz e PPS esterni, implementata nel PL.
- **Ogni "filtro hardware"**:
  - FIR interno dell'AD9363 (128 tap)
  - Catena DSP nel PL
  - Hardware esterno comandato da EXT_GPIO0..3
