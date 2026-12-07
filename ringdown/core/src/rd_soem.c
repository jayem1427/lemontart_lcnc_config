/* SPDX-License-Identifier: GPL-3.0-or-later
 * EtherCAT transport on SOEM v2 (ecx_context API).
 *
 * Bring-up order (rd_open):
 *   start():  ecx_init, ecx_config_init (slaves to PREOP), per drive: startup
 *             SDOs, PDO mapping, CSP; ecx_config_map_group (no state change),
 *             ecx_configdc (propagation delays, clock offsets).
 *   -- the cyclic thread starts exchanging process data here --
 *   go_op():  wait until the host loop is phase locked to the reference
 *             clock, activate SYNC0 on each drive, SAFEOP, OP, then switch
 *             the mailboxes to SOEM's cyclic handler.
 *
 * Distributed clocks: the first DC slave is the reference clock. SOEM adds a
 * FRMW datagram to every process-data frame, which copies the reference time
 * to the other slaves; each frame also returns that time (ctx->DCtime). The
 * cyclic thread shifts its own wake-up time to keep the frame at a fixed
 * phase of that clock. The host clock is never written to the slaves while
 * running.
 *
 * Mailbox / SDO concurrency: before OP only the opening thread talks to the
 * mailboxes (direct mode). In OP every CoE slave is registered with
 * ecx_slavembxcyclic(): ecx_SDOread/write then only queue a request, and the
 * mailbox frames themselves are sent and received by ecx_mbxhandler() in the
 * bus's mailbox thread (rd_core.c), which learns that a reply is waiting
 * from the mailbox-status bytes SOEM maps into the process-data frame. One
 * SDO at a time (rd_bus.sdo_mutex).
 *
 * The cyclic thread only ever calls ecx_send_processdata() and
 * ecx_receive_processdata(rx_timeout_us <= 200 us). It never sends a mailbox
 * datagram and never waits for one, so a lost SDO request or reply (2 ms
 * frame timeout per attempt in SOEM, then the repeat-request sequence) costs
 * the caller of rd_sdo_read/write time and nothing else. tests/core/
 * test_emu_bus.py drops mailbox replies on the emulated bus to hold this.
 */
#include "rd_internal.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "soem/soem.h"

#define RD_IOMAP_BYTES (128 * 1024) /* > EC_MAXLRWDATA * EC_MAXIOSEGMENTS: SOEM cannot overrun it */
#define RD_SOEM_TAG "soem v2.0.1"

typedef struct soem_t {
    rd_transport base;
    ecx_contextt *ctx;
    uint8_t *iomap;
    int nic_open;
    int sent;        /* a process-data frame is on the wire */
    int frame_ok;
    int cyclic_mbx;  /* mailboxes in queued mode, moved by the mailbox thread */
    int64_t cycle_ns;
    int rx_timeout_us;
    int state_timeout_us;
    int dc_enable;
} soem_t;

const char *rd_soem_version(void) { return RD_SOEM_TAG; }

/* ---- helpers ----------------------------------------------------------- */
static const char *state_name(int st)
{
    switch (st & 0x0F) {
    case EC_STATE_INIT: return "INIT";
    case EC_STATE_PRE_OP: return "PREOP";
    case EC_STATE_BOOT: return "BOOT";
    case EC_STATE_SAFE_OP: return "SAFEOP";
    case EC_STATE_OPERATIONAL: return "OP";
    default: return "?";
    }
}

/* "slave 1 SAFEOP+ERR (0x001A Synchronization error); ..." for every slave not in `want`. */
static void describe_states(soem_t *T, int want, char *msg, size_t len)
{
    int i;
    size_t n = 0;
    msg[0] = 0;
    (void)ecx_readstate(T->ctx);
    for (i = 1; i <= T->ctx->slavecount && n + 1 < len; i++) {
        ec_slavet *s = &T->ctx->slavelist[i];
        if ((s->state & 0x0F) == want && !(s->state & EC_STATE_ERROR)) continue;
        n += (size_t)snprintf(msg + n, len - n, "%sslave %d %s%s (AL 0x%04X %s)", n ? "; " : "", i - 1,
                              state_name(s->state), (s->state & EC_STATE_ERROR) ? "+ERR" : "", s->ALstatuscode,
                              ec_ALstatuscode2string(s->ALstatuscode));
        if (n >= len) break;
    }
}

