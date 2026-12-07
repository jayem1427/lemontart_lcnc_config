/* SPDX-License-Identifier: GPL-3.0-or-later
 * Public API: everything here runs in non-real-time caller threads. */
#include "rd_internal.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---- library info ------------------------------------------------------ */
const char *rd_version(void)
{
#if defined(RD_WITH_SOEM)
    static char v[96];
    snprintf(v, sizeof v, "ringdown_rt %s (%s)", RD_VERSION_STRING, rd_soem_version());
    return v;
#else
    return "ringdown_rt " RD_VERSION_STRING " (simulator only)";
#endif
}

int rd_abi_version(void) { return RD_ABI_VERSION; }

int rd_has_ethercat(void)
{
#if defined(RD_WITH_SOEM)
    return 1;
#else
    return 0;
#endif
}

const char *rd_last_error(void) { return rd_get_error(); }

int rd_sizeof(int which)
{
    switch (which) {
    case 0: return (int)sizeof(rd_slave_config);
    case 1: return (int)sizeof(rd_open_options);
    case 2: return (int)sizeof(rd_bus_snapshot);
    case 3: return (int)sizeof(rd_axis_snapshot);
    case 4: return (int)sizeof(rd_play_status);
    case 5: return (int)sizeof(rd_interface_info);
    case 6: return (int)sizeof(rd_slave_info);
    case 7: return (int)sizeof(rd_startup_sdo);
    case 8: return (int)sizeof(rd_limit_input);
    default: return -1;
    }
}

/* ---- one master per interface in this process -------------------------- */
#define RD_MAX_OPEN 8
static rd_atomic64 g_reg_lock;
static char g_open[RD_MAX_OPEN][RD_NAME_LEN];

static void reg_lock(void)
{
    while (rd_atomic_add(&g_reg_lock, 1) != 1) {
        rd_atomic_add(&g_reg_lock, -1);
        rd_sleep_us(200);
    }
}
static void reg_unlock(void) { rd_atomic_add(&g_reg_lock, -1); }

static int reg_claim(const char *ifname)
{
    int i, free_slot = -1, rc = RD_OK;
    if (strncmp(ifname, "sim://", 6) == 0) return RD_OK; /* any number of simulators */
    reg_lock();
    for (i = 0; i < RD_MAX_OPEN; i++) {
        if (g_open[i][0] == 0) {
            if (free_slot < 0) free_slot = i;
        } else if (strcmp(g_open[i], ifname) == 0) {
            rc = RD_ERR_STATE;
        }
    }
    if (rc == RD_OK) {
        if (free_slot < 0) rc = RD_ERR_STATE;
        else snprintf(g_open[free_slot], RD_NAME_LEN, "%s", ifname);
    }
    reg_unlock();
    if (rc != RD_OK) rd_set_error("interface %s is already open in this process", ifname);
    return rc;
}

static void reg_release(const char *ifname)
{
    int i;
    reg_lock();
    for (i = 0; i < RD_MAX_OPEN; i++)
        if (strcmp(g_open[i], ifname) == 0) g_open[i][0] = 0;
    reg_unlock();
}

/* ---- discovery --------------------------------------------------------- */
int rd_list_interfaces(rd_interface_info *out, int max)
{
    int n = 0;
    if (!out || max <= 0) return 0;
#if defined(RD_WITH_SOEM)
    n = rd_soem_list(out, max);
    if (n < 0) n = 0;
#endif
    if (n < max) {
        memset(&out[n], 0, sizeof out[n]);
        snprintf(out[n].name, sizeof out[n].name, "sim://a6x4");
        snprintf(out[n].description, sizeof out[n].description, "Simulator: 4 A6-EC drives (no hardware)");
        out[n].is_sim = 1;
        n++;
    }
    if (n < max) {
        memset(&out[n], 0, sizeof out[n]);
        snprintf(out[n].name, sizeof out[n].name, "sim://a6x1");
        snprintf(out[n].description, sizeof out[n].description, "Simulator: 1 A6-EC drive (no hardware)");
        out[n].is_sim = 1;
        n++;
    }
    return n;
}

int rd_master_conflict(const char *ifname, char *msg, int len)
{
    char local[1000];
    int found = rd_find_master_conflict(ifname, local, sizeof local);
    if (msg && len > 0) snprintf(msg, (size_t)len, "%s", found ? local : "");
    return found;
}

/* One master per network card. A frame from a second master on a bus that
 * LinuxCNC is running would be a command to live drives, so this is checked
 * before the adapter is opened at all. */
static int refuse_other_master(const char *ifname)
{
    char msg[1000];
    if (!rd_find_master_conflict(ifname, msg, sizeof msg)) return 0;
    rd_set_error("%s", msg);
    return 1;
}

int rd_scan(const char *ifname, rd_slave_info *out, int max)
{
    int rc;
    if (!ifname || !out || max <= 0) {
        rd_set_error("rd_scan: bad arguments");
        return RD_ERR_ARG;
    }
    if (strncmp(ifname, "sim://", 6) == 0) return rd_sim_scan(ifname, out, max);
#if defined(RD_WITH_SOEM)
    if (refuse_other_master(ifname)) return RD_ERR_REFUSED;
    if ((rc = reg_claim(ifname)) != RD_OK) return rc;
    rc = rd_soem_scan(ifname, out, max);
    reg_release(ifname);
    return rc;
#else
    (void)rc;
    rd_set_error("this build has no EtherCAT support (simulator only)");
    return RD_ERR_UNSUPPORTED;
#endif
}

/* ---- options ----------------------------------------------------------- */
void rd_default_options(rd_open_options *opt)
{
    if (!opt) return;
    memset(opt, 0, sizeof *opt);
    opt->struct_size = (uint32_t)sizeof *opt;
    opt->cycle_us = 1000;
    opt->rt_priority = 80;
    opt->cpu_affinity = -1;
    opt->lock_memory = 1;
    opt->heartbeat_timeout_ms = 500;
    opt->wkc_error_limit = 3;
    opt->limit_debounce_cycles = 0; /* from limit_debounce_us */
    opt->limit_debounce_us = 5000;
    opt->no_enable = 0;
    opt->ferr_delay_cycles = 2;
    opt->dc_enable = 1;
    opt->dc_lock_window_ns = 100000;
    opt->dc_lock_timeout_ms = 5000;
    opt->state_timeout_ms = 10000;
    opt->sim_fast = 0;
}

