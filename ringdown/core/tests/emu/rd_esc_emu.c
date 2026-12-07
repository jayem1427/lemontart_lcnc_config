/* SPDX-License-Identifier: GPL-3.0-or-later
 * Test-only emulated EtherCAT segment.
 *
 * libringdown_rt_emu.so is the real core (rd_core.c, rd_rt.c, rd_soem.c and
 * SOEM itself, unchanged) linked with this file and
 *   -Wl,--wrap=socket,--wrap=setsockopt,--wrap=ioctl,--wrap=bind,
 *        --wrap=send,--wrap=recv,--wrap=close
 * so the raw packet socket SOEM opens ends up here instead of on a network
 * card. Every frame SOEM sends is answered the way a line of EtherCAT slave
 * controllers would answer it, by N emulated CiA402 drives. That lets the
 * test suite run the whole hardware path with no card, no root and no
 * drives: slave detection, EEPROM (SII) reads, mailbox / CoE SDO, PDO
 * mapping, FMMU and sync manager set-up, distributed clocks, the AL state
 * machine, cyclic process data with its working counter, and the repeat
 * request sequence after a lost mailbox reply.
 *
 * It is an emulator of the protocol, not of an A6-EC's servo loop: an
 * enabled drive simply follows its target one cycle late. Use sim:// for
 * anything about motion. What this one is for is everything sim:// skips.
 *
 * What it checks like a real drive would:
 *   - PDO mapping objects can only be written with the count at 0, and only
 *     with objects the drive can map.
 *   - PREOP -> SAFEOP fails (AL status code 0x001D / 0x001E) when the sync
 *     manager lengths do not match the mapped PDOs, and (0x0030) when SYNC0
 *     has not been started.
 *   - In OP a drive whose process data stops for watchdog_ms drops to
 *     SAFEOP + error 0x001B and faults.
 *   - The read mailbox empties when it is read; a lost reply is only sent
 *     again after the master toggles the repeat request bit.
 *
 * And it can misbehave on request (rd_emu_set / rd_emu_drop): lose process
 * data frames, lose mailbox requests or replies, never answer one object,
 * ignore a PDO remap, have only two FMMUs, refuse SAFEOP.
 */
#define _GNU_SOURCE
#include "rd_esc_emu.h"

#include <errno.h>
#include <net/if.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#define MEM 0x2000
#define QLEN 64
#define FRAME_MAX 1600
#define MAP_MAX 12
#define OD_MAX 400

/* ESC registers */
#define R_STADR 0x0010
#define R_DLSTAT 0x0110
#define R_ALCTL 0x0120
#define R_ALSTAT 0x0130
#define R_ALCODE 0x0134
#define R_EEPCTL 0x0502
#define R_EEPADR 0x0504
#define R_EEPDAT 0x0508
#define R_FMMU 0x0600
#define R_SM 0x0800
#define R_DCSYSTIME 0x0910
#define R_DCSYNCACT 0x0981
#define R_DCSTART0 0x0990
#define R_DCCYCLE0 0x09A0

#define SM0_START 0x1000
#define SM1_START 0x1080
#define SM2_START 0x1100
#define SM3_START 0x1400
#define MBX_LEN 0x80

enum { AL_INIT = 1, AL_PREOP = 2, AL_SAFEOP = 4, AL_OP = 8 };
enum { CIA_SOD = 0, CIA_READY, CIA_ON, CIA_OE, CIA_FAULT };

typedef struct od_entry {
    uint16_t idx;
    uint8_t sub;
    uint8_t size; /* 1, 2 or 4 */
    uint8_t ro;
    uint32_t val;
} od_entry;

typedef struct map_entry {
    uint16_t idx;
    uint8_t sub;
    uint8_t bytes;
} map_entry;

typedef struct emu_slave {
    uint8_t mem[MEM];
    uint16_t eeprom[512];
    od_entry od[OD_MAX];
    int n_od;
    int al, al_err, al_code;
    /* options */
    int fmmu_count, ignore_pdo_remap, refuse_safeop, require_sync0, watchdog_ms;
    int sdo_silent_index;
    /* mailbox */
    uint8_t last_resp[MBX_LEN];
    int have_resp, rep_req;
    /* process data */
    map_entry rx[MAP_MAX], tx[MAP_MAX];
    int n_rx, n_tx, rx_bytes, tx_bytes;
    int64_t last_pd_ns;
    /* drive */
    int cia, fault, enables;
    uint16_t cw, cw_prev;
    int32_t target, target_prev, pos, pos_prev, max_step;
    int have_target;
    int8_t mode;
    uint32_t di;
    double vel;
} emu_slave;

static struct {
    pthread_mutex_t lock;
    int n, fd, open;
    emu_slave s[RD_EMU_MAX_SLAVES];
    uint8_t q[QLEN][FRAME_MAX];
    int qlen[QLEN];
    int qhead, qtail;
    int drop[3];
    rd_emu_stats st;
    int64_t last_pd_all_ns;
    int cfg_n;
    /* options that outlive a socket open */
    int o_fmmu[RD_EMU_MAX_SLAVES], o_ignore[RD_EMU_MAX_SLAVES], o_refuse[RD_EMU_MAX_SLAVES],
        o_sync0[RD_EMU_MAX_SLAVES], o_wd[RD_EMU_MAX_SLAVES], o_silent[RD_EMU_MAX_SLAVES];
    uint32_t o_di[RD_EMU_MAX_SLAVES];
    int32_t o_pos[RD_EMU_MAX_SLAVES];
    int configured;
} E = {.lock = PTHREAD_MUTEX_INITIALIZER, .fd = -1};

static int64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static uint16_t g16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static uint32_t g32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void p16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void p32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void p64(uint8_t *p, uint64_t v)
{
    p32(p, (uint32_t)v);
    p32(p + 4, (uint32_t)(v >> 32));
}

/* ---- object dictionary --------------------------------------------------- */
static void od_add(emu_slave *s, uint16_t idx, uint8_t sub, uint8_t size, uint8_t ro, uint32_t val)
{
    if (s->n_od < OD_MAX) s->od[s->n_od++] = (od_entry){idx, sub, size, ro, val};
}

static od_entry *od_find(emu_slave *s, uint16_t idx, uint8_t sub)
{
    int i;
    for (i = 0; i < s->n_od; i++)
        if (s->od[i].idx == idx && s->od[i].sub == sub) return &s->od[i];
    return NULL;
}