static void drain_errors(soem_t *T, int slave1, char *msg, size_t len)
{
    ec_errort e;
    msg[0] = 0;
    while (ecx_poperror(T->ctx, &e)) {
        if (e.Slave != slave1 || msg[0]) continue; /* keep the first one for this slave */
        if (e.Etype == EC_ERR_TYPE_SDO_ERROR)
            snprintf(msg, len, "%s (abort 0x%08X)", ec_sdoerror2string((uint32)e.AbortCode), (unsigned)e.AbortCode);
        else if (e.Etype == EC_ERR_TYPE_PACKET_ERROR)
            snprintf(msg, len, "mailbox packet error %d", (int)e.ErrorCode);
        else if (e.Etype == EC_ERR_TYPE_MBX_ERROR)
            snprintf(msg, len, "mailbox error 0x%04X", (unsigned)e.ErrorCode);
        else
            snprintf(msg, len, "error type %d", (int)e.Etype);
    }
}

/* ---- SDO ---------------------------------------------------------------- */
static int soem_sdo_write(rd_transport *tr, int pos, uint16_t idx, uint8_t sub, const void *data, int size)
{
    soem_t *T = (soem_t *)tr;
    char why[160];
    int wkc;
    if (pos < 0 || pos >= T->ctx->slavecount) {
        rd_set_error("slave %d is not on this bus (%d slaves)", pos, T->ctx->slavecount);
        return RD_ERR_ARG;
    }
    drain_errors(T, 0, why, sizeof why);
    wkc = ecx_SDOwrite(T->ctx, (uint16)(pos + 1), idx, sub, FALSE, size, data, EC_TIMEOUTRXM);
    if (wkc <= 0) {
        drain_errors(T, pos + 1, why, sizeof why);
        rd_set_error("slave %d: SDO write 0x%04X:%02X failed: %s", pos, idx, sub, why[0] ? why : "no answer");
        return RD_ERR_SDO;
    }
    return RD_OK;
}

static int soem_sdo_read(rd_transport *tr, int pos, uint16_t idx, uint8_t sub, void *buf, int *size)
{
    soem_t *T = (soem_t *)tr;
    char why[160];
    int wkc, sz = *size;
    if (pos < 0 || pos >= T->ctx->slavecount) {
        rd_set_error("slave %d is not on this bus (%d slaves)", pos, T->ctx->slavecount);
        return RD_ERR_ARG;
    }
    drain_errors(T, 0, why, sizeof why);
    wkc = ecx_SDOread(T->ctx, (uint16)(pos + 1), idx, sub, FALSE, &sz, buf, EC_TIMEOUTRXM);
    if (wkc <= 0) {
        drain_errors(T, pos + 1, why, sizeof why);
        rd_set_error("slave %d: SDO read 0x%04X:%02X failed: %s", pos, idx, sub, why[0] ? why : "no answer");
        return RD_ERR_SDO;
    }
    if (sz < 0 || sz > *size) {
        rd_set_error("slave %d: SDO read 0x%04X:%02X returned %d bytes, buffer has %d", pos, idx, sub, sz, *size);
        return RD_ERR_SDO;
    }
    *size = sz;
    return RD_OK;
}

/* ---- bring-up ----------------------------------------------------------- */
static int soem_open_nic(soem_t *T, const char *ifname)
{
    if (ecx_init(T->ctx, ifname) <= 0) {
        rd_set_error("could not open network interface '%s' for EtherCAT. On Linux this needs CAP_NET_RAW "
                     "(see docs/PERMISSIONS.md); on Windows it needs Npcap",
                     ifname);
        return RD_ERR_IO;
    }
    T->nic_open = 1;
    return RD_OK;
}