static int fix_options(rd_open_options *o, const rd_open_options *in)
{
    rd_default_options(o);
    if (in) {
        if (in->struct_size != sizeof *in) {
            rd_set_error("rd_open_options.struct_size is %u, this library expects %u (ABI mismatch)",
                         in->struct_size, (unsigned)sizeof *in);
            return RD_ERR_ARG;
        }
        *o = *in;
        if (o->heartbeat_timeout_ms <= 0) o->heartbeat_timeout_ms = 500;
        if (o->wkc_error_limit <= 0) o->wkc_error_limit = 3;
        if (o->limit_debounce_us <= 0) o->limit_debounce_us = 5000;
        if (o->ferr_delay_cycles < 0) o->ferr_delay_cycles = 2;
        if (o->ferr_delay_cycles > RD_CMD_HIST) o->ferr_delay_cycles = RD_CMD_HIST;
        if (o->dc_lock_window_ns <= 0) o->dc_lock_window_ns = 100000;
        if (o->dc_lock_timeout_ms <= 0) o->dc_lock_timeout_ms = 5000;
        if (o->state_timeout_ms <= 0) o->state_timeout_ms = 10000;
    }
    if (o->cycle_us < 250 || o->cycle_us > 20000) {
        rd_set_error("cycle_us must be 250..20000 (got %d)", o->cycle_us);
        return RD_ERR_ARG;
    }
    if (o->limit_debounce_cycles <= 0) {
        /* About 5 ms by default: long enough to ignore the spikes a servo
         * drive's PWM puts on a switch wire, short next to a stop ramp. */
        o->limit_debounce_cycles = (o->limit_debounce_us + o->cycle_us - 1) / o->cycle_us;
        if (o->limit_debounce_cycles < 2) o->limit_debounce_cycles = 2;
    }
    if (o->limit_debounce_cycles > 10000) o->limit_debounce_cycles = 10000;
    if (o->rt_priority < 0 || o->rt_priority > 99) {
        rd_set_error("rt_priority must be 0..99");
        return RD_ERR_ARG;
    }
    return RD_OK;
}

/* ---- command channel --------------------------------------------------- */
/* Caller holds api_mutex. */
static int send_cmd(rd_bus *b, rd_cmd *c)
{
    int64_t seq, deadline;
    if (!rd_atomic_load(&b->thread_alive)) {
        rd_set_error("the cyclic thread is not running");
        return RD_ERR_STATE;
    }
    b->cmd = *c;
    seq = rd_atomic_load(&b->cmd_seq) + 1;
    rd_atomic_store(&b->cmd_seq, seq);
    deadline = rd_now_ns() + 2000000000LL;
    while (rd_atomic_load(&b->ack_seq) != seq) {
        if (rd_now_ns() > deadline || !rd_atomic_load(&b->thread_alive)) {
            /* The slot stays owned by the RT thread until it acks. Wait it out
             * so the next command cannot overwrite a half-read one. */
            while (rd_atomic_load(&b->thread_alive) && rd_atomic_load(&b->ack_seq) != seq) rd_sleep_us(1000);
            if (rd_atomic_load(&b->ack_seq) == seq) break;
            rd_set_error("the cyclic thread did not answer");
            return RD_ERR_TIMEOUT;
        }
        rd_sleep_us(100);
    }
    *c = b->cmd;
    if (c->result != RD_OK) rd_set_error("%s", c->err[0] ? c->err : "refused");
    return c->result;
}

static int slave_index(rd_bus *b, int position)
{
    if (!b) {
        rd_set_error("bus is not open");
        return -1;
    }
    if (position < 0 || position >= 256 || b->pos_to_idx[position] < 0) {
        rd_set_error("slave %d is not configured on this bus", position);
        return -1;
    }
    return b->pos_to_idx[position];
}

static int simple_cmd(rd_bus *b, rd_cmd *c)
{
    int rc;
    rd_mutex_lock(&b->api_mutex);
    rc = send_cmd(b, c);
    rd_mutex_unlock(&b->api_mutex);
    return rc;
}

int rd_bus_cmd(rd_bus *bus, struct rd_cmd *cmd) { return simple_cmd(bus, cmd); }

int rd_wait_dc_lock(rd_bus *bus)
{
    int64_t deadline = rd_now_ns() + (int64_t)bus->opt.dc_lock_timeout_ms * 1000000LL;
    int good = 0;
    while (good < 200) { /* 200 ms inside the window */
        if (rd_atomic_load(&bus->dc_samples) > 50 && rd_atomic_load(&bus->dc_err_ns) < bus->opt.dc_lock_window_ns) good++;
        else good = 0;
        if (rd_now_ns() > deadline) {
            rd_set_error("the cyclic loop did not lock to the reference clock in %d ms (phase error %lld ns, "
                         "window %d ns). Not going to OP",
                         bus->opt.dc_lock_timeout_ms, (long long)rd_atomic_load(&bus->dc_err_ns),
                         bus->opt.dc_lock_window_ns);
            return RD_ERR_TIMEOUT;
        }
        rd_sleep_us(1000);
    }
    return RD_OK;
}

/* ---- open / close ------------------------------------------------------ */
static void free_play(rd_playrec *p)
{
    if (p) {
        free(p->block);
        free(p);
    }
}

static void bus_free(rd_bus *b)
{
    int i;
    if (!b) return;
    for (i = 0; i < RD_MAX_PLAYS; i++) free_play(b->plays[i]);
    if (b->tr) b->tr->ops->destroy(b->tr);
    rd_pm_qos_release(b->pm_qos);
    rd_mutex_destroy(&b->api_mutex);
    rd_mutex_destroy(&b->sdo_mutex);
    rd_mutex_destroy(&b->snap_mutex);
    free(b);
}

/* ---- mailbox thread ---------------------------------------------------- */
/* SDO traffic needs its own datagrams, and each one is a send-and-wait that
 * can take a whole frame timeout (2 ms in SOEM) when the reply is lost. That
 * must never happen inside the cyclic thread: at a 1 ms cycle one lost
 * mailbox frame would make the drives miss two position targets. So the
 * mailbox handler runs here, at normal priority, once per cycle time. SOEM's
 * port is built for this (per-frame-index receive buffers, priority
 * inheritance mutexes held only around a non-blocking recv). */
static void mbx_thread_fn(void *arg)
{
    rd_bus *b = (rd_bus *)arg;
    int64_t period_us = b->cycle_ns / 1000;
    if (period_us < 500) period_us = 500;
    if (period_us > 2000) period_us = 2000;
    while (!rd_atomic_load(&b->mbx_stop)) {
        int64_t t0 = rd_now_ns(), dt;
        b->tr->ops->service(b->tr);
        dt = rd_now_ns() - t0;
        if (dt > rd_atomic_load(&b->mbx_max_ns)) rd_atomic_store(&b->mbx_max_ns, dt);
        rd_atomic_add(&b->mbx_cycles, 1);
        rd_sleep_us(period_us);
    }
}

static int start_mbx_thread(rd_bus *b)
{
    if (!b->tr->ops->service || b->tr->sdo_in_rt) return RD_OK;
    rd_atomic_store(&b->mbx_stop, 0);
    if (rd_thread_start(&b->mbx_thread, mbx_thread_fn, b) != 0) {
        rd_set_error("could not start the mailbox thread");
        return RD_ERR_STATE;
    }
    b->mbx_started = 1;
    return RD_OK;
}

static void stop_mbx_thread(rd_bus *b)
{
    if (b->mbx_started) {
        rd_atomic_store(&b->mbx_stop, 1);
        rd_thread_join(&b->mbx_thread);
        b->mbx_started = 0;
    }
}

/* Resolves which drive's DI word a limit input reads. Returns the internal
 * slave index or -1 (error set). */