static int od_has_index(emu_slave *s, uint16_t idx)
{
    int i;
    for (i = 0; i < s->n_od; i++)
        if (s->od[i].idx == idx) return 1;
    return 0;
}

/* objects the drive can put in a PDO: index, subindex, bits, 1 = RxPDO */
static const struct { uint16_t idx; uint8_t sub; uint8_t bits; uint8_t rx; } MAPPABLE[] = {
    {0x6040, 0, 16, 1}, {0x607A, 0, 32, 1}, {0x6060, 0, 8, 1},  {0x60B2, 0, 16, 1}, {0x60FF, 0, 32, 1},
    {0x6071, 0, 16, 1}, {0x6041, 0, 16, 0}, {0x6061, 0, 8, 0},  {0x6064, 0, 32, 0}, {0x606C, 0, 32, 0},
    {0x6077, 0, 16, 0}, {0x60F4, 0, 32, 0}, {0x2040, 5, 16, 0}, {0x60FD, 0, 32, 0}, {0x603F, 0, 16, 0},
};

static int mappable(uint32_t v, int rx)
{
    size_t i;
    for (i = 0; i < sizeof MAPPABLE / sizeof MAPPABLE[0]; i++)
        if (MAPPABLE[i].idx == (v >> 16) && MAPPABLE[i].sub == ((v >> 8) & 0xFF) && MAPPABLE[i].bits == (v & 0xFF) &&
            MAPPABLE[i].rx == rx)
            return 1;
    return 0;
}

static void od_init(emu_slave *s, int index)
{
    int i;
    s->n_od = 0;
    od_add(s, 0x1000, 0, 4, 1, 0x00020192);
    od_add(s, 0x1018, 0, 1, 1, 4);
    od_add(s, 0x1018, 1, 4, 1, 0x00400000);
    od_add(s, 0x1018, 2, 4, 1, 0x00000715);
    od_add(s, 0x1018, 3, 4, 1, 0x00010000);
    od_add(s, 0x1018, 4, 4, 1, 0x51A60000u + (uint32_t)index);
    od_add(s, 0x1C00, 0, 1, 1, 4);
    for (i = 1; i <= 4; i++) od_add(s, 0x1C00, (uint8_t)i, 1, 1, (uint32_t)i);
    /* power-on mapping: deliberately not the one Ringdown asks for */
    od_add(s, 0x1600, 0, 1, 0, 2);
    od_add(s, 0x1600, 1, 4, 0, 0x60400010);
    od_add(s, 0x1600, 2, 4, 0, 0x607A0020);
    for (i = 3; i <= MAP_MAX; i++) od_add(s, 0x1600, (uint8_t)i, 4, 0, 0);
    od_add(s, 0x1A00, 0, 1, 0, 2);
    od_add(s, 0x1A00, 1, 4, 0, 0x60410010);
    od_add(s, 0x1A00, 2, 4, 0, 0x60640020);
    for (i = 3; i <= MAP_MAX; i++) od_add(s, 0x1A00, (uint8_t)i, 4, 0, 0);
    od_add(s, 0x1C12, 0, 1, 0, 1);
    od_add(s, 0x1C12, 1, 2, 0, 0x1600);
    od_add(s, 0x1C13, 0, 1, 0, 1);
    od_add(s, 0x1C13, 1, 2, 0, 0x1A00);
    od_add(s, 0x6060, 0, 1, 0, 8);
    od_add(s, 0x6061, 0, 1, 1, 8);
    od_add(s, 0x6065, 0, 4, 0, 6554);
    od_add(s, 0x6066, 0, 2, 0, 250);
    od_add(s, 0x6072, 0, 2, 0, 800);
    od_add(s, 0x6502, 0, 4, 1, 0x000003AD);
    /* A6 vendor groups C00 / C01 / C04 / C13: plain 16-bit parameters */
    for (i = 1; i <= 0x40; i++) od_add(s, 0x2000, (uint8_t)i, 2, 0, 100);
    for (i = 1; i <= 0x50; i++) od_add(s, 0x2001, (uint8_t)i, 2, 0, 100);
    for (i = 1; i <= 0x14; i++) od_add(s, 0x2004, (uint8_t)i, 2, 0, 0);
    for (i = 1; i <= 0x10; i++) od_add(s, 0x2013, (uint8_t)i, 2, 0, 1);
}

/* ---- EEPROM (SII) --------------------------------------------------------- */
static void sii_bytes(emu_slave *s, int *word, const uint8_t *data, int n)
{
    int i;
    for (i = 0; i < n; i += 2) {
        uint16_t w = data[i];
        if (i + 1 < n) w |= (uint16_t)(data[i + 1] << 8);
        s->eeprom[(*word)++] = w;
    }
}

static void sii_cat(emu_slave *s, int *word, uint16_t type, const uint8_t *data, int n)
{
    s->eeprom[(*word)++] = type;
    s->eeprom[(*word)++] = (uint16_t)((n + 1) / 2);
    sii_bytes(s, word, data, n);
}