static int soem_start(rd_transport *tr, rd_bus *bus)
{
    soem_t *T = (soem_t *)tr;
    ecx_contextt *ctx = T->ctx;
    char msg[400];
    int i, rc, used;

    if ((rc = soem_open_nic(T, bus->ifname)) != RD_OK) return rc;
    if (ecx_config_init(ctx) <= 0 || ctx->slavecount <= 0) {
        rd_set_error("no EtherCAT slaves found on '%s' (cable, drive power, right network port?)", bus->ifname);
        return RD_ERR_IO;
    }
    tr->n_bus_slaves = ctx->slavecount;
    if (ecx_statecheck(ctx, 0, EC_STATE_PRE_OP, T->state_timeout_us) != EC_STATE_PRE_OP) {
        describe_states(T, EC_STATE_PRE_OP, msg, sizeof msg);
        rd_set_error("not every slave reached PREOP: %s", msg);
        return RD_ERR_IO;
    }
    for (i = 0; i < bus->n_slaves; i++) {
        int pos = bus->slaves[i].position;
        ec_slavet *s;
        if (pos >= ctx->slavecount) {
            rd_set_error("slave %d is configured but the bus has only %d slaves", pos, ctx->slavecount);
            return RD_ERR_ARG;
        }
        s = &ctx->slavelist[pos + 1];
        if (!(s->mbx_proto & ECT_MBXPROT_COE)) {
            rd_set_error("slave %d (%s) has no CoE mailbox: not a CiA402 drive", pos, s->name);
            return RD_ERR_UNSUPPORTED;
        }
        if ((rc = rd_configure_drive(tr, &bus->cfg[i], s->eep_man, s->eep_id)) != RD_OK) return rc;
    }

    /* Map process data but leave the state changes to go_op(). */
    ctx->manualstatechange = 1;
    used = ecx_config_map_group(ctx, T->iomap, 0);
    if (used <= 0 || used > RD_IOMAP_BYTES) {
        rd_set_error("process data mapping failed (%d bytes)", used);
        return RD_ERR_IO;
    }
    for (i = 0; i < bus->n_slaves; i++) {
        rd_slave *rs = &bus->slaves[i];
        ec_slavet *s = &ctx->slavelist[rs->position + 1];
        if ((int)s->Obytes != rs->lay.out_bytes || (int)s->Ibytes != rs->lay.in_bytes || s->Ostartbit != 0 ||
            s->Istartbit != 0 || !s->outputs || !s->inputs) {
            rd_set_error("slave %d did not take the PDO mapping: it reports %u output / %u input bytes, the "
                         "configuration needs %d / %d",
                         rs->position, (unsigned)s->Obytes, (unsigned)s->Ibytes, rs->lay.out_bytes, rs->lay.in_bytes);
            return RD_ERR_IO;
        }
        rs->out = s->outputs;
        rs->in = s->inputs;
        memset(rs->out, 0, (size_t)rs->lay.out_bytes);
    }
    tr->expected_wkc = ctx->grouplist[0].outputsWKC * 2 + ctx->grouplist[0].inputsWKC;

    tr->has_dc = 0;
    if (T->dc_enable) {
        if (ecx_configdc(ctx) && ctx->grouplist[0].hasdc) {
            tr->has_dc = 1;
            for (i = 0; i < bus->n_slaves; i++) {
                if (!ctx->slavelist[bus->slaves[i].position + 1].hasdc) {
                    rd_set_error("slave %d has no distributed clock but DC is enabled", bus->slaves[i].position);
                    return RD_ERR_UNSUPPORTED;
                }
            }
        } else {
            rd_set_error("no slave with a distributed clock found, and DC is enabled (dc_enable = 0 runs free)");
            return RD_ERR_UNSUPPORTED;
        }
    }
    return RD_OK;
}

static int soem_request_state(soem_t *T, int state, const char *name)
{
    ecx_contextt *ctx = T->ctx;
    char msg[400];
    ctx->slavelist[0].state = (uint16)state;
    if (ecx_writestate(ctx, 0) <= 0) {
        rd_set_error("could not request %s (no answer from the bus)", name);
        return RD_ERR_IO;
    }
    if (ecx_statecheck(ctx, 0, (uint16)state, T->state_timeout_us) != state) {
        describe_states(T, state, msg, sizeof msg);
        rd_set_error("not every slave reached %s: %s", name, msg[0] ? msg : "timeout");
        return RD_ERR_IO;
    }
    return RD_OK;
}