static int limit_source(rd_bus *b, int idx, const rd_limit_input *in, int k)
{
    int src = idx, own = b->slaves[idx].position;
    if (in->bit > 31 || in->side > RD_SIDE_BOTH) {
        rd_set_error("slave %d: bad limit input %d", own, k);
        return -1;
    }
    if (in->source != 0) {
        int pos = (int)in->source - 1;
        src = b->pos_to_idx[pos];
        if (src < 0) {
            rd_set_error("slave %d: limit input %d is wired to slave %d, which is not configured on this bus. "
                         "Add that drive to the setup so the core can read its inputs",
                         own, k, pos);
            return -1;
        }
    }
    if (b->slaves[src].lay.di < 0) {
        rd_set_error("slave %d: limit input %d needs the digital_inputs object of slave %d in its TxPDO", own, k,
                     b->slaves[src].position);
        return -1;
    }
    if ((int)in->bit >= b->slaves[src].lay.di_bytes * 8) {
        rd_set_error("slave %d: limit input bit %d is outside the %d-bit digital_inputs word of slave %d", own,
                     (int)in->bit, b->slaves[src].lay.di_bytes * 8, b->slaves[src].position);
        return -1;
    }
    return src;
}

static void stop_thread(rd_bus *b)
{
    if (b->thread_started) {
        rd_atomic_store(&b->thread_stop, 1);
        rd_thread_join(&b->thread);
        b->thread_started = 0;
    }
}

rd_bus *rd_open(const char *ifname, const rd_slave_config *slaves, int n_slaves, const rd_open_options *opt)
{
    rd_bus *b;
    rd_open_options o;
    int i, j, rc, is_sim;
    int64_t deadline;

    if (!ifname || !ifname[0] || !slaves || n_slaves < 1 || n_slaves > RD_MAX_SLAVES) {
        rd_set_error("rd_open: needs an interface name and 1..%d slave configs", RD_MAX_SLAVES);
        return NULL;
    }
    if (strlen(ifname) >= RD_NAME_LEN) {
        rd_set_error("interface name too long");
        return NULL;
    }
    if (fix_options(&o, opt) != RD_OK) return NULL;
    is_sim = strncmp(ifname, "sim://", 6) == 0;
    if (is_sim && rd_sim_url_flag(ifname, "fast", 0)) o.sim_fast = 1;
#if !defined(RD_WITH_SOEM)
    if (!is_sim) {
        rd_set_error("this build has no EtherCAT support (simulator only)");
        return NULL;
    }
#endif
    for (i = 0; i < n_slaves; i++) {
        if (slaves[i].position < 0 || slaves[i].position >= 256) {
            rd_set_error("slave position %d out of range", slaves[i].position);
            return NULL;
        }
        for (j = 0; j < i; j++) {
            if (slaves[j].position == slaves[i].position) {
                rd_set_error("slave position %d configured twice", slaves[i].position);
                return NULL;
            }
        }
        if (slaves[i].n_limit_inputs < 0 || slaves[i].n_limit_inputs > RD_MAX_LIMIT_INPUTS ||
            slaves[i].n_startup_sdos < 0 || (slaves[i].n_startup_sdos > 0 && !slaves[i].startup_sdos)) {
            rd_set_error("slave %d: bad limit input or startup SDO count", slaves[i].position);
            return NULL;
        }
        for (j = 0; j < slaves[i].n_limit_inputs; j++) {
            const rd_limit_input *li = &slaves[i].limit_inputs[j];
            if (li->bit > 31 || li->side > RD_SIDE_BOTH) {
                rd_set_error("slave %d: bad limit input %d", slaves[i].position, j);
                return NULL;
            }
        }
        if (slaves[i].max_step_counts < 0 || slaves[i].ferr_trip_counts < 0 || slaves[i].stop_decel_counts_s2 < 0 ||
            (slaves[i].has_soft_min && slaves[i].has_soft_max &&
             !(slaves[i].soft_min_counts <= slaves[i].soft_max_counts))) {
            rd_set_error("slave %d: bad limits", slaves[i].position);
            return NULL;
        }
    }
    if (!is_sim && refuse_other_master(ifname)) return NULL;
    if (reg_claim(ifname) != RD_OK) return NULL;

    b = (rd_bus *)calloc(1, sizeof *b);
    if (!b) {
        reg_release(ifname);
        rd_set_error("out of memory");
        return NULL;
    }
    b->opt = o;
    b->pm_qos = -1;
    b->cycle_ns = (int64_t)o.cycle_us * 1000;
    b->n_slaves = n_slaves;
    b->next_play_id = 1;
    snprintf(b->ifname, sizeof b->ifname, "%s", ifname);
    for (i = 0; i < 256; i++) b->pos_to_idx[i] = -1;
    if (rd_mutex_init(&b->api_mutex) || rd_mutex_init(&b->sdo_mutex) || rd_mutex_init(&b->snap_mutex)) {
        /* cannot safely destroy a half-initialised set: leak the small struct */
        reg_release(ifname);
        rd_set_error("could not create mutexes");
        return NULL;
    }
    for (i = 0; i < n_slaves; i++) {
        rd_slave *s = &b->slaves[i];
        double cyc_s = (double)b->cycle_ns * 1e-9;
        b->cfg[i] = slaves[i];
        b->pos_to_idx[slaves[i].position] = i;
        s->position = slaves[i].position;
        if (rd_layout_build(&slaves[i], &s->lay) != RD_OK) goto fail;
        s->n_lim = slaves[i].n_limit_inputs;
        for (j = 0; j < s->n_lim; j++) {
            s->lim[j] = slaves[i].limit_inputs[j];
            s->lim_src[j] = i;
        }
        s->has_min = slaves[i].has_soft_min != 0;
        s->has_max = slaves[i].has_soft_max != 0;
        s->soft_min = slaves[i].soft_min_counts;
        s->soft_max = slaves[i].soft_max_counts;
        s->max_step = slaves[i].max_step_counts;
        s->ferr_trip = slaves[i].ferr_trip_counts;
        s->stop_decel = slaves[i].stop_decel_counts_s2 * cyc_s * cyc_s;
        s->mode_disp = -128;
        s->tracking = 1;
        b->shadow[i].has_min = s->has_min;
        b->shadow[i].has_max = s->has_max;
        b->shadow[i].soft_min = s->soft_min;
        b->shadow[i].soft_max = s->soft_max;
        b->shadow[i].max_step = s->max_step;
    }

    /* Limit inputs may sit on another drive: every layout is known now. */
    for (i = 0; i < n_slaves; i++) {
        for (j = 0; j < b->slaves[i].n_lim; j++) {
            int src = limit_source(b, i, &b->slaves[i].lim[j], j);
            if (src < 0) goto fail;
            b->slaves[i].lim_src[j] = src;
        }
    }

    if (is_sim) {
        b->tr = rd_sim_create(ifname, &o);
    } else {
#if defined(RD_WITH_SOEM)
        b->tr = rd_soem_create(ifname, &o);
#endif
    }
    if (!b->tr) goto fail;

    /* PREOP: startup SDOs, PDO mapping, CSP, process image. */
    if ((rc = b->tr->ops->start(b->tr, b)) != RD_OK) goto fail;
    for (i = 0; i < n_slaves; i++) {
        b->cfg[i].startup_sdos = NULL; /* caller's memory: not kept */
        b->cfg[i].n_startup_sdos = 0;
        if (!b->slaves[i].out || !b->slaves[i].in) {
            rd_set_error("internal: no process image for slave %d", b->slaves[i].position);
            goto fail;
        }
    }

    if (o.lock_memory) b->memory_locked = rd_lock_memory(b->rt_note, sizeof b->rt_note);
    b->pm_qos = rd_pm_qos_request();
    rd_atomic_store(&b->last_hb_ns, rd_now_ns());
    if (rd_thread_start(&b->thread, rd_rt_thread, b) != 0) {
        rd_set_error("could not start the cyclic thread");
        goto fail;
    }
    b->thread_started = 1;
    deadline = rd_now_ns() + 2000000000LL;
    while (!rd_atomic_load(&b->thread_alive) && rd_now_ns() < deadline) rd_sleep_us(200);

    /* DC lock, SAFEOP, OP: with process data already running. */
    if ((rc = b->tr->ops->go_op(b->tr, b)) != RD_OK) goto fail;
    /* From OP on, SDOs are queued and the mailbox thread moves them. */
    if ((rc = start_mbx_thread(b)) != RD_OK) goto fail;

    /* A few clean cycles so the command already equals the actual position. */
    deadline = rd_now_ns() + 2000000000LL;
    while (rd_atomic_load(&b->good_cycles) < 20) {
        if (rd_now_ns() > deadline) {
            rd_set_error("process data did not start flowing after reaching OP");
            goto fail;
        }
        rd_sleep_us(500);
    }
    rd_atomic_store(&b->last_hb_ns, rd_now_ns());
    rd_atomic_store(&b->in_op, 1);
    rd_sleep_us((int64_t)o.cycle_us * 3);
    return b;

fail:
    stop_mbx_thread(b);
    if (b->thread_started) {
        if (b->tr) b->tr->ops->leave_op(b->tr, b);
        stop_thread(b);
    }
    bus_free(b);
    reg_release(ifname);
    return NULL;
}