static void eeprom_init(emu_slave *s, int index)
{
    static const char name[] = "A6-EC (emulated)";
    uint8_t buf[64];
    int w = 0x40, n;
    memset(s->eeprom, 0xFF, sizeof s->eeprom);
    memset(s->eeprom, 0, 0x40 * sizeof(uint16_t));
    s->eeprom[0x08] = 0x0000; s->eeprom[0x09] = 0x0040; /* vendor 0x00400000 */
    s->eeprom[0x0A] = 0x0715; s->eeprom[0x0B] = 0x0000; /* product 0x00000715 */
    s->eeprom[0x0C] = 0x0000; s->eeprom[0x0D] = 0x0001; /* revision */
    s->eeprom[0x0E] = (uint16_t)index; s->eeprom[0x0F] = 0x51A6; /* serial */
    s->eeprom[0x18] = SM0_START; s->eeprom[0x19] = MBX_LEN;
    s->eeprom[0x1A] = SM1_START; s->eeprom[0x1B] = MBX_LEN;
    s->eeprom[0x1C] = 0x0004; /* CoE */
    /* strings: one string, the device name */
    n = 0;
    buf[n++] = 1;
    buf[n++] = (uint8_t)(sizeof name - 1);
    memcpy(buf + n, name, sizeof name - 1);
    n += (int)sizeof name - 1;
    sii_cat(s, &w, 10, buf, n);
    /* general: name string 1, CoE with SDO + PDO assign + PDO config */
    memset(buf, 0, 32);
    buf[3] = 1;
    buf[5] = 0x0D;
    sii_cat(s, &w, 30, buf, 32);
    /* FMMU functions: outputs, inputs, mailbox state */
    buf[0] = 1; buf[1] = 2; buf[2] = 3; buf[3] = 0xFF;
    sii_cat(s, &w, 40, buf, 4);
    /* sync managers: start, length, control, status, activate, type */
    n = 0;
    p16(buf + n, SM0_START); p16(buf + n + 2, MBX_LEN); buf[n + 4] = 0x26; buf[n + 5] = 0; buf[n + 6] = 1; buf[n + 7] = 1; n += 8;
    p16(buf + n, SM1_START); p16(buf + n + 2, MBX_LEN); buf[n + 4] = 0x22; buf[n + 5] = 0; buf[n + 6] = 1; buf[n + 7] = 2; n += 8;
    p16(buf + n, SM2_START); p16(buf + n + 2, 0);       buf[n + 4] = 0x64; buf[n + 5] = 0; buf[n + 6] = 1; buf[n + 7] = 3; n += 8;
    p16(buf + n, SM3_START); p16(buf + n + 2, 0);       buf[n + 4] = 0x20; buf[n + 5] = 0; buf[n + 6] = 1; buf[n + 7] = 4; n += 8;
    sii_cat(s, &w, 41, buf, n);
    s->eeprom[w] = 0xFFFF;
}

/* ---- slave reset ----------------------------------------------------------- */
static void set_al(emu_slave *s, int state, int err, int code)
{
    s->al = state;
    s->al_err = err;
    s->al_code = code;
    p16(s->mem + R_ALSTAT, (uint16_t)(state | (err ? 0x10 : 0)));
    p16(s->mem + R_ALCODE, (uint16_t)code);
}

static void slave_reset(emu_slave *s, int index, int n)
{
    memset(s, 0, sizeof *s);
    s->fmmu_count = E.o_fmmu[index];
    s->ignore_pdo_remap = E.o_ignore[index];
    s->refuse_safeop = E.o_refuse[index];
    s->require_sync0 = E.o_sync0[index];
    s->watchdog_ms = E.o_wd[index];
    s->sdo_silent_index = E.o_silent[index];
    s->di = E.o_di[index];
    s->pos = s->pos_prev = E.o_pos[index];
    s->mode = 8;
    s->mem[0x0000] = 0x11;
    s->mem[0x0001] = 0x02;
    s->mem[0x0004] = (uint8_t)s->fmmu_count;
    s->mem[0x0005] = 4;
    s->mem[0x0006] = 8;
    s->mem[0x0007] = 0x0F;
    p16(s->mem + 0x0008, 0x000C); /* distributed clocks, 64 bit */
    p16(s->mem + R_DLSTAT, (uint16_t)(0x0200 | (index < n - 1 ? 0x0800 : 0)));
    p16(s->mem + 0x0140, 0x0005);
    od_init(s, index);
    eeprom_init(s, index);
    set_al(s, AL_INIT, 0, 0);
}

static void defaults(int n)
{
    int i;
    if (n < 1) n = 1;
    if (n > RD_EMU_MAX_SLAVES) n = RD_EMU_MAX_SLAVES;
    E.cfg_n = n;
    for (i = 0; i < RD_EMU_MAX_SLAVES; i++) {
        E.o_fmmu[i] = 3;
        E.o_ignore[i] = 0;
        E.o_refuse[i] = 0;
        E.o_sync0[i] = 1;
        E.o_wd[i] = 200;
        E.o_silent[i] = -1;
        E.o_di[i] = 0;
        E.o_pos[i] = 1000 * (i + 1);
    }
    E.configured = 1;
}

static void bus_reset(void)
{
    int i;
    if (!E.configured) defaults(4);
    E.n = E.cfg_n;
    for (i = 0; i < E.n; i++) slave_reset(&E.s[i], i, E.n);
    E.qhead = E.qtail = 0;
    E.last_pd_all_ns = 0;
    memset(E.drop, 0, sizeof E.drop);
    memset(&E.st, 0, sizeof E.st);
}

/* ---- PDO mapping ------------------------------------------------------------ */
static int build_map(emu_slave *s, uint16_t assign, map_entry *out, int *n_out)
{
    od_entry *cnt = od_find(s, assign, 0), *pdo;
    int i, n, bytes = 0;
    *n_out = 0;
    if (!cnt || cnt->val == 0) return 0;
    pdo = od_find(s, assign, 1);
    if (!pdo || !od_find(s, (uint16_t)pdo->val, 0)) return 0;
    n = (int)od_find(s, (uint16_t)pdo->val, 0)->val;
    for (i = 1; i <= n && i <= MAP_MAX; i++) {
        uint32_t v = od_find(s, (uint16_t)pdo->val, (uint8_t)i)->val;
        out[*n_out] = (map_entry){(uint16_t)(v >> 16), (uint8_t)(v >> 8), (uint8_t)((v & 0xFF) / 8)};
        bytes += out[*n_out].bytes;
        (*n_out)++;
    }
    return bytes;
}

