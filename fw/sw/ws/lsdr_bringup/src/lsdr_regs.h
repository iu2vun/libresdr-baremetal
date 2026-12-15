/*
 * lsdr_regs.h — mappa registri del blocco lsdr_base (PL, AXI-Lite su GP0)
 * Deve restare allineata a hw/rtl/lsdr_base.v
 */
#ifndef LSDR_REGS_H
#define LSDR_REGS_H

#include "xil_io.h"

#define LSDR_BASE               0x43C00000U

#define LSDR_REG_ID             0x000U  /* RO 0x4C534452 "LSDR"            */
#define LSDR_REG_VERSION        0x004U  /* RO [31:16] major [15:0] minor   */
#define LSDR_REG_BUILD          0x008U  /* RO timestamp yymmddHHMM          */
#define LSDR_REG_DIR_COUNT      0x0F0U  /* RO voci della mappa dei blocchi (lsdr_base >= 0.4) */
#define LSDR_REG_DIR(k)         (0x100U + 16U * (k))   /* +0 offset +4 dimensione +8 tipo +C etichetta */
#define LSDR_PAGE_VERSION       0xFF8U  /* VERSION e CAPS in posizione comune in ogni pagina di registri */
#define LSDR_PAGE_CAPS          0xFFCU
#define LSDR_REG_SCRATCH        0x00CU
#define LSDR_REG_LED            0x010U  /* [1:0]                            */
#define LSDR_REG_GPIO_OUT       0x014U  /* [3:0]                            */
#define LSDR_REG_GPIO_OE        0x018U  /* [3:0] 1 = uscita                 */
#define LSDR_REG_GPIO_IN        0x01CU  /* [3:0]                            */
#define LSDR_REG_AD_CTRL        0x020U
#define LSDR_REG_AD_CTRL_OUT    0x024U  /* [7:0]                            */
#define LSDR_REG_SPI_CFG        0x030U  /* [7:0] div AD9363, [15:8] div DAC */
#define LSDR_REG_AD_SPI_XFER    0x034U  /* [23:0] {istr16, dato8}           */
#define LSDR_REG_AD_SPI_STAT    0x038U  /* [0] busy, [15:8] rx              */
#define LSDR_REG_DAC_VCTCXO     0x040U  /* [7:0] val, [9:8] PD, [31] busy   */
#define LSDR_REG_FREQ_GATE      0x050U
#define LSDR_REG_FREQ_CNT40     0x054U
#define LSDR_REG_FREQ_CNT10     0x058U
#define LSDR_REG_FREQ_SEQ       0x05CU
#define LSDR_REG_PPS_PERIOD     0x060U
#define LSDR_REG_PPS_COUNT      0x064U
#define LSDR_REG_PPS_STAT       0x068U

#define LSDR_ID_MAGIC           0x4C534452U

/* AD_CTRL */
#define LSDR_AD_RESETB          (1U << 0)
#define LSDR_AD_ENABLE          (1U << 1)
#define LSDR_AD_TXNRX           (1U << 2)
#define LSDR_AD_EN_AGC          (1U << 3)
#define LSDR_AD_SYNC_IN         (1U << 4)
#define LSDR_AD_CTRL_IN_SHIFT   8U
#define LSDR_AD_CTRL_IN_MASK    (0xFU << LSDR_AD_CTRL_IN_SHIFT)


/* ---- Pagina ADIF (interfaccia dati AD9363), base + 0x1000 ---- */
#define LSDR_ADIF_BASE          0x1000U
#define LSDR_ADIF_CAP_BASE      0x20000U    /* memoria di cattura RX, 2 parole per campione */