void rd_close(rd_bus *b)
{
    rd_cmd c;
    rd_bus_snapshot *snap;
    int64_t deadline;
    int i, busy;
    char ifname[RD_NAME_LEN];
    if (!b) return;
    snap = (rd_bus_snapshot *)malloc(sizeof *snap);
    if (rd_atomic_load(&b->thread_alive)) {
        /* 1. controlled stop of anything moving */
        memset(&c, 0, sizeof c);
        c.type = RD_CMD_STOP_ALL;
        snprintf(c.text, sizeof c.text, "close");
        (void)simple_cmd(b, &c);
        deadline = rd_now_ns() + 10000000000LL;
        do {
            busy = 0;
            if (snap && rd_snapshot(b, snap) == RD_OK) {
                for (i = 0; i < snap->n_axes; i++) busy |= snap->axes[i].busy;
                busy |= snap->play_active;
            }
            if (busy) rd_sleep_us(2000);
        } while (busy && rd_now_ns() < deadline);
        /* 2. drives off, and wait until they say so */
        for (i = 0; i < b->n_slaves; i++) {
            memset(&c, 0, sizeof c);
            c.type = RD_CMD_DISABLE;
            c.slave = i;
            (void)simple_cmd(b, &c);
        }
        deadline = rd_now_ns() + 3000000000LL;
        do {
            busy = 0;
            if (snap && rd_snapshot(b, snap) == RD_OK)
                for (i = 0; i < snap->n_axes; i++) busy |= (snap->axes[i].statusword & 0x6F) == 0x27;
            if (busy) rd_sleep_us(2000);
        } while (busy && rd_now_ns() < deadline);
        /* 3. leave OP while frames still flow, then stop the thread */
        rd_atomic_store(&b->in_op, 0);
        stop_mbx_thread(b); /* leave_op switches the mailboxes back to direct mode */
        b->tr->ops->leave_op(b->tr, b);
    }
    free(snap);
    stop_mbx_thread(b);
    stop_thread(b);
    snprintf(ifname, sizeof ifname, "%s", b->ifname);
    bus_free(b);
    reg_release(ifname);
}

/* ---- snapshot / heartbeat ---------------------------------------------- */
int rd_snapshot(rd_bus *b, rd_bus_snapshot *out)
{
    if (!b || !out) {
        rd_set_error("rd_snapshot: bad arguments");
        return RD_ERR_ARG;
    }
    if (rd_atomic_load(&b->diag_request)) {
        char msg[RD_REASON_LEN];
        msg[0] = 0;
        rd_atomic_store(&b->diag_request, 0);
        if (b->tr->ops->diagnose) {
            rd_mutex_lock(&b->sdo_mutex);
            b->tr->ops->diagnose(b->tr, msg, sizeof msg);
            rd_mutex_unlock(&b->sdo_mutex);
        }
        rd_mutex_lock(&b->snap_mutex);
        memcpy(b->diag, msg, sizeof b->diag);
        rd_mutex_unlock(&b->snap_mutex);
    }
    rd_mutex_lock(&b->snap_mutex);
    *out = b->snap;
    out->mbx_cycles = rd_atomic_load(&b->mbx_cycles);
    out->mbx_us_max = (double)rd_atomic_load(&b->mbx_max_ns) / 1000.0;
    if (out->stop_latched && out->stop_code == RD_STOP_COMMS && b->diag[0]) {
        size_t n = strlen(out->stop_reason);
        snprintf(out->stop_reason + n, sizeof out->stop_reason - n, ": %s", b->diag);
    }
    rd_mutex_unlock(&b->snap_mutex);
    if (!rd_atomic_load(&b->thread_alive)) out->open = 0;
    return RD_OK;
}

int rd_heartbeat(rd_bus *b)
{
    if (!b) return RD_ERR_ARG;
    rd_atomic_store(&b->last_hb_ns, rd_now_ns());
    return RD_OK;
}

/* ---- SDO --------------------------------------------------------------- */
int rd_sdo_read(rd_bus *b, int slave, uint16_t index, uint8_t sub, void *buf, int *size)
{
    int rc;
    if (!b || !buf || !size || *size <= 0) {
        rd_set_error("rd_sdo_read: bad arguments");
        return RD_ERR_ARG;
    }
    if (slave < 0 || slave >= b->tr->n_bus_slaves) {
        rd_set_error("slave %d is not on this bus (%d slaves)", slave, b->tr->n_bus_slaves);
        return RD_ERR_ARG;
    }
    if (b->tr->sdo_in_rt) {
        rd_cmd c;
        memset(&c, 0, sizeof c);
        c.type = RD_CMD_TRANSPORT;
        c.i[0] = RD_SIM_SDO_READ;
        c.slave = slave;
        c.i[1] = index;
        c.i[2] = sub;
        c.size = *size > (int)sizeof c.data ? (int)sizeof c.data : *size;
        rc = simple_cmd(b, &c);
        if (rc == RD_OK) {
            memcpy(buf, c.data, (size_t)c.size);
            *size = c.size;
        }
        return rc;
    }
    rd_mutex_lock(&b->sdo_mutex);
    rc = b->tr->ops->sdo_read(b->tr, slave, index, sub, buf, size);
    rd_mutex_unlock(&b->sdo_mutex);
    return rc;
}

