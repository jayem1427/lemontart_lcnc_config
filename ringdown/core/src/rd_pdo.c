/* SPDX-License-Identifier: GPL-3.0-or-later
 * PDO layout, drive configuration by SDO (shared by SOEM and the simulator),
 * and small helpers. */
#include "rd_internal.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

/* ---- string builder ---------------------------------------------------- */
void rd_sb_init(rd_sb *sb, char *buf, size_t cap)
{
    sb->p = buf;
    sb->cap = cap;
    sb->n = 0;
    if (cap) buf[0] = 0;
}

void rd_sb_str(rd_sb *sb, const char *s)
{
    while (*s && sb->n + 1 < sb->cap) sb->p[sb->n++] = *s++;
    if (sb->cap) sb->p[sb->n] = 0;
}

void rd_sb_int(rd_sb *sb, int64_t v)
{
    char tmp[24];
    int n = 0;
    uint64_t u = v < 0 ? (uint64_t)0 - (uint64_t)v : (uint64_t)v;
    do {
        tmp[n++] = (char)('0' + (int)(u % 10u));
        u /= 10u;
    } while (u && n < (int)sizeof tmp);
    if (v < 0 && sb->n + 1 < sb->cap) sb->p[sb->n++] = '-';
    while (n > 0 && sb->n + 1 < sb->cap) sb->p[sb->n++] = tmp[--n];
    if (sb->cap) sb->p[sb->n] = 0;
}

void rd_sb_hex(rd_sb *sb, uint32_t v, int digits)
{
    static const char hex[] = "0123456789ABCDEF";
    int i;
    if (digits < 1) digits = 1;
    if (digits > 8) digits = 8;
    for (i = digits - 1; i >= 0 && sb->n + 1 < sb->cap; i--)
        sb->p[sb->n++] = hex[(v >> (4 * i)) & 0xFu];
    if (sb->cap) sb->p[sb->n] = 0;
}

/* ---- thread-local error ------------------------------------------------ */
static RD_THREAD_LOCAL char g_err[1024];

void rd_set_error(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_err, sizeof g_err, fmt, ap);
    va_end(ap);
}

const char *rd_get_error(void) { return g_err; }

/* ---- layout ------------------------------------------------------------ */
static int role_bits_ok(int role, int bits)
{
    switch (role) {
    case RD_ROLE_NONE: return bits == 8 || bits == 16 || bits == 32;
    case RD_ROLE_CONTROLWORD:
    case RD_ROLE_STATUSWORD:
    case RD_ROLE_TORQUE_OFFSET:
    case RD_ROLE_TORQUE_ACTUAL: return bits == 16;
    case RD_ROLE_TARGET_POSITION:
    case RD_ROLE_POSITION_ACTUAL:
    case RD_ROLE_VELOCITY_ACTUAL:
    case RD_ROLE_FOLLOWING_ERROR: return bits == 32;
    case RD_ROLE_MODES_OF_OPERATION:
    case RD_ROLE_MODES_DISPLAY: return bits == 8;
    case RD_ROLE_DIGITAL_INPUTS: return bits == 8 || bits == 16 || bits == 32;
    default: return 0;
    }
}