static int soem_go_op(rd_transport *tr, rd_bus *bus)
{
    soem_t *T = (soem_t *)tr;
    ecx_contextt *ctx = T->ctx;
    int i, rc;

    if (tr->has_dc) {
        /* Frames (with the reference clock datagram) are already cycling.
         * First get the host loop onto the reference clock, then start SYNC0
         * so the drives see it at a steady phase from the first pulse. */
        if ((rc = rd_wait_dc_lock(bus)) != RD_OK) return rc;
        for (i = 0; i < bus->n_slaves; i++) {
            int pos = bus->slaves[i].position;
            ecx_dcsync0(ctx, (uint16)(pos + 1), TRUE, (uint32)T->cycle_ns, bus->cfg[i].dc_sync0_shift_ns);
        }
        rd_sleep_us(200000); /* SYNC0 starts 100 ms after activation (SOEM SyncDelay) */
    }
    if ((rc = soem_request_state(T, EC_STATE_SAFE_OP, "SAFEOP")) != RD_OK) return rc;
    /* Inputs are valid from SAFEOP: let the command settle on the actual position. */
    rd_sleep_us(100000);
    if ((rc = soem_request_state(T, EC_STATE_OPERATIONAL, "OP")) != RD_OK) return rc;

    /* From here SDOs are queued for the mailbox thread. A slave without a
     * mailbox-status mapping stays in direct mode (the calling thread sends
     * and polls itself), which SOEM also allows next to cyclic process data. */
    rd_mutex_lock(&bus->sdo_mutex);
    for (i = 1; i <= ctx->slavecount; i++)
        if (ctx->slavelist[i].CoEdetails > 0) (void)ecx_slavembxcyclic(ctx, (uint16)i);
    T->cyclic_mbx = 1;
    rd_mutex_unlock(&bus->sdo_mutex);
    return RD_OK;
}

static void soem_leave_op(rd_transport *tr, rd_bus *bus)
{
    soem_t *T = (soem_t *)tr;
    ecx_contextt *ctx = T->ctx;
    int i;
    if (!T->nic_open || ctx->slavecount <= 0) return;
    /* Back to direct mailbox mode, then PREOP while frames still flow so no
     * drive sees its process data stop while in OP. */
    rd_mutex_lock(&bus->sdo_mutex);
    T->cyclic_mbx = 0;
    for (i = 1; i <= ctx->slavecount; i++) ctx->slavelist[i].mbxhandlerstate = ECT_MBXH_NONE;
    rd_mutex_unlock(&bus->sdo_mutex);
    ctx->slavelist[0].state = EC_STATE_SAFE_OP;
    (void)ecx_writestate(ctx, 0);
    (void)ecx_statecheck(ctx, 0, EC_STATE_SAFE_OP, 500000);
    ctx->slavelist[0].state = EC_STATE_PRE_OP;
    (void)ecx_writestate(ctx, 0);
    (void)ecx_statecheck(ctx, 0, EC_STATE_PRE_OP, 1000000);
}

static void soem_destroy(rd_transport *tr)
{
    soem_t *T = (soem_t *)tr;
    if (T->ctx) {
        if (T->nic_open) {
            if (T->ctx->slavecount > 0) {
                int i;
                for (i = 1; i <= T->ctx->slavecount; i++)
                    if (T->ctx->slavelist[i].DCactive) ecx_dcsync0(T->ctx, (uint16)i, FALSE, 0, 0);
                T->ctx->slavelist[0].state = EC_STATE_INIT;
                (void)ecx_writestate(T->ctx, 0);
                (void)ecx_statecheck(T->ctx, 0, EC_STATE_INIT, 500000);
            }
            ecx_close(T->ctx);
        }
        free(T->ctx);
    }
    free(T->iomap);
    free(T);
}

static void soem_diagnose(rd_transport *tr, char *msg, size_t len)
{
    soem_t *T = (soem_t *)tr;
    describe_states(T, EC_STATE_OPERATIONAL, msg, len);
}

/* ---- cyclic ------------------------------------------------------------- */
static int soem_rx(rd_transport *tr, int *wkc)
{
    soem_t *T = (soem_t *)tr;
    int w;
    if (!T->sent) return 0;
    w = ecx_receive_processdata(T->ctx, T->rx_timeout_us);
    T->frame_ok = (w > EC_NOFRAME);
    *wkc = w;
    return T->frame_ok;
}

static void soem_tx(rd_transport *tr)
{
    soem_t *T = (soem_t *)tr;
    T->sent = ecx_send_processdata(T->ctx) > 0;
}

static int soem_dc_time(rd_transport *tr, int64_t *t)
{
    soem_t *T = (soem_t *)tr;
    if (!T->frame_ok) return 0;
    *t = (int64_t)T->ctx->DCtime;
    return *t != 0;
}