int rd_sdo_write(rd_bus *b, int slave, uint16_t index, uint8_t sub, const void *data, int size)
{
    int rc;
    if (!b || !data || size <= 0) {
        rd_set_error("rd_sdo_write: bad arguments");
        return RD_ERR_ARG;
    }
    if (slave < 0 || slave >= b->tr->n_bus_slaves) {
        rd_set_error("slave %d is not on this bus (%d slaves)", slave, b->tr->n_bus_slaves);
        return RD_ERR_ARG;
    }
    if (b->tr->sdo_in_rt) {
        rd_cmd c;
        if (size > (int)sizeof c.data) {
            rd_set_error("SDO write of %d bytes is too large", size);
            return RD_ERR_ARG;
        }
        memset(&c, 0, sizeof c);
        c.type = RD_CMD_TRANSPORT;
        c.i[0] = RD_SIM_SDO_WRITE;
        c.slave = slave;
        c.i[1] = index;
        c.i[2] = sub;
        c.size = size;
        memcpy(c.data, data, (size_t)size);
        return simple_cmd(b, &c);
    }
    rd_mutex_lock(&b->sdo_mutex);
    rc = b->tr->ops->sdo_write(b->tr, slave, index, sub, data, size);
    rd_mutex_unlock(&b->sdo_mutex);
    return rc;
}

/* ---- drive state ------------------------------------------------------- */
static int axis_of(const rd_bus_snapshot *s, int idx, rd_axis_snapshot *a)
{
    if (idx < 0 || idx >= s->n_axes) return 0;
    *a = s->axes[idx];
    return 1;
}

int rd_enable(rd_bus *b, int slave, int timeout_ms)
{
    rd_cmd c;
    rd_bus_snapshot *snap;
    rd_axis_snapshot a;
    int idx = slave_index(b, slave), rc;
    int64_t deadline;
    if (idx < 0) return RD_ERR_ARG;
    if (timeout_ms <= 0) timeout_ms = 5000;
    snap = (rd_bus_snapshot *)malloc(sizeof *snap);
    if (!snap) {
        rd_set_error("out of memory");
        return RD_ERR_NOMEM;
    }
    rd_heartbeat(b);
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_ENABLE;
    c.slave = idx;
    rc = simple_cmd(b, &c);
    if (rc != RD_OK) {
        free(snap);
        return rc;
    }
    memset(&a, 0, sizeof a);
    deadline = rd_now_ns() + (int64_t)timeout_ms * 1000000LL;
    for (;;) {
        rd_heartbeat(b); /* the caller is alive and waiting right here */
        rd_sleep_us(1000);
        if (rd_snapshot(b, snap) != RD_OK || !axis_of(snap, idx, &a)) {
            rc = RD_ERR_STATE;
            break;
        }
        if (a.enabled) {
            rc = RD_OK;
            break;
        }
        if (a.fault) {
            rd_set_error("slave %d went into fault while enabling (statusword 0x%04X)", slave, a.statusword);
            rc = RD_ERR_FAULT;
            break;
        }
        if (snap->stop_latched) {
            rd_set_error("stopped while enabling slave %d: %s", slave, snap->stop_reason);
            rc = RD_ERR_STOPPED;
            break;
        }
        if (rd_now_ns() > deadline) {
            rd_set_error("slave %d did not reach operation enabled in %d ms (statusword 0x%04X, controlword "
                         "0x%04X%s%s)",
                         slave, timeout_ms, a.statusword, a.controlword, a.last_error[0] ? ": " : "", a.last_error);
            rc = RD_ERR_TIMEOUT;
            break;
        }
    }
    if (rc != RD_OK) {
        /* Never leave a half-enabled drive behind. Keep the error text. */
        char keep[512];
        snprintf(keep, sizeof keep, "%s", rd_get_error());
        memset(&c, 0, sizeof c);
        c.type = RD_CMD_DISABLE;
        c.slave = idx;
        (void)simple_cmd(b, &c);
        rd_set_error("%s", keep);
    }
    free(snap);
    return rc;
}

static int wait_axis(rd_bus *b, int idx, int timeout_ms, int want_fault_clear)
{
    rd_bus_snapshot *snap = (rd_bus_snapshot *)malloc(sizeof *snap);
    rd_axis_snapshot a;
    int64_t deadline = rd_now_ns() + (int64_t)timeout_ms * 1000000LL;
    int rc = RD_ERR_TIMEOUT;
    if (!snap) {
        rd_set_error("out of memory");
        return RD_ERR_NOMEM;
    }
    memset(&a, 0, sizeof a);
    for (;;) {
        rd_sleep_us(1000);
        if (rd_snapshot(b, snap) != RD_OK || !axis_of(snap, idx, &a)) {
            rc = RD_ERR_STATE;
            break;
        }
        if (want_fault_clear ? !a.fault : ((a.statusword & 0x6F) != 0x27)) {
            rc = RD_OK;
            break;
        }
        if (rd_now_ns() > deadline) break;
    }
    if (rc == RD_ERR_TIMEOUT)
        rd_set_error(want_fault_clear ? "slave %d is still in fault after the reset (statusword 0x%04X)"
                                      : "slave %d did not leave operation enabled (statusword 0x%04X)",
                     a.position, a.statusword);
    free(snap);
    return rc;
}

int rd_disable(rd_bus *b, int slave, int timeout_ms)
{
    rd_cmd c;
    int idx = slave_index(b, slave), rc;
    if (idx < 0) return RD_ERR_ARG;
    if (timeout_ms <= 0) timeout_ms = 3000;
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_DISABLE;
    c.slave = idx;
    if ((rc = simple_cmd(b, &c)) != RD_OK) return rc;
    return wait_axis(b, idx, timeout_ms, 0);
}

int rd_fault_reset(rd_bus *b, int slave, int timeout_ms)
{
    rd_cmd c;
    int idx = slave_index(b, slave), rc;
    if (idx < 0) return RD_ERR_ARG;
    if (timeout_ms <= 0) timeout_ms = 2000;
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_FAULT_RESET;
    c.slave = idx;
    if ((rc = simple_cmd(b, &c)) != RD_OK) return rc;
    rc = wait_axis(b, idx, timeout_ms, 1);
    return rc == RD_ERR_TIMEOUT ? RD_ERR_FAULT : rc;
}

int rd_quick_stop(rd_bus *b, int slave)
{
    rd_cmd c;
    int idx = slave_index(b, slave);
    if (idx < 0) return RD_ERR_ARG;
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_QUICK_STOP;
    c.slave = idx;
    return simple_cmd(b, &c);
}

int rd_stop_all(rd_bus *b, const char *reason)
{
    rd_cmd c;
    if (!b) return RD_ERR_ARG;
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_STOP_ALL;
    snprintf(c.text, sizeof c.text, "%s", reason && reason[0] ? reason : "user");
    return simple_cmd(b, &c);
}

int rd_clear_stop(rd_bus *b)
{
    rd_cmd c;
    int rc;
    if (!b) return RD_ERR_ARG;
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_CLEAR_STOP;
    rc = simple_cmd(b, &c);
    if (rc == RD_OK) {
        rd_mutex_lock(&b->snap_mutex);
        b->diag[0] = 0;
        rd_mutex_unlock(&b->snap_mutex);
    }
    return rc;
}