int rd_layout_build(const rd_slave_config *cfg, rd_layout *lay)
{
    int i, off;
    lay->cw = lay->target = lay->mode = lay->tq_off = -1;
    lay->sw = lay->pos = lay->vel = lay->tq = lay->ferr = lay->di = lay->mode_disp = -1;
    lay->di_bytes = 0;
    if (cfg->n_rx < 1 || cfg->n_rx > RD_MAX_PDO_ENTRIES || cfg->n_tx < 1 || cfg->n_tx > RD_MAX_PDO_ENTRIES) {
        rd_set_error("slave %d: needs 1..%d RxPDO and TxPDO entries", cfg->position, RD_MAX_PDO_ENTRIES);
        return RD_ERR_ARG;
    }
    off = 0;
    for (i = 0; i < cfg->n_rx; i++) {
        const rd_pdo_entry *e = &cfg->rx[i];
        int *slot = NULL;
        if (!role_bits_ok(e->role, e->bits)) {
            rd_set_error("slave %d: RxPDO entry 0x%04X:%02X has %d bits, not valid for its role", cfg->position,
                         e->index, e->subindex, e->bits);
            return RD_ERR_ARG;
        }
        switch (e->role) {
        case RD_ROLE_NONE: break;
        case RD_ROLE_CONTROLWORD: slot = &lay->cw; break;
        case RD_ROLE_TARGET_POSITION: slot = &lay->target; break;
        case RD_ROLE_MODES_OF_OPERATION: slot = &lay->mode; break;
        case RD_ROLE_TORQUE_OFFSET: slot = &lay->tq_off; break;
        default:
            rd_set_error("slave %d: role %d is not an RxPDO role", cfg->position, e->role);
            return RD_ERR_ARG;
        }
        if (slot) {
            if (*slot >= 0) {
                rd_set_error("slave %d: RxPDO role %d mapped twice", cfg->position, e->role);
                return RD_ERR_ARG;
            }
            *slot = off;
        }
        off += e->bits / 8;
    }
    lay->out_bytes = off;
    off = 0;
    for (i = 0; i < cfg->n_tx; i++) {
        const rd_pdo_entry *e = &cfg->tx[i];
        int *slot = NULL;
        if (!role_bits_ok(e->role, e->bits)) {
            rd_set_error("slave %d: TxPDO entry 0x%04X:%02X has %d bits, not valid for its role", cfg->position,
                         e->index, e->subindex, e->bits);
            return RD_ERR_ARG;
        }
        switch (e->role) {
        case RD_ROLE_NONE: break;
        case RD_ROLE_STATUSWORD: slot = &lay->sw; break;
        case RD_ROLE_POSITION_ACTUAL: slot = &lay->pos; break;
        case RD_ROLE_VELOCITY_ACTUAL: slot = &lay->vel; break;
        case RD_ROLE_TORQUE_ACTUAL: slot = &lay->tq; break;
        case RD_ROLE_FOLLOWING_ERROR: slot = &lay->ferr; break;
        case RD_ROLE_DIGITAL_INPUTS: slot = &lay->di; lay->di_bytes = e->bits / 8; break;
        case RD_ROLE_MODES_DISPLAY: slot = &lay->mode_disp; break;
        default:
            rd_set_error("slave %d: role %d is not a TxPDO role", cfg->position, e->role);
            return RD_ERR_ARG;
        }
        if (slot) {
            if (*slot >= 0) {
                rd_set_error("slave %d: TxPDO role %d mapped twice", cfg->position, e->role);
                return RD_ERR_ARG;
            }
            *slot = off;
        }
        off += e->bits / 8;
    }
    lay->in_bytes = off;
    if (lay->cw < 0 || lay->target < 0 || lay->sw < 0 || lay->pos < 0) {
        rd_set_error("slave %d: controlword, target_position, statusword and position_actual must be mapped",
                     cfg->position);
        return RD_ERR_ARG;
    }
    return RD_OK;
}

/* ---- drive configuration in PREOP -------------------------------------- */
static int wr(rd_transport *tr, int pos, uint16_t idx, uint8_t sub, uint32_t v, int size)
{
    uint8_t b[4];
    rd_put32(b, v);
    return tr->ops->sdo_write(tr, pos, idx, sub, b, size);
}

static int map_pdo(rd_transport *tr, int pos, uint16_t pdo, const rd_pdo_entry *e, int n)
{
    int i, rc;
    if ((rc = wr(tr, pos, pdo, 0, 0, 1)) != RD_OK) return rc;
    for (i = 0; i < n; i++) {
        uint32_t v = ((uint32_t)e[i].index << 16) | ((uint32_t)e[i].subindex << 8) | e[i].bits;
        if ((rc = wr(tr, pos, pdo, (uint8_t)(i + 1), v, 4)) != RD_OK) return rc;
    }
    return wr(tr, pos, pdo, 0, (uint32_t)n, 1);
}