/* ---- AL state machine --------------------------------------------------------- */
static void al_request(emu_slave *s)
{
    int req = s->mem[R_ALCTL] & 0x0F, ack = s->mem[R_ALCTL] & 0x10;
    int cur = s->al;
    if (ack) s->al_err = 0, s->al_code = 0;
    switch (req) {
    case AL_INIT:
        cur = AL_INIT;
        break;
    case AL_PREOP:
        cur = AL_PREOP;
        break;
    case AL_SAFEOP:
        if (s->al == AL_OP || s->al == AL_SAFEOP) {
            cur = AL_SAFEOP;
        } else if (s->al == AL_PREOP) {
            int sm2 = g16(s->mem + R_SM + 16 + 2), sm3 = g16(s->mem + R_SM + 24 + 2);
            s->rx_bytes = build_map(s, 0x1C12, s->rx, &s->n_rx);
            s->tx_bytes = build_map(s, 0x1C13, s->tx, &s->n_tx);
            if (s->refuse_safeop) {
                set_al(s, AL_PREOP, 1, s->refuse_safeop);
                return;
            }
            if (sm2 != s->rx_bytes) {
                set_al(s, AL_PREOP, 1, 0x001D); /* invalid output configuration */
                return;
            }
            if (sm3 != s->tx_bytes) {
                set_al(s, AL_PREOP, 1, 0x001E); /* invalid input configuration */
                return;
            }
            if (s->require_sync0 && (s->mem[R_DCSYNCACT] & 0x03) != 0x03) {
                set_al(s, AL_PREOP, 1, 0x0030); /* invalid DC sync configuration */
                return;
            }
            cur = AL_SAFEOP;
        } else {
            set_al(s, s->al, 1, 0x0011); /* invalid requested state change */
            return;
        }
        break;
    case AL_OP:
        if (s->al == AL_SAFEOP || s->al == AL_OP) {
            cur = AL_OP;
            s->last_pd_ns = now_ns();
        } else {
            set_al(s, s->al, 1, 0x0011);
            return;
        }
        break;
    default:
        set_al(s, s->al, 1, 0x0012); /* unknown requested state */
        return;
    }
    if (cur != AL_OP) {
        s->cia = s->fault ? CIA_FAULT : CIA_SOD; /* power stage off outside OP */
        s->have_target = 0;
    }
    set_al(s, cur, s->al_err, s->al_code);
}

/* ---- CoE SDO --------------------------------------------------------------------- */
static void sdo_abort(uint8_t *r, uint32_t code)
{
    p16(r + 0, 10);
    p16(r + 6, 2 << 12); /* SDO request service carries the abort */
    r[8] = 0x80;
    p32(r + 12, code);
}

/* Returns 1 when a reply was written to r. */
static int sdo_handle(emu_slave *s, const uint8_t *q, uint8_t *r)
{
    static const char devname[] = "A6-EC (emulated)";
    uint16_t idx = g16(q + 9);
    uint8_t sub = q[11], cmd = q[8];
    od_entry *e;
    E.st.sdo_requests++;
    memset(r, 0, MBX_LEN);
    r[5] = (uint8_t)(0x03 | (q[5] & 0xF0)); /* CoE, same counter */
    r[9] = q[9];
    r[10] = q[10];
    r[11] = sub;
    if ((q[5] & 0x0F) != 0x03 || (g16(q + 6) >> 12) != 2) {
        sdo_abort(r, 0x05040001); /* not an SDO request */
        return 1;
    }
    if ((int)idx == s->sdo_silent_index) return 0;
    e = od_find(s, idx, sub);
    if ((cmd & 0xE0) == 0x40) { /* upload */
        if (idx == 0x1008 && sub == 0) {
            int n = (int)sizeof devname - 1;
            p16(r + 0, (uint16_t)(10 + n));
            p16(r + 6, 3 << 12);
            r[8] = 0x41; /* normal transfer, size indicated */
            p32(r + 12, (uint32_t)n);
            memcpy(r + 16, devname, (size_t)n);
            return 1;
        }
        if (!e) {
            sdo_abort(r, od_has_index(s, idx) ? 0x06090011 : 0x06020000);
            return 1;
        }
        p16(r + 0, 10);
        p16(r + 6, 3 << 12);
        r[8] = (uint8_t)(0x43 | ((4 - e->size) << 2));
        p32(r + 12, e->val);
        return 1;
    }
    if ((cmd & 0xE0) == 0x20) { /* download */
        uint32_t v = 0;
        int size;
        if (cmd & 0x02) {
            size = 4 - ((cmd >> 2) & 3);
            memcpy(&v, q + 12, (size_t)size);
        } else {
            size = (int)g32(q + 12);
            if (size > 4) {
                sdo_abort(r, 0x06070012); /* length too high */
                return 1;
            }
            memcpy(&v, q + 16, (size_t)size);
        }
        if (!e) {
            sdo_abort(r, od_has_index(s, idx) ? 0x06090011 : 0x06020000);
            return 1;
        }
        if (e->ro) {
            sdo_abort(r, 0x06010002);
            return 1;
        }
        if (size != e->size) {
            sdo_abort(r, 0x06070010); /* length does not match */
            return 1;
        }
        if (s->ignore_pdo_remap && (idx == 0x1600 || idx == 0x1A00 || idx == 0x1C12 || idx == 0x1C13)) {
            p16(r + 0, 10); /* says yes, keeps its own mapping */
            p16(r + 6, 3 << 12);
            r[8] = 0x60;
            return 1;
        }
        if (idx == 0x1600 || idx == 0x1A00) {
            if (sub > 0 && od_find(s, idx, 0)->val != 0) {
                sdo_abort(r, 0x06010003); /* entries are locked while the count is not 0 */
                return 1;
            }
            if (sub > 0 && v != 0 && !mappable(v, idx == 0x1600)) {
                sdo_abort(r, 0x06040041); /* cannot be mapped */
                return 1;
            }
            if (sub == 0 && v > MAP_MAX) {
                sdo_abort(r, 0x06090030);
                return 1;
            }
        }
        if ((idx == 0x1C12 || idx == 0x1C13) && s->al != AL_PREOP) {
            sdo_abort(r, 0x08000022); /* not in this state */
            return 1;
        }
        e->val = v;
        if (idx == 0x6060) {
            s->mode = (int8_t)v;
            od_find(s, 0x6061, 0)->val = v & 0xFF;
        }
        p16(r + 0, 10);
        p16(r + 6, 3 << 12);
        r[8] = 0x60;
        return 1;
    }
    sdo_abort(r, 0x05040001);
    return 1;
}

