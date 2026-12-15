/*
 * lsdr_qspi.h - lettura, cancellazione e scrittura della flash QSPI (primi 16 MB) dal firmware, in I/O singolo
 * (comandi 03, 02, D8, 06, 05, 9F: validi per qualsiasi NOR). Serve a scrivere BOOT.BIN con l'ELF in RAM caricato
 * via JTAG, anche con la scheda in boot QSPI (program_flash non parte in quel caso). Comandi UDP 0x50..0x54.
 */
#ifndef LSDR_QSPI_H
#define LSDR_QSPI_H

#include <stdint.h>

#define QSPI_MAX_RW       1024U         /* byte per comando di lettura/scrittura */
#define QSPI_SECTOR       0x10000U      /* cancellazione a blocchi da 64 KB (comando D8) */
#define QSPI_LIMIT        0x1000000U    /* indirizzi a 3 byte: primi 16 MB */
#define QSPI_KEY_ERASE    0x45524153U   /* "ERAS": obbligatoria per cancellare */
#define QSPI_KEY_WRITE    0x57524954U   /* "WRIT": obbligatoria per scrivere */

#define QERR_INIT        (-1)
#define QERR_ID          (-2)
#define QERR_RANGE       (-3)
#define QERR_TIMEOUT     (-4)
#define QERR_VERIFY      (-5)
#define QERR_ALIGN       (-6)
#define QERR_XFER        (-7)
#define QERR_PROTECT     (-8)

/* w[0] = ID JEDEC (produttore<<16 | tipo<<8 | capacita'), w[1] = capacita' in byte, w[2] = registro di stato */
int lsdr_qspi_info(uint32_t w[3]);
int lsdr_qspi_erase(uint32_t off, uint32_t len);                      /* off e len multipli di 64 KB */
int lsdr_qspi_read(uint32_t off, uint8_t *buf, uint32_t len);         /* len <= QSPI_MAX_RW */
int lsdr_qspi_write(uint32_t off, const uint8_t *buf, uint32_t len);  /* len <= QSPI_MAX_RW, rilegge e confronta */
int lsdr_qspi_crc(uint32_t off, uint32_t len, uint32_t *crc);         /* CRC-32 (zlib) del contenuto della flash */

#endif