/* ---- limits ------------------------------------------------------------ */
int rd_set_soft_limits(rd_bus *b, int slave, int has_min, double min_counts, int has_max, double max_counts)
{
    rd_cmd c;
    int idx = slave_index(b, slave), rc;
    if (idx < 0) return RD_ERR_ARG;
    if ((has_min && !isfinite(min_counts)) || (has_max && !isfinite(max_counts)) ||
        (has_min && has_max && min_counts > max_counts)) {
        rd_set_error("slave %d: bad soft limits", slave);
        return RD_ERR_ARG;
    }
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_SET_SOFT;
    c.slave = idx;
    c.i[0] = has_min != 0;
    c.d[0] = has_min ? min_counts : 0.0;
    c.i[1] = has_max != 0;
    c.d[1] = has_max ? max_counts : 0.0;
    rd_mutex_lock(&b->api_mutex);
    rc = send_cmd(b, &c);
    if (rc == RD_OK) {
        b->shadow[idx].has_min = c.i[0];
        b->shadow[idx].soft_min = c.d[0];
        b->shadow[idx].has_max = c.i[1];
        b->shadow[idx].soft_max = c.d[1];
    }
    rd_mutex_unlock(&b->api_mutex);
    return rc;
}

int rd_set_limit_inputs(rd_bus *b, int slave, const rd_limit_input *inputs, int n)
{
    rd_cmd c;
    int idx = slave_index(b, slave), k;
    if (idx < 0) return RD_ERR_ARG;
    if (n < 0 || n > RD_MAX_LIMIT_INPUTS || (n > 0 && !inputs)) {
        rd_set_error("slave %d: 0..%d limit inputs", slave, RD_MAX_LIMIT_INPUTS);
        return RD_ERR_ARG;
    }
    memset(&c, 0, sizeof c);
    c.type = RD_CMD_SET_LIMITS;
    c.slave = idx;
    c.i[0] = n;
    for (k = 0; k < n; k++) {
        int src = limit_source(b, idx, &inputs[k], k);
        if (src < 0) return RD_ERR_ARG;
        c.limits[k] = inputs[k];
        c.limit_src[k] = src;
    }
    return simple_cmd(b, &c);
}

static int set_double(rd_bus *b, int slave, int type, double v0, double v1, const char *what)
{
    rd_cmd c;
    int idx = slave_index(b, slave), rc;
    if (idx < 0) return RD_ERR_ARG;
    if (!isfinite(v0) || v0 < 0 || !isfinite(v1) || v1 < 0) {
        rd_set_error("slave %d: bad %s", slave, what);
        return RD_ERR_ARG;
    }
    memset(&c, 0, sizeof c);
    c.type = type;
    c.slave = idx;
    c.d[0] = v0;
    c.d[1] = v1;
    rd_mutex_lock(&b->api_mutex);
    rc = send_cmd(b, &c);
    if (rc == RD_OK && type == RD_CMD_SET_MAX_STEP) b->shadow[idx].max_step = v0;
    rd_mutex_unlock(&b->api_mutex);
    return rc;
}

int rd_set_ferr_trip(rd_bus *b, int slave, double counts)
{
    return set_double(b, slave, RD_CMD_SET_FERR, counts, 0, "following-error trip");
}

int rd_set_max_step(rd_bus *b, int slave, double counts_per_cycle)
{
    return set_double(b, slave, RD_CMD_SET_MAX_STEP, counts_per_cycle, 0, "max step");
}

int rd_set_stop_decel(rd_bus *b, int slave, double counts_s2)
{
    double cyc_s;
    if (!b) return RD_ERR_ARG;
    cyc_s = (double)b->cycle_ns * 1e-9;
    return set_double(b, slave, RD_CMD_SET_DECEL, counts_s2 * cyc_s * cyc_s, 0, "stop decel");
}

int rd_set_limit_creep(rd_bus *b, int slave, double step_counts, double max_distance_counts)
{
    return set_double(b, slave, RD_CMD_SET_CREEP, step_counts, max_distance_counts, "creep setting");
}

/* ---- play / capture ---------------------------------------------------- */
static rd_playrec *find_play(rd_bus *b, int64_t id, int *slot)
{
    int i;
    for (i = 0; i < RD_MAX_PLAYS; i++) {
        if (b->plays[i] && b->plays[i]->id == id) {
            if (slot) *slot = i;
            return b->plays[i];
        }
    }
    rd_set_error("unknown play id %lld", (long long)id);
    return NULL;
}

#define ALIGN8(x) (((x) + 7u) & ~(size_t)7u)