/* ---- the drive behind the process data ------------------------------------------- */
static void drive_inputs(emu_slave *s)
{
    uint8_t *p = s->mem + SM3_START;
    uint16_t sw;
    int i;
    switch (s->cia) {
    case CIA_READY: sw = 0x0231; break;
    case CIA_ON: sw = 0x0233; break;
    case CIA_OE: sw = 0x1237; break;
    case CIA_FAULT: sw = 0x0218; break;
    default: sw = 0x0250; break;
    }
    for (i = 0; i < s->n_tx; i++) {
        const map_entry *m = &s->tx[i];
        uint32_t v = 0;
        switch (m->idx) {
        case 0x6041: v = sw; break;
        case 0x6061: v = (uint8_t)s->mode; break;
        case 0x6064: v = (uint32_t)s->pos; break;
        case 0x606C: v = (uint32_t)(int32_t)s->vel; break;
        case 0x6077: v = 0; break;
        case 0x60F4: v = s->cia == CIA_OE ? (uint32_t)(s->target - s->pos) : 0; break;
        case 0x2040: v = s->di & 0xFFFF; break;
        case 0x60FD: v = s->di << 16; break;
        default: break;
        }
        if (m->bytes == 1) p[0] = (uint8_t)v;
        else if (m->bytes == 2) p16(p, (uint16_t)v);
        else p32(p, v);
        p += m->bytes;
    }
}

static void drive_step(emu_slave *s)
{
    const uint8_t *p = s->mem + SM2_START;
    uint16_t cw = s->cw;
    int32_t target = s->target;
    int i, cycle_ns;
    for (i = 0; i < s->n_rx; i++) {
        const map_entry *m = &s->rx[i];
        if (m->idx == 0x6040) cw = g16(p);
        else if (m->idx == 0x607A) target = (int32_t)g32(p);
        else if (m->idx == 0x6060) s->mode = (int8_t)p[0];
        p += m->bytes;
    }
    if (s->fault) {
        s->cia = CIA_FAULT;
        if ((cw & 0x80) && !(s->cw & 0x80)) { /* rising edge of fault reset */
            s->fault = 0;
            s->cia = CIA_SOD;
        }
    } else if ((cw & 0x02) == 0 || (cw & 0x86) == 0x02) {
        s->cia = CIA_SOD; /* disable voltage / quick stop */
    } else if ((cw & 0x87) == 0x06) {
        s->cia = CIA_READY;
    } else if ((cw & 0x8F) == 0x07) {
        if (s->cia == CIA_READY || s->cia == CIA_OE) s->cia = CIA_ON;
    } else if ((cw & 0x8F) == 0x0F) {
        if (s->cia == CIA_READY) s->cia = CIA_ON;
        else if (s->cia == CIA_ON && s->mode == 8) {
            s->cia = CIA_OE;
            s->enables++;
            s->have_target = 0;
        }
    }
    s->pos_prev = s->pos;
    if (s->cia == CIA_OE) {
        if (s->have_target) {
            int32_t d = target - s->target_prev;
            if (d < 0) d = -d;
            if (d > s->max_step) s->max_step = d;
            s->pos = s->target_prev; /* follows one cycle late */
        }
        s->have_target = 1;
    } else {
        s->have_target = 0;
    }
    cycle_ns = (int)g32(s->mem + R_DCCYCLE0);
    if (cycle_ns <= 0) cycle_ns = 1000000;
    s->vel = (double)(s->pos - s->pos_prev) * 1e9 / (double)cycle_ns;
    s->target_prev = target;
    s->target = target;
    s->cw_prev = s->cw;
    s->cw = cw;
}

/* ---- register / memory access ------------------------------------------------------- */
static int is_mbx_reg(int ado, int len)
{
    /* SM0 status, SM1 status (+ activate, the repeat request), SM1 PDI control (the repeat ack) */
    return (ado == R_SM + 5 || ado == R_SM + 8 + 5 || ado == R_SM + 8 + 7) && len <= 2;
}

typedef struct frame_ctx {
    int drop;      /* swallow this frame */
    int has_pd;
    int64_t tid;
} frame_ctx;

static void count_mbx(frame_ctx *fc)
{
    E.st.mbx_datagrams++;
    if (E.st.pd_thread_id && fc->tid == E.st.pd_thread_id) E.st.mbx_from_pd_thread++;
}

/* Returns 1 if the read happened (working counter counts). */
static int reg_read(emu_slave *s, int ado, uint8_t *data, int len, frame_ctx *fc)
{
    if (ado < 0 || ado + len > MEM) return 0;
    if (ado == SM1_START) { /* fetch the reply from the read mailbox */
        count_mbx(fc);
        if (!(s->mem[R_SM + 8 + 5] & 0x08)) return 0; /* empty */
        memcpy(data, s->mem + ado, (size_t)len);
        s->mem[R_SM + 8 + 5] &= (uint8_t)~0x08;
        if (E.drop[RD_EMU_DROP_MBX_REPLY] > 0) {
            E.drop[RD_EMU_DROP_MBX_REPLY]--;
            fc->drop = 1; /* the drive sent it, the frame never made it back */
        }
        return 1;
    }
    if (ado > SM1_START && ado < SM1_START + MBX_LEN) return 0;
    if (is_mbx_reg(ado, len)) count_mbx(fc);
    if (ado < R_DCSYSTIME + 16 && ado + len > 0x0900) {
        /* receive times and system time: this emulator's clock is the PC's */
        uint64_t t = (uint64_t)now_ns();
        p32(s->mem + 0x0900, (uint32_t)t);
        p32(s->mem + 0x0904, (uint32_t)t + 200);
        p64(s->mem + R_DCSYSTIME, t);
        p64(s->mem + 0x0918, t);
    }
    memcpy(data, s->mem + ado, (size_t)len);
    return 1;
}