/* The StepperOnline A6-EC keeps every SDO write in EEPROM. Loop gains written
 * at startup would overwrite bench tuning on every connect, so they are
 * refused here no matter what the caller asks for. */
static int a6_gain_object(uint32_t vendor, uint32_t product, uint16_t index, uint8_t sub)
{
    if (vendor != 0x00400000u || product != 0x00000715u) return 0;
    if (index == 0x2001 && sub == 0x11) return 0; /* speed feedback filter: allowed */
    return index == 0x2000 || index == 0x2001;
}

int rd_configure_drive(rd_transport *tr, const rd_slave_config *cfg, uint32_t vendor, uint32_t product)
{
    int pos = cfg->position;
    int i, rc;
    int mode_mapped = 0;

    for (i = 0; i < cfg->n_startup_sdos; i++) {
        const rd_startup_sdo *s = &cfg->startup_sdos[i];
        if (s->size < 1 || s->size > RD_MAX_STARTUP_SDO_BYTES) {
            rd_set_error("slave %d: startup SDO 0x%04X:%02X has a bad size", pos, s->index, s->subindex);
            return RD_ERR_ARG;
        }
        if (a6_gain_object(vendor, product, s->index, s->subindex)) {
            rd_set_error("slave %d: startup SDO 0x%04X:%02X is a loop gain / tuning object. The A6-EC stores "
                         "every write, so gains are never written at startup",
                         pos, s->index, s->subindex);
            return RD_ERR_REFUSED;
        }
    }
    for (i = 0; i < cfg->n_startup_sdos; i++) {
        const rd_startup_sdo *s = &cfg->startup_sdos[i];
        if ((rc = tr->ops->sdo_write(tr, pos, s->index, s->subindex, s->data, s->size)) != RD_OK) return rc;
    }

    /* PDO assignment off, rewrite the mapping, assignment on. */
    if ((rc = wr(tr, pos, 0x1C12, 0, 0, 1)) != RD_OK) return rc;
    if ((rc = wr(tr, pos, 0x1C13, 0, 0, 1)) != RD_OK) return rc;
    if ((rc = map_pdo(tr, pos, 0x1600, cfg->rx, cfg->n_rx)) != RD_OK) return rc;
    if ((rc = map_pdo(tr, pos, 0x1A00, cfg->tx, cfg->n_tx)) != RD_OK) return rc;
    if ((rc = wr(tr, pos, 0x1C12, 1, 0x1600, 2)) != RD_OK) return rc;
    if ((rc = wr(tr, pos, 0x1C12, 0, 1, 1)) != RD_OK) return rc;
    if ((rc = wr(tr, pos, 0x1C13, 1, 0x1A00, 2)) != RD_OK) return rc;
    if ((rc = wr(tr, pos, 0x1C13, 0, 1, 1)) != RD_OK) return rc;

    /* Cyclic synchronous position. When 0x6060 is in the RxPDO the core
     * writes 8 every cycle; otherwise set it once here and read it back. */
    for (i = 0; i < cfg->n_rx; i++)
        if (cfg->rx[i].role == RD_ROLE_MODES_OF_OPERATION) mode_mapped = 1;
    if (!mode_mapped) {
        uint8_t back = 0;
        int size = 1;
        if ((rc = wr(tr, pos, 0x6060, 0, 8, 1)) != RD_OK) return rc;
        if ((rc = tr->ops->sdo_read(tr, pos, 0x6060, 0, &back, &size)) != RD_OK) return rc;
        if (size != 1 || back != 8) {
            rd_set_error("slave %d: 0x6060 reads %d after writing 8 (CSP)", pos, (int)back);
            return RD_ERR_IO;
        }
    }
    return RD_OK;
}