#define ADIF_REG_ID             0x000U      /* RO 0x41444946 "ADIF"            */
#define ADIF_REG_CTRL           0x004U      /* [0] 1R1T  [6:4] sorgente TX     */
#define ADIF_REG_STATUS         0x008U
#define ADIF_REG_CLEAR          0x00CU      /* WO [0] azzera flag/contatori    */
#define ADIF_REG_DCLK_KHZ       0x010U
#define ADIF_REG_PN1_CNT        0x014U
#define ADIF_REG_PN2_CNT        0x018U
#define ADIF_REG_TONE_INC       0x020U
#define ADIF_REG_TONE_AMP       0x024U
#define ADIF_REG_CAP_CTRL       0x030U      /* WO [0] avvia                    */
#define ADIF_REG_CAP_LEN        0x034U      /* 1..16384                        */
#define ADIF_REG_CAP_STAT       0x038U      /* RO [0] in corso                 */

#define ADIF_ID_MAGIC           0x41444946U

#define ADIF_ST_DCLK            (1U << 0)
#define ADIF_ST_FRAME_ERR       (1U << 1)
#define ADIF_ST_SAMPLES         (1U << 2)
#define ADIF_ST_PN1_ERR         (1U << 4)
#define ADIF_ST_PN2_ERR         (1U << 5)

#define ADIF_TX_ZERO            0
#define ADIF_TX_TONE            1
#define ADIF_TX_PRBS            2
#define ADIF_TX_LOOPBACK        3
#define ADIF_TX_DUC             4           /* uscita della DUC (pagina TX 0x06000) */

#define ADIF_CAP_MAX            4096U     /* PL 4.15: solo CH1, 4096 campioni */


/* ---- Pagina DSP (catena DDC), base + 0x2000 ---- */
#define LSDR_DSP_BASE           0x2000U
#define LSDR_DSP_CAP_BASE       0x10000U    /* memoria di cattura DSP: campione n -> I a +8n, Q a +8n+4 */

#define DSP_REG_ID              0x000U      /* RO 0x44535030 "DSP0"            */
#define DSP_REG_VERSION         0x004U
#define DSP_REG_CAPS            0x008U      /* [7:0] prese FIR [8] semibanda [9] NCO+mixer [10] FIR simmetrico
                                               [23:16] log2 cattura [31:24] stadi CIC */
#define DSP_REG_CTRL            0x00CU      /* [0] abilita [1] semibanda [2] riservato (sempre CH1) */
#define DSP_REG_APPLY           0x010U      /* WO [0] applica                  */
#define DSP_REG_STATUS          0x014U      /* [0] in funzione [1] APPLY in corso [4:2] saturazioni {HB, FIR, CIC} */
#define DSP_REG_CIC_RM1         0x028U
#define DSP_REG_CIC_SH          0x02CU
#define DSP_REG_CIC_C           0x030U
#define DSP_REG_CAP_CTRL        0x040U      /* WO [0] avvia                    */
#define DSP_REG_CAP_LEN         0x044U      /* 1..8192                         */
#define DSP_REG_CAP_STAT        0x04CU      /* RO [0] in corso                 */
#define DSP_REG_COEF0           0x080U      /* +4k, k = 0..63, Q2.16: h[k] per le prese k e 126-k, h[63] centrale */
#define DSP_NTAPS               64          /* coefficienti distinti del FIR simmetrico a 127 prese (PL 0.5) */

#define DSP_ID_MAGIC            0x44535030U

#define DSP_CTRL_EN             (1U << 0)
#define DSP_CTRL_HB             (1U << 1)
#define DSP_CTRL_CH2            (1U << 2)

#define DSP_ST_RUN              (1U << 0)
#define DSP_ST_APPLY_BUSY       (1U << 1)
#define DSP_ST_OVF_CIC          (1U << 2)
#define DSP_ST_OVF_FIR          (1U << 3)
#define DSP_ST_OVF_HB           (1U << 4)

/* ---- Router dei punti di prelievo, base + 0x3000 (blocco DSP versione >= 2) ---- */
#define LSDR_RTR_BASE           0x3000U
#define RTR_REG_ID              0x000U      /* RO 0x52545230 "RTR0"            */
#define RTR_REG_VERSION         0x004U
#define RTR_REG_CAPS            0x008U      /* [4:0] sorgenti  [10:8] destinazioni - 1 */
#define RTR_REG_SRC_PRESENT     0x00CU
#define RTR_REG_DST_PRESENT     0x010U
#define RTR_REG_DST_SEL0        0x040U      /* +4d, [4:0] sorgente della destinazione d */
#define RTR_ID_MAGIC            0x52545230U