static void soem_service(rd_transport *tr)
{
    soem_t *T = (soem_t *)tr;
    /* Mailbox thread only. Each unit of work is one datagram that is sent
     * and waited for (EC_TIMEOUTRET when it gets lost). */
    if (T->cyclic_mbx) (void)ecx_mbxhandler(T->ctx, 0, 4);
}

static const rd_transport_ops g_soem_ops = {
    soem_destroy, soem_start, soem_go_op,   soem_leave_op, soem_sdo_read, soem_sdo_write, soem_diagnose,
    soem_rx,      soem_tx,    soem_dc_time, soem_service,  NULL,
};

static soem_t *soem_alloc(const rd_open_options *opt)
{
    soem_t *T = (soem_t *)calloc(1, sizeof *T);
    if (!T) return NULL;
    T->ctx = (ecx_contextt *)calloc(1, sizeof *T->ctx);
    T->iomap = (uint8_t *)calloc(1, RD_IOMAP_BYTES);
    if (!T->ctx || !T->iomap) {
        free(T->ctx);
        free(T->iomap);
        free(T);
        return NULL;
    }
    T->base.ops = &g_soem_ops;
    T->cycle_ns = (int64_t)opt->cycle_us * 1000;
    T->rx_timeout_us = opt->cycle_us / 5;
    if (T->rx_timeout_us > 200) T->rx_timeout_us = 200;
    if (T->rx_timeout_us < 20) T->rx_timeout_us = 20;
    T->state_timeout_us = opt->state_timeout_ms * 1000;
    T->dc_enable = opt->dc_enable;
    return T;
}

rd_transport *rd_soem_create(const char *ifname, const rd_open_options *opt)
{
    soem_t *T = soem_alloc(opt);
    (void)ifname;
    if (!T) {
        rd_set_error("out of memory");
        return NULL;
    }
    return &T->base;
}

/* ---- scan / adapters ----------------------------------------------------- */
int rd_soem_scan(const char *ifname, rd_slave_info *out, int max)
{
    rd_open_options o;
    soem_t *T;
    int i, n;
    rd_default_options(&o);
    T = soem_alloc(&o);
    if (!T) {
        rd_set_error("out of memory");
        return RD_ERR_NOMEM;
    }
    if (soem_open_nic(T, ifname) != RD_OK) {
        soem_destroy(&T->base);
        return RD_ERR_IO;
    }
    if (ecx_config_init(T->ctx) <= 0 || T->ctx->slavecount <= 0) {
        T->ctx->slavecount = 0;
        soem_destroy(&T->base);
        return 0; /* an empty bus is not an error for a scan */
    }
    (void)ecx_statecheck(T->ctx, 0, EC_STATE_PRE_OP, 2000000);
    (void)ecx_readstate(T->ctx);
    n = T->ctx->slavecount;
    for (i = 0; i < n && i < max; i++) {
        const ec_slavet *s = &T->ctx->slavelist[i + 1];
        memset(&out[i], 0, sizeof out[i]);
        out[i].position = i;
        out[i].vendor_id = s->eep_man;
        out[i].product_code = s->eep_id;
        out[i].revision = s->eep_rev;
        out[i].serial = s->eep_ser;
        out[i].has_dc = s->hasdc ? 1 : 0;
        out[i].al_state = s->state;
        snprintf(out[i].name, sizeof out[i].name, "%s", s->name);
    }
    soem_destroy(&T->base); /* back to INIT, closes the socket */
    return n < max ? n : max;
}

int rd_soem_list(rd_interface_info *out, int max)
{
    ec_adaptert *head = ec_find_adapters(), *a;
    int n = 0;
    for (a = head; a && n < max; a = a->next) {
        if (strcmp(a->name, "lo") == 0) continue;
        memset(&out[n], 0, sizeof out[n]);
        snprintf(out[n].name, sizeof out[n].name, "%s", a->name);
        snprintf(out[n].description, sizeof out[n].description, "%s", a->desc);
#if defined(__linux__)
        {
            char path[200];
            FILE *f;
            snprintf(path, sizeof path, "/sys/class/net/%s/address", a->name);
            f = fopen(path, "r");
            if (f) {
                if (fgets(out[n].mac, sizeof out[n].mac, f)) out[n].mac[strcspn(out[n].mac, "\r\n")] = 0;
                else out[n].mac[0] = 0;
                fclose(f);
            }
        }
#endif
        n++;
    }
    ec_free_adapters(head);
    return n;
}