static int reg_write(emu_slave *s, int ado, const uint8_t *data, int len, frame_ctx *fc)
{
    uint8_t keep_info[16], keep_al[6], keep_sm[4], keep_dl[2], keep_fmmu[16 * 8];
    int fmmu_end;
    if (ado < 0 || ado + len > MEM) return 0;
    if (ado == SM0_START) { /* a mailbox request */
        uint8_t reply[MBX_LEN];
        count_mbx(fc);
        if (s->al < AL_PREOP) return 0;
        if (E.drop[RD_EMU_DROP_MBX_REQUEST] > 0) {
            E.drop[RD_EMU_DROP_MBX_REQUEST]--;
            fc->drop = 1; /* lost on the way out: the drive never saw it */
            return 0;
        }
        memcpy(s->mem + ado, data, (size_t)(len < MBX_LEN ? len : MBX_LEN));
        if (sdo_handle(s, s->mem + ado, reply)) {
            memcpy(s->mem + SM1_START, reply, MBX_LEN);
            memcpy(s->last_resp, reply, MBX_LEN);
            s->have_resp = 1;
            s->mem[R_SM + 8 + 5] |= 0x08; /* read mailbox full */
        }
        return 1;
    }
    if (ado >= SM0_START && ado < SM1_START + MBX_LEN) return 0;
    if (is_mbx_reg(ado, len)) count_mbx(fc);
    memcpy(keep_info, s->mem, 16);
    memcpy(keep_dl, s->mem + R_DLSTAT, 2);
    memcpy(keep_al, s->mem + R_ALSTAT, 6);
    keep_sm[0] = s->mem[R_SM + 5];
    keep_sm[1] = s->mem[R_SM + 8 + 5];
    keep_sm[2] = s->mem[R_SM + 8 + 7];
    keep_sm[3] = 0;
    memcpy(keep_fmmu, s->mem + R_FMMU, sizeof keep_fmmu);
    memcpy(s->mem + ado, data, (size_t)len);
    /* FMMUs this ESC does not have are not there to be written */
    fmmu_end = 16 * s->fmmu_count;
    if (fmmu_end < (int)sizeof keep_fmmu)
        memcpy(s->mem + R_FMMU + fmmu_end, keep_fmmu + fmmu_end, sizeof keep_fmmu - (size_t)fmmu_end);
    memcpy(s->mem, keep_info, 16);
    memcpy(s->mem + R_DLSTAT, keep_dl, 2);
    memcpy(s->mem + R_ALSTAT, keep_al, 6);
    s->mem[R_SM + 5] = keep_sm[0];
    s->mem[R_SM + 8 + 5] = keep_sm[1];
    s->mem[R_SM + 8 + 7] = keep_sm[2];

    if (ado <= R_ALCTL + 1 && ado + len > R_ALCTL) al_request(s);
    if (ado <= R_EEPCTL + 1 && ado + len > R_EEPCTL) {
        if ((s->mem[R_EEPCTL + 1] & 0x07) == 0x01) { /* read command */
            uint32_t a = g32(s->mem + R_EEPADR);
            int k;
            for (k = 0; k < 2; k++) p16(s->mem + R_EEPDAT + 2 * k, a + (uint32_t)k < 512 ? s->eeprom[a + (uint32_t)k] : 0xFFFF);
        }
        s->mem[R_EEPCTL + 1] &= (uint8_t)~0x87; /* done, not busy */
    }
    if (ado <= R_SM + 8 + 6 && ado + len > R_SM + 8 + 6) { /* SM1 activate: repeat request */
        int rep = (s->mem[R_SM + 8 + 6] >> 1) & 1;
        if (rep != s->rep_req) {
            s->rep_req = rep;
            if (s->have_resp) {
                memcpy(s->mem + SM1_START, s->last_resp, MBX_LEN);
                s->mem[R_SM + 8 + 5] |= 0x08;
                E.st.sdo_repeats++;
            }
            s->mem[R_SM + 8 + 7] = (uint8_t)((s->mem[R_SM + 8 + 7] & ~0x02) | (rep << 1)); /* repeat ack */
        }
    }
    return 1;
}

/* LRD / LWR / LRW through the FMMUs. Returns the working counter increment. */
static int logical(emu_slave *s, int cmd, uint32_t adr, uint8_t *data, int len)
{
    int f, did_read = 0, did_write = 0, refreshed = 0;
    for (f = 0; f < s->fmmu_count && f < 8; f++) {
        const uint8_t *r = s->mem + R_FMMU + 16 * f;
        uint32_t ls = g32(r), ll = g16(r + 4);
        int phys = g16(r + 8), type = r[11], active = r[12] & 1;
        uint32_t lo, hi;
        int p, n;
        if (!active || ll == 0) continue;
        lo = ls > adr ? ls : adr;
        hi = (ls + ll) < (adr + (uint32_t)len) ? (ls + ll) : (adr + (uint32_t)len);
        if (lo >= hi) continue;
        p = phys + (int)(lo - ls);
        n = (int)(hi - lo);
        if (p < 0 || p + n > MEM) continue;
        if ((type & 1) && cmd != 11) { /* read */
            if (p >= SM3_START) {
                if (s->al < AL_SAFEOP) continue; /* input sync manager is off before SAFEOP */
                if (!refreshed) {
                    drive_inputs(s);
                    refreshed = 1;
                }
            }
            memcpy(data + (lo - adr), s->mem + p, (size_t)n);
            did_read = 1;
        }
        if ((type & 2) && cmd != 10) { /* write */
            if (s->al < AL_SAFEOP) continue;
            memcpy(s->mem + p, data + (lo - adr), (size_t)n);
            did_write = 1;
        }
    }
    if (did_write && s->al == AL_OP) {
        drive_step(s);
        s->last_pd_ns = now_ns();
    }
    if (cmd == 12) return did_read + 2 * did_write;
    return cmd == 10 ? did_read : did_write;
}

static void watchdogs(void)
{
    int64_t t = now_ns();
    int i;
    for (i = 0; i < E.n; i++) {
        emu_slave *s = &E.s[i];
        if (s->al == AL_OP && s->watchdog_ms > 0 && t - s->last_pd_ns > (int64_t)s->watchdog_ms * 1000000LL) {
            set_al(s, AL_SAFEOP, 1, 0x001B); /* sync manager watchdog */
            s->fault = 1;
            s->cia = CIA_FAULT;
            E.st.wd_trips++;
        }
    }
}

