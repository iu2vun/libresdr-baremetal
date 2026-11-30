/*
 * lsdr_ad9361_conv.c — sostituisce ad9361_conv.c del driver no-OS.
 *
 * Nel PL non c'è il core axi_ad9361: l'interfaccia dati LVDS sarà custom.
 * Finché non esiste, loopback HDL e tuning dell'interfaccia digitale non
 * sono disponibili; il driver usa i ritardi configurati nei parametri.
 */
#include <errno.h>
#include "ad9361.h"

int32_t ad9361_hdl_loopback(struct ad9361_rf_phy *phy, bool enable)
{
	(void)phy;
	(void)enable;
	return -ENODEV;
}

int32_t ad9361_dig_tune(struct ad9361_rf_phy *phy, uint32_t max_freq,
			enum dig_tune_flags flags)
{
	(void)phy;
	(void)max_freq;
	(void)flags;
	return 0;
}