/* sorgenti del router */
#define DSP_SRC_NONE            0
#define DSP_SRC_RX1             1           /* RX CH1 grezzo x2048 */
#define DSP_SRC_RX2             2           /* assente (era RX CH2) */
#define DSP_SRC_MIX             3           /* assente (era l'uscita del mixer, PL 0.5) */
#define DSP_SRC_CIC             4
#define DSP_SRC_FIR             5
#define DSP_SRC_OUT             6
#define DSP_SRC_COUNT           7
/* destinazioni */
#define RTR_DST_CAPTURE         0
#define RTR_DST_FFT             1           /* assente (PL 0.5) */
#define RTR_DST_STREAM          2

/* streaming verso la DDR (pagina 0x5000), vedi rtl/lsdr_stream.v */
#define LSDR_STR_BASE           0x5000U
#define STR_REG_ID              0x000U      /* RO 0x53545230 "STR0" */
#define STR_REG_VERSION         0x004U
#define STR_REG_CTRL            0x008U      /* [0] I/Q [1] riservato [3:2] formato (3 = 12+12) [8:4] scorrimento
                                               [15:12] log2 parole */
#define STR_REG_APPLY           0x00CU      /* [0] applica [1] azzera il buffer */
#define STR_REG_TR_DECIM        0x010U      /* riservato (STR VERSION 3: niente tracce) */
#define STR_REG_RING_BASE       0x014U
#define STR_REG_RING_LOG2       0x018U
#define STR_REG_WP              0x01CU
#define STR_REG_RP              0x020U
#define STR_REG_STATUS          0x024U      /* [0] APPLY in corso [1] scrittura in corso [2] errore AXI [3] azzeramento */
#define STR_REG_PKTS            0x028U
#define STR_REG_IQ_DROP         0x02CU
#define STR_REG_TR_DROP         0x030U
#define STR_REG_IQ_PKTS         0x034U
#define STR_REG_TR_PKTS         0x038U
#define STR_ID_MAGIC            0x53545230U
#define STR_ST_APPLY            (1U << 0)
#define STR_ST_BUSY             (1U << 1)
#define STR_ST_AXI_ERR          (1U << 2)
#define STR_ST_RST              (1U << 3)
#define STR_PKT_MAGIC           0x534CU
#define STR_PKT_IQ              1U
#define STR_PKT_TRACE           2U

/* TX (pagina 0x6000), vedi rtl/lsdr_tx.v: DUC e sorgente DDR */
#define LSDR_TX_BASE            0x6000U
#define TXD_REG_CTRL            0x00CU      /* [0] abilita [1] semibanda [5:4] sorgente (0 costante, 1 rumore, 2 DDR) */
#define TXD_REG_APPLY           0x010U
#define TXD_REG_STATUS          0x014U
#define TXD_REG_DMA_CTRL        0x040U      /* [0] avvia [2:1] modo (0 una volta, 1 ciclico, 2 flusso) [3] 8+8 bit */
#define TXD_REG_DMA_BASE        0x044U
#define TXD_REG_DMA_LEN         0x048U
#define TXD_REG_DMA_PROD        0x04CU
#define TXD_REG_DMA_CONS        0x050U
#define TXD_REG_DMA_STATUS      0x054U      /* [0] attiva [1] finito [2] errore AXI [31:16] episodi di FIFO a secco */

#define DSP_CAP_MAX             8192U
#define DSP_R_MAX               8192U

static inline u32 lsdr_rd(u32 off)          { return Xil_In32(LSDR_BASE + off); }
static inline void lsdr_wr(u32 off, u32 v)  { Xil_Out32(LSDR_BASE + off, v); }

#endif