/* ---- one frame ----------------------------------------------------------------------- */
static void process_frame(uint8_t *f, int flen, frame_ctx *fc)
{
    int off = 16, more = 1;
    if (flen < 16 + 12 || f[12] != 0x88 || f[13] != 0xA4) return;
    watchdogs();
    while (more && off + 10 <= flen) {
        uint8_t cmd = f[off];
        uint16_t adp = g16(f + off + 2), ado = g16(f + off + 4);
        uint16_t lw = g16(f + off + 6);
        int len = lw & 0x7FF, wkc, i;
        uint8_t *data = f + off + 10;
        uint8_t brd[FRAME_MAX];
        more = (lw & 0x8000) != 0;
        if (off + 10 + len + 2 > flen) return;
        wkc = g16(data + len);
        if (cmd == 7 || cmd == 9) memset(brd, 0, (size_t)len);
        for (i = 0; i < E.n; i++) {
            emu_slave *s = &E.s[i];
            int mine;
            switch (cmd) {
            case 1: case 2: case 3: /* APRD APWR APRW */
                if (adp == 0) {
                    if (cmd != 2) {
                        uint8_t tmp[FRAME_MAX];
                        if (reg_read(s, ado, tmp, len, fc)) {
                            if (cmd == 3) { /* read old, then write */
                                uint8_t in[FRAME_MAX];
                                memcpy(in, data, (size_t)len);
                                memcpy(data, tmp, (size_t)len);
                                wkc += 1;
                                if (reg_write(s, ado, in, len, fc)) wkc += 2;
                            } else {
                                memcpy(data, tmp, (size_t)len);
                                wkc += 1;
                            }
                        }
                    } else if (reg_write(s, ado, data, len, fc)) {
                        wkc += 1;
                    }
                }
                adp++;
                break;
            case 4: case 5: case 6: /* FPRD FPWR FPRW */
                mine = g16(s->mem + R_STADR) == adp;
                if (!mine) break;
                if (cmd == 4) {
                    if (reg_read(s, ado, data, len, fc)) wkc += 1;
                } else if (cmd == 5) {
                    if (reg_write(s, ado, data, len, fc)) wkc += 1;
                } else {
                    uint8_t in[FRAME_MAX], tmp[FRAME_MAX];
                    memcpy(in, data, (size_t)len);
                    if (reg_read(s, ado, tmp, len, fc)) {
                        memcpy(data, tmp, (size_t)len);
                        wkc += 1;
                    }
                    if (reg_write(s, ado, in, len, fc)) wkc += 2;
                }
                break;
            case 7: { /* BRD: the answer is the OR of every slave */
                uint8_t tmp[FRAME_MAX];
                int k;
                if (reg_read(s, ado, tmp, len, fc)) {
                    for (k = 0; k < len; k++) brd[k] |= tmp[k];
                    wkc += 1;
                }
                adp++;
                break;
            }
            case 8: /* BWR */
                if (reg_write(s, ado, data, len, fc)) wkc += 1;
                adp++;
                break;
            case 10: case 11: case 12: /* LRD LWR LRW */
                wkc += logical(s, cmd, (uint32_t)adp | ((uint32_t)ado << 16), data, len);
                break;
            case 13: case 14: /* ARMW FRMW: one slave is read, the rest are written */
                mine = cmd == 13 ? adp == 0 : g16(s->mem + R_STADR) == adp;
                if (mine) {
                    if (reg_read(s, ado, data, len, fc)) wkc += 1;
                }
                if (cmd == 13) adp++;
                break;
            default: break;
            }
        }
        if (cmd == 7) memcpy(data, brd, (size_t)len);
        if (cmd == 10 || cmd == 11 || cmd == 12) fc->has_pd = 1;
        if (cmd <= 3 || cmd == 7 || cmd == 8 || cmd == 13) p16(f + off + 2, adp);
        p16(data + len, (uint16_t)wkc);
        off += 10 + len + 2;
    }
}

static void on_send(const uint8_t *buf, int len)
{
    frame_ctx fc = {0, 0, (int64_t)syscall(SYS_gettid)};
    uint8_t f[FRAME_MAX];
    int next;
    if (len > FRAME_MAX) return;
    memcpy(f, buf, (size_t)len);
    E.st.frames++;
    process_frame(f, len, &fc);
    if (fc.has_pd) {
        int64_t t = now_ns();
        int i, all_op = 1, cycle = 0;
        E.st.pd_frames++;
        E.st.pd_thread_id = fc.tid;
        for (i = 0; i < E.n; i++) {
            if (E.s[i].al != AL_OP) all_op = 0;
            if (!cycle) cycle = (int)g32(E.s[i].mem + R_DCCYCLE0);
        }
        if (all_op && E.last_pd_all_ns) {
            int64_t gap = t - E.last_pd_all_ns;
            if (gap > E.st.pd_gap_max_ns) E.st.pd_gap_max_ns = gap;
            if (cycle > 0 && gap > (int64_t)cycle * 3 / 2) E.st.pd_late++;
        }
        E.last_pd_all_ns = all_op ? t : 0;
        if (E.drop[RD_EMU_DROP_PD] > 0) {
            E.drop[RD_EMU_DROP_PD]--;
            fc.drop = 1;
        }
    }
    if (fc.drop) {
        E.st.dropped_frames++;
        return;
    }
    next = (E.qtail + 1) % QLEN;
    if (next == E.qhead) return; /* nobody is reading: drop */
    memcpy(E.q[E.qtail], f, (size_t)len);
    E.qlen[E.qtail] = len;
    E.qtail = next;
}

/* ---- control API ------------------------------------------------------------------------ */
void rd_emu_reset(int n_slaves)
{
    pthread_mutex_lock(&E.lock);
    defaults(n_slaves);
    if (!E.open) bus_reset();
    pthread_mutex_unlock(&E.lock);
}

int rd_emu_set(int slave, const char *name, int64_t value)
{
    int i, rc = 0;
    pthread_mutex_lock(&E.lock);
    if (!E.configured) defaults(4);
    if (strcmp(name, "clear_stats") == 0) {
        E.st.pd_gap_max_ns = E.st.pd_late = 0;
        E.st.mbx_datagrams = E.st.mbx_from_pd_thread = 0;
        E.st.sdo_requests = E.st.sdo_repeats = E.st.dropped_frames = 0;
        for (i = 0; i < E.n; i++) E.s[i].max_step = 0;
        pthread_mutex_unlock(&E.lock);
        return 0;
    }
    for (i = 0; i < RD_EMU_MAX_SLAVES; i++) {
        emu_slave *s = &E.s[i];
        int live = E.open && i < E.n;
        if (slave >= 0 && slave != i) continue;
        if (strcmp(name, "fmmu_count") == 0) {
            E.o_fmmu[i] = (int)value;
        } else if (strcmp(name, "ignore_pdo_remap") == 0) {
            E.o_ignore[i] = (int)value;
            if (live) s->ignore_pdo_remap = (int)value;
        } else if (strcmp(name, "refuse_safeop") == 0) {
            E.o_refuse[i] = (int)value;
            if (live) s->refuse_safeop = (int)value;
        } else if (strcmp(name, "require_sync0") == 0) {
            E.o_sync0[i] = (int)value;
            if (live) s->require_sync0 = (int)value;
        } else if (strcmp(name, "watchdog_ms") == 0) {
            E.o_wd[i] = (int)value;
            if (live) s->watchdog_ms = (int)value;
        } else if (strcmp(name, "sdo_silent_index") == 0) {
            E.o_silent[i] = (int)value;
            if (live) s->sdo_silent_index = (int)value;
        } else if (strcmp(name, "di") == 0) {
            E.o_di[i] = (uint32_t)value;
            if (live) s->di = (uint32_t)value;
        } else if (strcmp(name, "position") == 0) {
            E.o_pos[i] = (int32_t)value;
            if (live && s->cia != CIA_OE) s->pos = s->pos_prev = (int32_t)value;
        } else if (strcmp(name, "fault") == 0) {
            if (live && value) {
                s->fault = 1;
                s->cia = CIA_FAULT;
            }
        } else {
            rc = -1;
        }
    }
    pthread_mutex_unlock(&E.lock);
    return rc;
}