int rd_play(rd_bus *b, const int32_t *slaves, const double *const *traj, const int64_t *lens, int n, double pre_s,
            double post_s, const int32_t *capture_slaves, int n_capture, int64_t *play_id)
{
    rd_playrec *p;
    rd_cmd c;
    int i, j, slot = -1, rc;
    int64_t run_n = 0, pre_n, post_n, margin, capacity, k;
    size_t bytes = 0, off = 0, per_row;
    double cyc_s;
    uint8_t *blk;

    if (!b || !play_id || n < 0 || n > RD_MAX_SLAVES || (n > 0 && (!slaves || !traj || !lens)) || n_capture < 0 ||
        n_capture > RD_MAX_SLAVES || (n_capture > 0 && !capture_slaves)) {
        rd_set_error("rd_play: bad arguments");
        return RD_ERR_ARG;
    }
    if (!isfinite(pre_s) || !isfinite(post_s) || pre_s < 0 || post_s < 0 || pre_s > 3600 || post_s > 3600) {
        rd_set_error("rd_play: pre_s and post_s must be 0..3600 s");
        return RD_ERR_ARG;
    }
    cyc_s = (double)b->cycle_ns * 1e-9;
    pre_n = (int64_t)llround(pre_s / cyc_s);
    post_n = (int64_t)llround(post_s / cyc_s);

    p = (rd_playrec *)calloc(1, sizeof *p);
    if (!p) {
        rd_set_error("out of memory");
        return RD_ERR_NOMEM;
    }
    rc = RD_ERR_ARG;
    for (i = 0; i < n; i++) {
        int idx = slave_index(b, slaves[i]);
        if (idx < 0) goto fail;
        for (j = 0; j < i; j++) {
            if (p->traj_slave[j] == idx) {
                rd_set_error("slave %d has two trajectories", slaves[i]);
                goto fail;
            }
        }
        if (!traj[i] || lens[i] < 1 || lens[i] > 100000000LL) {
            rd_set_error("slave %d: empty or oversized trajectory", slaves[i]);
            goto fail;
        }
        p->traj_slave[i] = idx;
        p->len[i] = lens[i];
        if (lens[i] > run_n) run_n = lens[i];
        bytes += ALIGN8((size_t)lens[i] * sizeof(double));
    }
    p->n_traj = n;
    if (n_capture == 0) {
        p->n_cap = b->n_slaves;
        for (i = 0; i < b->n_slaves; i++) p->cap_slave[i] = i;
    } else {
        for (i = 0; i < n_capture; i++) {
            int idx = slave_index(b, capture_slaves[i]);
            if (idx < 0) goto fail;
            for (j = 0; j < i; j++) {
                if (p->cap_slave[j] == idx) {
                    rd_set_error("slave %d listed twice for capture", capture_slaves[i]);
                    goto fail;
                }
            }
            p->cap_slave[i] = idx;
        }
        p->n_cap = n_capture;
    }
    if (pre_n + run_n + post_n < 1) {
        rd_set_error("nothing to play or capture");
        goto fail;
    }
    /* Room for a stop ramp plus the settle time after an abort. */
    margin = n > 0 ? (int64_t)(2.0 / cyc_s) + 16 : 0;
    capacity = pre_n + run_n + post_n + margin;
    per_row = sizeof(double) + sizeof(int32_t) + sizeof(float) + sizeof(int32_t) + sizeof(int16_t) + sizeof(uint32_t);
    if ((double)capacity * (double)per_row * (double)p->n_cap + (double)bytes > 2.0e9) {
        rd_set_error("capture too large (%lld rows x %d drives)", (long long)capacity, p->n_cap);
        rc = RD_ERR_NOMEM;
        goto fail;
    }
    for (i = 0; i < p->n_cap; i++) {
        bytes += ALIGN8((size_t)capacity * sizeof(double));
        bytes += 3 * ALIGN8((size_t)capacity * sizeof(int32_t)); /* pos, ferr, vel(float) */
        bytes += ALIGN8((size_t)capacity * sizeof(int16_t));
        bytes += ALIGN8((size_t)capacity * sizeof(uint32_t));
    }
    blk = (uint8_t *)malloc(bytes ? bytes : 8);
    if (!blk) {
        rd_set_error("out of memory for a %lld row capture", (long long)capacity);
        rc = RD_ERR_NOMEM;
        goto fail;
    }
    memset(blk, 0, bytes ? bytes : 8); /* also faults every page in before the RT thread sees it */
    p->block = blk;
    for (i = 0; i < n; i++) {
        p->traj[i] = (double *)(void *)(blk + off);
        off += ALIGN8((size_t)lens[i] * sizeof(double));
        memcpy(p->traj[i], traj[i], (size_t)lens[i] * sizeof(double));
    }
    for (i = 0; i < p->n_cap; i++) {
        p->c_cmd[i] = (double *)(void *)(blk + off);
        off += ALIGN8((size_t)capacity * sizeof(double));
        p->c_pos[i] = (int32_t *)(void *)(blk + off);
        off += ALIGN8((size_t)capacity * sizeof(int32_t));
        p->c_ferr[i] = (int32_t *)(void *)(blk + off);
        off += ALIGN8((size_t)capacity * sizeof(int32_t));
        p->c_vel[i] = (float *)(void *)(blk + off);
        off += ALIGN8((size_t)capacity * sizeof(float));
        p->c_tq[i] = (int16_t *)(void *)(blk + off);
        off += ALIGN8((size_t)capacity * sizeof(int16_t));
        p->c_di[i] = (uint32_t *)(void *)(blk + off);
        off += ALIGN8((size_t)capacity * sizeof(uint32_t));
    }
    p->pre_n = pre_n;
    p->run_n = run_n;
    p->post_n = post_n;
    p->capacity = capacity;

    rd_mutex_lock(&b->api_mutex);
    /* Whole-trajectory checks, against the limits as they are right now. */
    rc = RD_OK;
    for (i = 0; i < n && rc == RD_OK; i++) {
        const rd_shadow *sh = &b->shadow[p->traj_slave[i]];
        const double *x = p->traj[i];
        double amax = 0.0, vmax = 0.0, prev_v = 0.0;
        for (k = 0; k < p->len[i]; k++) {
            double v, a;
            if (!isfinite(x[k]) || x[k] > 2147483647.0 || x[k] < -2147483648.0) {
                rd_set_error("slave %d: sample %lld is not a valid position", slaves[i], (long long)k);
                rc = RD_ERR_REFUSED;
                break;
            }
            if ((sh->has_min && x[k] < sh->soft_min) || (sh->has_max && x[k] > sh->soft_max)) {
                rd_set_error("slave %d: sample %lld (%.1f counts) is outside the soft limits", slaves[i], (long long)k,
                             x[k]);
                rc = RD_ERR_REFUSED;
                break;
            }
            v = k > 0 ? x[k] - x[k - 1] : 0.0;
            if (sh->max_step > 0.0 && fabs(v) > sh->max_step * (1.0 + 1e-9)) {
                rd_set_error("slave %d: step of %.1f counts at sample %lld exceeds max_step_counts %.1f", slaves[i], v,
                             (long long)k, sh->max_step);
                rc = RD_ERR_REFUSED;
                break;
            }
            if (fabs(v) > vmax) vmax = fabs(v);
            a = fabs(v - prev_v);
            if (a > amax) amax = a;
            prev_v = v;
        }
        if (fabs(prev_v) > amax) amax = fabs(prev_v); /* the stop at the end of the trajectory */
        p->a_max[i] = amax;
        p->v_max[i] = vmax;
    }
    if (rc == RD_OK) {
        for (i = 0; i < RD_MAX_PLAYS && slot < 0; i++)
            if (!b->plays[i]) slot = i;
        if (slot < 0) { /* drop the oldest finished one */
            int64_t oldest = INT64_MAX;
            for (i = 0; i < RD_MAX_PLAYS; i++) {
                if (rd_atomic_load(&b->plays[i]->state) == RD_PLAY_DONE && b->plays[i]->id < oldest) {
                    oldest = b->plays[i]->id;
                    slot = i;
                }
            }
            if (slot >= 0) {
                free_play(b->plays[slot]);
                b->plays[slot] = NULL;
            }
        }
        if (slot < 0) {
            rd_set_error("too many captures in flight");
            rc = RD_ERR_STATE;
        }
    }
    if (rc == RD_OK) {
        p->id = b->next_play_id++;
        memset(&c, 0, sizeof c);
        c.type = RD_CMD_PLAY_START;
        c.play = p;
        rd_atomic_store(&b->last_hb_ns, rd_now_ns());
        rc = send_cmd(b, &c);
        if (rc == RD_OK) {
            b->plays[slot] = p;
            *play_id = p->id;
        } else if (rc == RD_ERR_TIMEOUT && rd_atomic_load(&p->state) != RD_PLAY_NONE) {
            /* The RT thread took it after all: keep it so it is never freed under it. */
            b->plays[slot] = p;
            *play_id = p->id;
            rc = RD_OK;
        }
    }
    rd_mutex_unlock(&b->api_mutex);
    if (rc != RD_OK) goto fail;
    return RD_OK;

fail:
    free_play(p);
    return rc;
}

int rd_play_status_get(rd_bus *b, int64_t play_id, rd_play_status *out)
{
    rd_playrec *p;
    int i;
    if (!b || !out) return RD_ERR_ARG;
    memset(out, 0, sizeof *out);
    rd_mutex_lock(&b->api_mutex);
    p = find_play(b, play_id, NULL);
    if (!p) {
        rd_mutex_unlock(&b->api_mutex);
        return RD_ERR_ARG;
    }
    out->state = (int32_t)rd_atomic_load(&p->state);
    out->rows = rd_atomic_load(&p->rows);
    out->pre_rows = p->pre_n;
    out->run_rows = p->run_n;
    out->post_rows = p->post_n;
    out->n_capture_slaves = p->n_cap;
    for (i = 0; i < p->n_cap; i++) out->capture_slaves[i] = b->slaves[p->cap_slave[i]].position;
    if (out->state == RD_PLAY_DONE) { /* RT thread has let go: these are stable now */
        out->aborted = p->aborted;
        out->first_cycle = p->first_cycle;
        out->last_cycle = p->last_cycle;
        memcpy(out->abort_reason, p->reason, sizeof out->abort_reason);
    }
    rd_mutex_unlock(&b->api_mutex);
    return RD_OK;
}