void rd_emu_drop(int kind, int count)
{
    pthread_mutex_lock(&E.lock);
    if (kind >= 0 && kind < 3) E.drop[kind] = count;
    pthread_mutex_unlock(&E.lock);
}

void rd_emu_get_stats(rd_emu_stats *out)
{
    int i;
    pthread_mutex_lock(&E.lock);
    *out = E.st;
    out->n_slaves = E.n;
    out->socket_open = E.open;
    for (i = 0; i < E.n; i++) {
        const emu_slave *s = &E.s[i];
        int cycle = (int)g32(s->mem + R_DCCYCLE0);
        out->al_state[i] = s->al | (s->al_err ? 0x10 : 0);
        out->al_code[i] = s->al_code;
        out->cia_state[i] = s->cia;
        out->controlword[i] = s->cw;
        out->target[i] = s->target;
        out->position[i] = s->pos;
        out->sync0_active[i] = (s->mem[R_DCSYNCACT] & 3) == 3;
        out->sync0_cycle_ns[i] = cycle;
        out->sync0_shift_ns[i] = 0;
        if (cycle > 0) {
            uint64_t start = (uint64_t)g32(s->mem + R_DCSTART0) | ((uint64_t)g32(s->mem + R_DCSTART0 + 4) << 32);
            out->sync0_shift_ns[i] = (int32_t)(start % (uint64_t)cycle);
        }
        out->max_target_step[i] = s->max_step;
        out->enables[i] = s->enables;
    }
    pthread_mutex_unlock(&E.lock);
}

int rd_emu_stats_size(void) { return (int)sizeof(rd_emu_stats); }

/* ---- the fake socket ------------------------------------------------------------------- */
int __real_socket(int domain, int type, int protocol);
int __real_setsockopt(int fd, int level, int name, const void *val, socklen_t len);
int __real_ioctl(int fd, unsigned long req, void *arg);
int __real_bind(int fd, const struct sockaddr *addr, socklen_t len);
ssize_t __real_send(int fd, const void *buf, size_t len, int flags);
ssize_t __real_recv(int fd, void *buf, size_t len, int flags);
int __real_close(int fd);

int __wrap_socket(int domain, int type, int protocol);
int __wrap_setsockopt(int fd, int level, int name, const void *val, socklen_t len);
int __wrap_ioctl(int fd, unsigned long req, ...);
int __wrap_bind(int fd, const struct sockaddr *addr, socklen_t len);
ssize_t __wrap_send(int fd, const void *buf, size_t len, int flags);
ssize_t __wrap_recv(int fd, void *buf, size_t len, int flags);
int __wrap_close(int fd);

int __wrap_socket(int domain, int type, int protocol)
{
    int fd;
    if (domain != PF_PACKET) return __real_socket(domain, type, protocol);
    pthread_mutex_lock(&E.lock);
    if (E.open) {
        pthread_mutex_unlock(&E.lock);
        errno = EBUSY;
        return -1;
    }
    fd = eventfd(0, 0); /* a real descriptor, so close() and friends behave */
    if (fd >= 0) {
        E.fd = fd;
        E.open = 1;
        bus_reset();
    }
    pthread_mutex_unlock(&E.lock);
    return fd;
}

static int is_emu(int fd) { return E.open && fd == E.fd; }

int __wrap_setsockopt(int fd, int level, int name, const void *val, socklen_t len)
{
    if (is_emu(fd)) return 0;
    return __real_setsockopt(fd, level, name, val, len);
}

int __wrap_ioctl(int fd, unsigned long req, ...)
{
    va_list ap;
    void *arg;
    va_start(ap, req);
    arg = va_arg(ap, void *);
    va_end(ap);
    if (is_emu(fd)) {
        if (req == SIOCGIFINDEX && arg) ((struct ifreq *)arg)->ifr_ifindex = 1;
        if (req == SIOCGIFFLAGS && arg) ((struct ifreq *)arg)->ifr_flags = 0;
        return 0;
    }
    return __real_ioctl(fd, req, arg);
}

int __wrap_bind(int fd, const struct sockaddr *addr, socklen_t len)
{
    if (is_emu(fd)) return 0;
    return __real_bind(fd, addr, len);
}

ssize_t __wrap_send(int fd, const void *buf, size_t len, int flags)
{
    if (!is_emu(fd)) return __real_send(fd, buf, len, flags);
    pthread_mutex_lock(&E.lock);
    on_send((const uint8_t *)buf, (int)len);
    pthread_mutex_unlock(&E.lock);
    return (ssize_t)len;
}

ssize_t __wrap_recv(int fd, void *buf, size_t len, int flags)
{
    ssize_t n = -1;
    if (!is_emu(fd)) return __real_recv(fd, buf, len, flags);
    pthread_mutex_lock(&E.lock);
    if (E.qhead != E.qtail) {
        n = E.qlen[E.qhead];
        if ((size_t)n > len) n = (ssize_t)len;
        memcpy(buf, E.q[E.qhead], (size_t)n);
        E.qhead = (E.qhead + 1) % QLEN;
    }
    pthread_mutex_unlock(&E.lock);
    if (n < 0) errno = EAGAIN;
    return n;
}

int __wrap_close(int fd)
{
    pthread_mutex_lock(&E.lock);
    if (is_emu(fd)) {
        E.open = 0;
        E.fd = -1;
    }
    pthread_mutex_unlock(&E.lock);
    return __real_close(fd);
}