int rd_play_wait(rd_bus *b, int64_t play_id, int timeout_ms)
{
    int64_t deadline;
    if (!b) return RD_ERR_ARG;
    deadline = rd_now_ns() + (int64_t)(timeout_ms < 0 ? 0 : timeout_ms) * 1000000LL;
    for (;;) {
        rd_playrec *p;
        int64_t st;
        rd_mutex_lock(&b->api_mutex);
        p = find_play(b, play_id, NULL);
        st = p ? rd_atomic_load(&p->state) : -1;
        rd_mutex_unlock(&b->api_mutex);
        if (st < 0) return RD_ERR_ARG;
        if (st == RD_PLAY_DONE) return RD_OK;
        if (!rd_atomic_load(&b->thread_alive)) {
            rd_set_error("the cyclic thread is not running");
            return RD_ERR_STATE;
        }
        if (rd_now_ns() >= deadline) {
            rd_set_error("still running");
            return RD_ERR_TIMEOUT;
        }
        rd_sleep_us(b->tr->is_sim && b->opt.sim_fast ? 100 : 500);
    }
}

int rd_play_abort(rd_bus *b, int64_t play_id, const char *reason)
{
    rd_cmd c;
    rd_playrec *p;
    int rc = RD_OK;
    if (!b) return RD_ERR_ARG;
    rd_mutex_lock(&b->api_mutex);
    p = find_play(b, play_id, NULL);
    if (!p) {
        rc = RD_ERR_ARG;
    } else if (rd_atomic_load(&p->state) == RD_PLAY_ACTIVE) {
        memset(&c, 0, sizeof c);
        c.type = RD_CMD_PLAY_ABORT;
        c.play = p;
        snprintf(c.text, sizeof c.text, "%s", reason && reason[0] ? reason : "user");
        rc = send_cmd(b, &c);
    }
    rd_mutex_unlock(&b->api_mutex);
    return rc;
}

int64_t rd_play_read(rd_bus *b, int64_t play_id, int slave, double *cmd, double *pos, double *vel, double *torque,
                     double *ferr, uint32_t *di, int64_t capacity)
{
    rd_playrec *p;
    int64_t rows = 0, k;
    int idx, ci = -1, i;
    if (!b || capacity < 0) return RD_ERR_ARG;
    idx = slave_index(b, slave);
    if (idx < 0) return RD_ERR_ARG;
    rd_mutex_lock(&b->api_mutex);
    p = find_play(b, play_id, NULL);
    if (!p) {
        rd_mutex_unlock(&b->api_mutex);
        return RD_ERR_ARG;
    }
    if (rd_atomic_load(&p->state) != RD_PLAY_DONE) {
        rd_mutex_unlock(&b->api_mutex);
        rd_set_error("capture is still running");
        return RD_ERR_STATE;
    }
    for (i = 0; i < p->n_cap; i++)
        if (p->cap_slave[i] == idx) ci = i;
    if (ci < 0) {
        rd_mutex_unlock(&b->api_mutex);
        rd_set_error("slave %d was not captured", slave);
        return RD_ERR_ARG;
    }
    rows = rd_atomic_load(&p->rows);
    if (rows > capacity) rows = capacity;
    if (cmd) memcpy(cmd, p->c_cmd[ci], (size_t)rows * sizeof(double));
    for (k = 0; k < rows; k++) {
        if (pos) pos[k] = (double)p->c_pos[ci][k];
        if (vel) vel[k] = (double)p->c_vel[ci][k];
        if (torque) torque[k] = (double)p->c_tq[ci][k];
        if (ferr) ferr[k] = (double)p->c_ferr[ci][k];
    }
    if (di) memcpy(di, p->c_di[ci], (size_t)rows * sizeof(uint32_t));
    rd_mutex_unlock(&b->api_mutex);
    return rows;
}

int rd_play_free(rd_bus *b, int64_t play_id)
{
    rd_playrec *p;
    int slot = -1, rc = RD_OK;
    if (!b) return RD_ERR_ARG;
    rd_mutex_lock(&b->api_mutex);
    p = find_play(b, play_id, &slot);
    if (!p) {
        rc = RD_ERR_ARG;
    } else if (rd_atomic_load(&p->state) != RD_PLAY_DONE) {
        rd_set_error("capture is still running: abort it first");
        rc = RD_ERR_STATE;
    } else {
        free_play(p);
        b->plays[slot] = NULL;
    }
    rd_mutex_unlock(&b->api_mutex);
    return rc;
}

/* ---- simulator-only calls ---------------------------------------------- */
static int sim_cmd(rd_bus *b, rd_cmd *c)
{
    if (!b) return RD_ERR_ARG;
    if (!b->tr->is_sim) {
        rd_set_error("simulator only");
        return RD_ERR_UNSUPPORTED;
    }
    c->type = RD_CMD_TRANSPORT;
    return simple_cmd(b, c);
}

int rd_sim_set_limit_switch(rd_bus *b, int slave, int slot, int bit, double lo_counts, double hi_counts,
                            int active_level)
{
    rd_cmd c;
    memset(&c, 0, sizeof c);
    c.i[0] = RD_SIM_SET_SWITCH;
    c.slave = slave;
    c.i[1] = slot;
    c.i[2] = bit;
    c.i[3] = active_level != 0;
    c.d[0] = lo_counts;
    c.d[1] = hi_counts;
    return sim_cmd(b, &c);
}

int rd_sim_clear_limit_switches(rd_bus *b, int slave)
{
    rd_cmd c;
    memset(&c, 0, sizeof c);
    c.i[0] = RD_SIM_CLEAR_SWITCHES;
    c.slave = slave;
    return sim_cmd(b, &c);
}

int rd_sim_set_param(rd_bus *b, int slave, const char *name, double value)
{
    rd_cmd c;
    if (!name) return RD_ERR_ARG;
    memset(&c, 0, sizeof c);
    c.i[0] = RD_SIM_SET_PARAM;
    c.slave = slave;
    c.d[0] = value;
    snprintf(c.text, sizeof c.text, "%s", name);
    return sim_cmd(b, &c);
}

int rd_sim_get_param(rd_bus *b, int slave, const char *name, double *value)
{
    rd_cmd c;
    int rc;
    if (!name || !value) return RD_ERR_ARG;
    memset(&c, 0, sizeof c);
    c.i[0] = RD_SIM_GET_PARAM;
    c.slave = slave;
    snprintf(c.text, sizeof c.text, "%s", name);
    rc = sim_cmd(b, &c);
    if (rc == RD_OK) *value = c.d[0];
    return rc;
}

int rd_sim_drop_frames(rd_bus *b, int cycles)
{
    rd_cmd c;
    memset(&c, 0, sizeof c);
    c.i[0] = RD_SIM_DROP;
    c.i[1] = cycles;
    return sim_cmd(b, &c);
}
