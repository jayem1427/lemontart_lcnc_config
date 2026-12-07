/* SPDX-License-Identifier: GPL-3.0-or-later
 * The cyclic thread: timing, CiA402 state machine, trajectory playback,
 * safety checks and capture. Nothing in this file allocates, takes a
 * blocking lock or calls stdio. */
#include "rd_internal.h"

#include <math.h>
#include <string.h>

#define RESET_LOW_CYCLES 3   /* controlword 0x0000 before the fault-reset edge */
#define RESET_HIGH_CYCLES 40 /* controlword 0x0080 held at most this long */
#define DC_PGAIN 0.01
#define DC_IGAIN 0.00002

/* CiA402 states decoded from the statusword */
enum { ST_NOT_READY, ST_SWITCH_ON_DISABLED, ST_READY, ST_SWITCHED_ON, ST_OP_ENABLED, ST_QUICK_STOP,
       ST_FAULT_REACTION, ST_FAULT };

static int cia_state(uint16_t sw)
{
    if ((sw & 0x4F) == 0x08) return ST_FAULT;
    if ((sw & 0x4F) == 0x0F) return ST_FAULT_REACTION;
    if ((sw & 0x4F) == 0x40) return ST_SWITCH_ON_DISABLED;
    if ((sw & 0x6F) == 0x21) return ST_READY;
    if ((sw & 0x6F) == 0x23) return ST_SWITCHED_ON;
    if ((sw & 0x6F) == 0x27) return ST_OP_ENABLED;
    if ((sw & 0x6F) == 0x07) return ST_QUICK_STOP;
    return ST_NOT_READY;
}

/* ---- stop handling ----------------------------------------------------- */

/* Every drive that is moving starts its decel ramp. The active play (if
 * any) is marked aborted and keeps capturing until the ramps are done. */
static void rt_begin_stop(rd_bus *b, const char *reason)
{
    int i;
    int64_t n100 = 100000000LL / b->cycle_ns; /* cycles in 100 ms */
    if (n100 < 1) n100 = 1;
    for (i = 0; i < b->n_slaves; i++) {
        rd_slave *s = &b->slaves[i];
        if (s->mode == RD_MODE_PLAY) {
            double a = s->stop_decel;
            if (!(a > 0.0)) {
                a = fabs(s->vel) / (double)n100;
                if (s->play_a_max > a) a = s->play_a_max;
            }
            if (!(a > 1e-9)) a = fabs(s->vel) + 1.0;
            s->stop_a = a;
            s->mode = RD_MODE_STOP;
        }
    }
    if (b->play && !b->play->aborted) {
        rd_sb sb;
        b->play->aborted = 1;
        rd_sb_init(&sb, b->play->reason, sizeof b->play->reason);
        rd_sb_str(&sb, reason);
        if (b->play->phase != RD_PH_STOPPING && b->play->phase != RD_PH_POST_ABORT) {
            b->play->phase = RD_PH_STOPPING;
            b->play->phase_i = 0;
        }
    }
}

static void rt_latch(rd_bus *b, int code, const char *reason, int disable_after)
{
    if (disable_after) b->disable_after_stop = 1;
    if (b->stop_latched) return; /* keep the first reason */
    b->stop_latched = 1;
    b->stop_code = code;
    {
        rd_sb sb;
        rd_sb_init(&sb, b->stop_reason, sizeof b->stop_reason);
        rd_sb_str(&sb, reason);
    }
    rt_begin_stop(b, reason);
}

static void slave_error(rd_slave *s, const char *text)
{
    rd_sb sb;
    rd_sb_init(&sb, s->last_error, sizeof s->last_error);
    rd_sb_str(&sb, text);
}

/* ---- inputs ------------------------------------------------------------ */
static void rt_read_inputs(rd_bus *b, rd_slave *s)
{
    const uint8_t *in = s->in;
    const rd_layout *l = &s->lay;
    int32_t pos;
    s->sw = rd_get16(in + l->sw);
    pos = (int32_t)rd_get32(in + l->pos);
    if (l->vel >= 0) {
        s->vel_raw = (int32_t)rd_get32(in + l->vel);
        s->vel_counts_s = (double)s->vel_raw;
    } else if (s->have_inputs) {
        int32_t d = (int32_t)((uint32_t)pos - (uint32_t)s->prev_pos);
        s->vel_counts_s = (double)d * 1e9 / (double)b->cycle_ns;
    } else {
        s->vel_counts_s = 0.0;
    }
    s->tq = l->tq >= 0 ? (int16_t)rd_get16(in + l->tq) : 0;
    s->ferr_raw = l->ferr >= 0 ? (int32_t)rd_get32(in + l->ferr) : 0;
    if (l->di >= 0) {
        if (l->di_bytes == 1) s->di = in[l->di];
        else if (l->di_bytes == 2) s->di = rd_get16(in + l->di);
        else s->di = rd_get32(in + l->di);
    } else {
        s->di = 0;
    }
    s->mode_disp = l->mode_disp >= 0 ? (int)(int8_t)in[l->mode_disp] : -128;
    s->prev_pos = pos;
    s->pos = pos;
    s->have_inputs = 1;
}

/* Limit inputs, every cycle, for this drive. An input may sit on another
 * drive (lim_src): all inputs of this cycle were read before this runs, so a
 * switch wired to the X drive stops Y in the same cycle it would stop X.
 *
 * The filter is an up/down integrator: +1 per cycle the input is active, -1
 * per cycle it is not, clamped to 0..deb. The limit turns on at deb and off
 * again at 0. A contact that chatters still trips after deb net active
 * cycles, a single noise spike never does, and a limit that is on does not
 * drop out on one clean sample. */
static void rt_limits(rd_bus *b, rd_slave *s)
{
    int k, deb = b->opt.limit_debounce_cycles;
    s->limit_neg = 0;
    s->limit_pos = 0;
    for (k = 0; k < s->n_lim; k++) {
        const rd_slave *src = &b->slaves[s->lim_src[k]];
        int level = (int)((src->di >> s->lim[k].bit) & 1u);
        int act = (level == (s->lim[k].active_high ? 1 : 0));
        if (act) {
            if (s->lim_count[k] < deb) s->lim_count[k]++;
        } else if (s->lim_count[k] > 0) {
            s->lim_count[k]--;
        }
        if (s->lim_count[k] >= deb) s->lim_active[k] = 1;
        else if (s->lim_count[k] == 0) s->lim_active[k] = 0;
        if (s->lim_active[k]) {
            if (s->lim[k].side != RD_SIDE_POS) s->limit_neg = 1;
            if (s->lim[k].side != RD_SIDE_NEG) s->limit_pos = 1;
        }
    }
}

/* Is a command step of d counts forbidden by an active limit input?
 * Returns the index of the blocking input or -1. */
static int rt_limit_blocks(const rd_slave *s, double d)
{
    int k;
    if (fabs(d) < 1e-9) return -1;
    for (k = 0; k < s->n_lim; k++) {
        if (!s->lim_active[k]) continue;
        switch (s->lim[k].side) {
        case RD_SIDE_NEG:
            if (d < 0) return k;
            break;
        case RD_SIDE_POS:
            if (d > 0) return k;
            break;
        default: {
            /* "both": only a creep move that started on the switch may run,
             * and only for a bounded distance. */
            int creep = s->lim_at_start[k] && s->creep_step > 0.0 &&
                        fabs(d) <= s->creep_step * (1.0 + 1e-9) &&
                        fabs(s->cmd + d - s->play_start_cmd) <= s->creep_dist;
            if (!creep) return k;
            break;
        }
        }
    }
    return -1;
}

static void limit_reason(char *buf, size_t len, const rd_slave *s, int k)
{
    rd_sb sb;
    rd_sb_init(&sb, buf, len);
    rd_sb_str(&sb, "limit slave ");
    rd_sb_int(&sb, s->position);
    rd_sb_str(&sb, s->lim[k].side == RD_SIDE_NEG ? " neg" : s->lim[k].side == RD_SIDE_POS ? " pos" : " both");
    rd_sb_str(&sb, " (input bit ");
    rd_sb_int(&sb, s->lim[k].bit);
    if (s->lim[k].source != 0) {
        rd_sb_str(&sb, " on slave ");
        rd_sb_int(&sb, (int)s->lim[k].source - 1);
    }
    rd_sb_str(&sb, ")");
}

/* ---- CiA402 ------------------------------------------------------------ */
static void rt_cia402(rd_bus *b, rd_slave *s)
{
    int st = cia_state(s->sw);
    uint16_t cw;
    char msg[RD_REASON_LEN];
    rd_sb sb;

    s->fault = (s->sw & 0x0008) != 0;
    s->op = (st == ST_OP_ENABLED);

    if (s->fault && !s->fault_prev) {
        rd_sb_init(&sb, msg, sizeof msg);
        rd_sb_str(&sb, "drive fault slave ");
        rd_sb_int(&sb, s->position);
        rd_sb_str(&sb, " (statusword 0x");
        rd_sb_hex(&sb, s->sw, 4);
        rd_sb_str(&sb, ")");
        slave_error(s, msg);
        s->want_enable = 0;
        rt_latch(b, RD_STOP_DRIVE_FAULT, msg, 0);
    }
    s->fault_prev = s->fault;

    if (s->was_op && !s->op && s->want_enable && !s->fault && !s->qstop) {
        rd_sb_init(&sb, msg, sizeof msg);
        rd_sb_str(&sb, "slave ");
        rd_sb_int(&sb, s->position);
        rd_sb_str(&sb, " left operation enabled on its own (statusword 0x");
        rd_sb_hex(&sb, s->sw, 4);
        rd_sb_str(&sb, ")");
        slave_error(s, msg);
        s->want_enable = 0;
        rt_latch(b, RD_STOP_DRIVE_DISABLED, msg, 0);
    }

    if (s->qstop) {
        /* Quick stop until the drive reports it is no longer enabled. */
        cw = 0x0002;
        s->want_enable = 0;
        if (!s->op && st != ST_QUICK_STOP) {
            s->qstop = 0;
            cw = 0x0006;
        }
    } else if (s->reset_cycles > 0) {
        cw = (s->reset_cycles <= RESET_HIGH_CYCLES) ? 0x0080 : 0x0000;
        s->reset_cycles--;
        if (cw == 0x0080 && !s->fault) s->reset_cycles = 0;
    } else if (s->fault || st == ST_FAULT_REACTION) {
        cw = 0x0000;
        s->want_enable = 0;
    } else if (!s->want_enable) {
        cw = 0x0006; /* shutdown: the drive's own 0x605B ramp / brake sequence */
    } else {
        switch (st) {
        case ST_SWITCH_ON_DISABLED: cw = 0x0006; break;
        case ST_READY: cw = 0x0007; break;
        case ST_SWITCHED_ON:
            if (s->lay.mode_disp >= 0 && s->mode_disp != 8) {
                cw = 0x0007; /* not in CSP yet: do not enable */
                rd_sb_init(&sb, msg, sizeof msg);
                rd_sb_str(&sb, "drive is not in CSP (0x6061 = ");
                rd_sb_int(&sb, s->mode_disp);
                rd_sb_str(&sb, ")");
                slave_error(s, msg);
            } else {
                cw = 0x000F;
            }
            break;
        case ST_OP_ENABLED: cw = 0x000F; break;
        case ST_QUICK_STOP:
            cw = 0x0006;
            s->want_enable = 0;
            slave_error(s, "drive is in quick stop");
            break;
        default: cw = 0x0006; break;
        }
    }

    /* Command handling around enable. While the drive is off the command
     * follows the actual position. On the cycle the core first sends
     * "enable operation" the command is latched to the position read in
     * this cycle, and from then on it is only changed by playback. Feedback
     * is never copied into the command of an enabled drive. */
    s->tracking = (cw != 0x000F) && !s->op;
    if (s->tracking || (cw == 0x000F && s->cw_prev != 0x000F && !s->op)) {
        s->cmd = (double)s->pos;
        s->vel = 0.0;
        if (s->mode != RD_MODE_HOLD) s->mode = RD_MODE_HOLD;
    }
    if (s->op && cw == 0x000F) s->was_op = 1;
    if (!s->op) s->was_op = 0;
    s->cw_prev = cw;
    s->cw = cw;
}

/* ---- playback ---------------------------------------------------------- */
static void rt_play_finish(rd_bus *b)
{
    rd_playrec *p = b->play;
    int i;
    for (i = 0; i < p->n_traj; i++) {
        rd_slave *s = &b->slaves[p->traj_slave[i]];
        if (s->mode == RD_MODE_PLAY) {
            s->mode = RD_MODE_HOLD;
            s->vel = 0.0;
        }
    }
    b->play = NULL;
    rd_atomic_store(&p->state, RD_PLAY_DONE); /* from here the API side owns it */
}

/* One trajectory sample for one drive. Returns 0 if a check stopped it. */
static int rt_play_sample(rd_bus *b, rd_slave *s, double nw)
{
    double d = nw - s->cmd;
    char msg[RD_REASON_LEN];
    rd_sb sb;
    int k;

    if (!s->op || s->cw != 0x000F) {
        rd_sb_init(&sb, msg, sizeof msg);
        rd_sb_str(&sb, "slave ");
        rd_sb_int(&sb, s->position);
        rd_sb_str(&sb, " is not enabled during playback");
        rt_latch(b, RD_STOP_DRIVE_DISABLED, msg, 0);
        return 0;
    }
    if ((s->has_min && nw < s->soft_min) || (s->has_max && nw > s->soft_max)) {
        rd_sb_init(&sb, msg, sizeof msg);
        rd_sb_str(&sb, "soft limit slave ");
        rd_sb_int(&sb, s->position);
        rt_latch(b, RD_STOP_SOFT_LIMIT, msg, 0);
        return 0;
    }
    if (s->max_step > 0.0 && fabs(d) > s->max_step + 1.0) {
        rd_sb_init(&sb, msg, sizeof msg);
        rd_sb_str(&sb, "command step too large on slave ");
        rd_sb_int(&sb, s->position);
        rt_latch(b, RD_STOP_INTERNAL, msg, 0);
        return 0;
    }
    k = rt_limit_blocks(s, d);
    if (k >= 0) {
        limit_reason(msg, sizeof msg, s, k);
        slave_error(s, msg);
        rt_latch(b, RD_STOP_LIMIT, msg, 0);
        return 0;
    }
    s->vel = d;
    s->cmd = nw;
    return 1;
}

/* Advances the active play by one cycle. Returns 1 if this cycle belongs
 * to the capture. */
static int rt_play_step(rd_bus *b)
{
    rd_playrec *p = b->play;
    int i;
    for (;;) {
        switch (p->phase) {
        case RD_PH_PRE:
            if (p->phase_i < p->pre_n) {
                p->phase_i++;
                return 1;
            }
            p->phase = RD_PH_RUN;
            p->phase_i = 0;
            break;
        case RD_PH_RUN:
            if (p->phase_i < p->run_n) {
                int64_t k = p->phase_i;
                for (i = 0; i < p->n_traj; i++) {
                    rd_slave *s = &b->slaves[p->traj_slave[i]];
                    if (s->mode != RD_MODE_PLAY) continue;
                    if (k < p->len[i]) {
                        if (!rt_play_sample(b, s, p->traj[i][k])) break; /* latched: phase is STOPPING now */
                    } else {
                        s->vel = 0.0; /* shorter trajectory: hold its last sample */
                    }
                }
                if (p->phase == RD_PH_RUN) p->phase_i++;
                return 1;
            }
            for (i = 0; i < p->n_traj; i++) {
                rd_slave *s = &b->slaves[p->traj_slave[i]];
                if (s->mode == RD_MODE_PLAY) {
                    s->mode = RD_MODE_HOLD;
                    s->vel = 0.0;
                }
            }
            p->phase = RD_PH_POST;
            p->phase_i = 0;
            break;
        case RD_PH_STOPPING: {
            int moving = 0;
            for (i = 0; i < b->n_slaves; i++)
                if (b->slaves[i].mode == RD_MODE_STOP) moving = 1;
            if (moving) return 1;
            p->phase = RD_PH_POST_ABORT;
            p->phase_i = 0;
            break;
        }
        case RD_PH_POST:
        case RD_PH_POST_ABORT:
        default:
            if (p->phase_i < p->post_n) {
                p->phase_i++;
                return 1;
            }
            rt_play_finish(b);
            return 0;
        }
    }
}

static void rt_stop_ramp(rd_slave *s)
{
    double v = s->vel, a = s->stop_a, nw;
    if (fabs(v) <= a) v = 0.0;
    else v -= (v > 0 ? a : -a);
    nw = s->cmd + v;
    if (s->has_min && v < 0 && nw < s->soft_min) {
        nw = s->cmd < s->soft_min ? s->cmd : s->soft_min;
        v = 0.0;
    }
    if (s->has_max && v > 0 && nw > s->soft_max) {
        nw = s->cmd > s->soft_max ? s->cmd : s->soft_max;
        v = 0.0;
    }
    s->vel = (v == 0.0) ? 0.0 : nw - s->cmd;
    s->cmd = nw;
    if (v == 0.0) s->mode = RD_MODE_HOLD;
}

static void rt_capture_row(rd_bus *b)
{
    rd_playrec *p = b->play;
    int64_t r = rd_atomic_load(&p->rows);
    int i;
    if (r >= p->capacity) {
        /* Only possible when a stop ramp outlasts the margin: end the capture
         * here, the ramps carry on without it. */
        rt_play_finish(b);
        return;
    }
    for (i = 0; i < p->n_cap; i++) {
        const rd_slave *s = &b->slaves[p->cap_slave[i]];
        p->c_cmd[i][r] = s->cmd;
        p->c_pos[i][r] = s->pos;
        p->c_vel[i][r] = (float)s->vel_counts_s;
        p->c_tq[i][r] = s->tq;
        p->c_ferr[i][r] = s->ferr;
        p->c_di[i][r] = s->di;
    }
    if (r == 0) p->first_cycle = b->cycle_count;
    p->last_cycle = b->cycle_count;
    rd_atomic_store(&p->rows, r + 1);
}

/* ---- commands ---------------------------------------------------------- */
static void cmd_fail(rd_cmd *c, int code, const char *a, int64_t n, const char *z)
{
    rd_sb sb;
    c->result = code;
    rd_sb_init(&sb, c->err, sizeof c->err);
    rd_sb_str(&sb, a);
    if (n >= 0) rd_sb_int(&sb, n);
    if (z) rd_sb_str(&sb, z);
}

static int any_busy(const rd_bus *b)
{
    int i;
    for (i = 0; i < b->n_slaves; i++)
        if (b->slaves[i].mode != RD_MODE_HOLD) return 1;
    return 0;
}

static void rt_play_start(rd_bus *b, rd_cmd *c)
{
    rd_playrec *p = c->play;
    int i, k;
    if (b->play) {
        cmd_fail(c, RD_ERR_STATE, "another move or capture is running", -1, NULL);
        return;
    }
    if (p->n_traj > 0) {
        if (b->stop_latched) {
            cmd_fail(c, RD_ERR_STOPPED, "stop latched: ", -1, b->stop_reason);
            return;
        }
        if (!rd_atomic_load(&b->in_op) || !b->wkc_ok) {
            cmd_fail(c, RD_ERR_IO, "bus is not operational", -1, NULL);
            return;
        }
        if (any_busy(b)) {
            cmd_fail(c, RD_ERR_STATE, "a drive is still moving", -1, NULL);
            return;
        }
    }
    for (i = 0; i < p->n_traj; i++) {
        const rd_slave *s = &b->slaves[p->traj_slave[i]];
        double first = p->traj[i][0];
        if (!s->op || s->cw != 0x000F) {
            cmd_fail(c, RD_ERR_STATE, "slave ", s->position, " is not enabled");
            return;
        }
        if (fabs(first - s->cmd) > 1.0 + 1e-6) {
            cmd_fail(c, RD_ERR_REFUSED, "slave ", s->position,
                     ": first trajectory sample is more than 1 count from the current command");
            return;
        }
    }
    /* Limit inputs: the first real step must be allowed. */
    for (i = 0; i < p->n_traj; i++) {
        rd_slave *s = &b->slaves[p->traj_slave[i]];
        double d = 0.0, prev = s->cmd;
        int64_t j;
        for (k = 0; k < s->n_lim; k++) s->lim_at_start[k] = s->lim_active[k];
        s->play_start_cmd = s->cmd;
        for (j = 0; j < p->len[i] && j < 4096; j++) {
            d = p->traj[i][j] - prev;
            if (fabs(d) >= 1e-9) break;
            prev = p->traj[i][j];
        }
        k = rt_limit_blocks(s, d);
        if (k < 0) {
            /* On a both-sided input the whole move must be a creep move, not
             * just its first step: refuse now instead of tripping mid-move. */
            int m;
            for (m = 0; m < s->n_lim; m++) {
                if (s->lim_active[m] && s->lim[m].side == RD_SIDE_BOTH &&
                    p->v_max[i] > s->creep_step * (1.0 + 1e-9)) {
                    k = m;
                    break;
                }
            }
        }
        if (k >= 0) {
            limit_reason(c->err, sizeof c->err, s, k);
            c->result = RD_ERR_REFUSED;
            return;
        }
    }
    for (i = 0; i < p->n_traj; i++) {
        rd_slave *s = &b->slaves[p->traj_slave[i]];
        s->mode = RD_MODE_PLAY;
        s->vel = 0.0;
        s->play_a_max = p->a_max[i];
    }
    p->phase = RD_PH_PRE;
    p->phase_i = 0;
    p->aborted = 0;
    p->first_cycle = p->last_cycle = b->cycle_count;
    rd_atomic_store(&p->rows, 0);
    rd_atomic_store(&p->state, RD_PLAY_ACTIVE);
    b->play = p;
    c->result = RD_OK;
}

static void rt_handle_cmd(rd_bus *b, rd_cmd *c)
{
    rd_slave *s = NULL;
    int k;
    c->result = RD_OK;
    c->err[0] = 0;
    if (c->type != RD_CMD_TRANSPORT && c->type != RD_CMD_STOP_ALL && c->type != RD_CMD_CLEAR_STOP &&
        c->type != RD_CMD_RESET_STATS &&
        c->type != RD_CMD_PLAY_START && c->type != RD_CMD_PLAY_ABORT) {
        if (c->slave < 0 || c->slave >= b->n_slaves) {
            cmd_fail(c, RD_ERR_ARG, "unknown slave", -1, NULL);
            return;
        }
        s = &b->slaves[c->slave];
    }
    switch (c->type) {
    case RD_CMD_ENABLE:
        if (b->opt.no_enable) {
            cmd_fail(c, RD_ERR_REFUSED, "this bus was opened as a bus check: drives cannot be enabled", -1, NULL);
        } else if (!rd_atomic_load(&b->in_op) || !b->wkc_ok) {
            cmd_fail(c, RD_ERR_IO, "bus is not operational", -1, NULL);
        } else if (b->stop_latched) {
            cmd_fail(c, RD_ERR_STOPPED, "stop latched: ", -1, b->stop_reason);
        } else if (s->fault) {
            cmd_fail(c, RD_ERR_FAULT, "slave ", s->position, " is in fault: reset it first");
        } else {
            s->last_error[0] = 0;
            s->want_enable = 1;
        }
        break;
    case RD_CMD_DISABLE:
        if (s->mode != RD_MODE_HOLD) cmd_fail(c, RD_ERR_STATE, "slave ", s->position, " is moving: stop first");
        else s->want_enable = 0;
        break;
    case RD_CMD_FAULT_RESET:
        if (s->op || s->mode != RD_MODE_HOLD) {
            cmd_fail(c, RD_ERR_STATE, "slave ", s->position, " is enabled: disable it first");
        } else {
            s->want_enable = 0;
            s->last_error[0] = 0;
            if (s->fault) s->reset_cycles = RESET_LOW_CYCLES + RESET_HIGH_CYCLES;
        }
        break;
    case RD_CMD_QUICK_STOP: {
        char msg[RD_REASON_LEN];
        rd_sb sb;
        rd_sb_init(&sb, msg, sizeof msg);
        rd_sb_str(&sb, "quick stop slave ");
        rd_sb_int(&sb, s->position);
        s->qstop = 1;
        s->want_enable = 0;
        s->mode = RD_MODE_HOLD; /* the drive brakes on its own; the command follows once it is off */
        s->vel = 0.0;
        rt_latch(b, RD_STOP_USER, msg, 0);
        break;
    }
    case RD_CMD_STOP_ALL:
        rt_latch(b, RD_STOP_USER, c->text[0] ? c->text : "user", 0);
        break;
    case RD_CMD_CLEAR_STOP:
        if (any_busy(b)) {
            cmd_fail(c, RD_ERR_STATE, "still stopping", -1, NULL);
        } else if (rd_atomic_load(&b->in_op) && !b->wkc_ok) {
            cmd_fail(c, RD_ERR_IO, "bus is not operational", -1, NULL);
        } else {
            b->stop_latched = 0;
            b->stop_code = RD_STOP_NONE;
            b->stop_reason[0] = 0;
            b->disable_after_stop = 0;
        }
        break;
    case RD_CMD_SET_SOFT:
        if (s->mode != RD_MODE_HOLD) {
            cmd_fail(c, RD_ERR_STATE, "slave ", s->position, " is moving");
        } else {
            s->has_min = c->i[0];
            s->soft_min = c->d[0];
            s->has_max = c->i[1];
            s->soft_max = c->d[1];
        }
        break;
    case RD_CMD_SET_LIMITS:
        s->n_lim = c->i[0];
        for (k = 0; k < s->n_lim; k++) {
            s->lim[k] = c->limits[k];
            s->lim_src[k] = c->limit_src[k];
            s->lim_count[k] = 0;
            s->lim_active[k] = 0;
            s->lim_at_start[k] = 0;
        }
        break;
    case RD_CMD_SET_FERR: s->ferr_trip = c->d[0]; break;
    case RD_CMD_SET_MAX_STEP:
        if (s->mode != RD_MODE_HOLD) cmd_fail(c, RD_ERR_STATE, "slave ", s->position, " is moving");
        else s->max_step = c->d[0];
        break;
    case RD_CMD_SET_DECEL: s->stop_decel = c->d[0]; break;
    case RD_CMD_SET_CREEP:
        s->creep_step = c->d[0];
        s->creep_dist = c->d[1];
        break;
    case RD_CMD_PLAY_START: rt_play_start(b, c); break;
    case RD_CMD_PLAY_ABORT:
        if (b->play && b->play == c->play) {
            if (b->play->n_traj == 0) {
                b->play->aborted = 1;
                {
                    rd_sb sb;
                    rd_sb_init(&sb, b->play->reason, sizeof b->play->reason);
                    rd_sb_str(&sb, c->text[0] ? c->text : "user");
                }
                rt_play_finish(b);
            } else {
                rt_begin_stop(b, c->text[0] ? c->text : "user");
            }
        }
        break;
    case RD_CMD_RESET_STATS:
        memset(b->jb, 0, sizeof b->jb);
        b->jb_i = 0;
        b->jitter_max_ever_us = 0.0;
        b->overruns = 0;
        b->wkc_errors = 0;
        break;
    case RD_CMD_TRANSPORT:
        if (b->tr->ops->rt_cmd) b->tr->ops->rt_cmd(b->tr, c);
        else cmd_fail(c, RD_ERR_UNSUPPORTED, "simulator only", -1, NULL);
        break;
    default: cmd_fail(c, RD_ERR_ARG, "unknown command", -1, NULL); break;
    }
}

/* ---- snapshot ---------------------------------------------------------- */
static void rt_publish(rd_bus *b, int64_t now)
{
    rd_bus_snapshot *o;
    int i, k;
    double mx = 0, ss = 0, ex = 0, dcx = 0;
    int64_t n = 0;
    if (!rd_mutex_trylock(&b->snap_mutex)) return; /* a reader is copying: next cycle */
    o = &b->snap;
    o->open = 1;
    o->in_op = rd_atomic_load(&b->in_op) ? 1 : 0;
    o->sim = b->tr->is_sim;
    o->cycle_us = (int32_t)(b->cycle_ns / 1000);
    o->cycle_count = b->cycle_count;
    o->wkc_ok = b->wkc_ok;
    o->wkc = b->wkc;
    o->wkc_expected = b->tr->expected_wkc;
    o->rt_scheduled = b->rt_scheduled;
    o->memory_locked = b->memory_locked;
    o->dc_active = b->dc_valid;
    o->wkc_errors = b->wkc_errors;
    o->overruns = b->overruns;
    for (k = 0; k < RD_JITTER_BLOCKS; k++) {
        if (b->jb[k].max_us > mx) mx = b->jb[k].max_us;
        if (b->jb[k].exec_max_us > ex) ex = b->jb[k].exec_max_us;
        if (b->jb[k].dc_max_ns > dcx) dcx = b->jb[k].dc_max_ns;
        ss += b->jb[k].sumsq;
        n += b->jb[k].n;
    }
    o->jitter_us_max = mx;
    o->jitter_us_rms = n > 0 ? sqrt(ss / (double)n) : 0.0;
    o->jitter_us_max_ever = b->jitter_max_ever_us;
    o->exec_us_max = ex;
    o->dc_error_ns = b->dc_error_ns;
    o->dc_error_ns_max = dcx;
    o->no_enable = b->opt.no_enable ? 1 : 0;
    o->limit_debounce_cycles = b->opt.limit_debounce_cycles;
    o->stop_latched = b->stop_latched;
    o->stop_code = b->stop_code;
    o->play_active = b->play != NULL;
    o->n_axes = b->n_slaves;
    o->heartbeat_age_ms = (now - rd_atomic_load(&b->last_hb_ns)) / 1000000;
    memcpy(o->stop_reason, b->stop_reason, sizeof o->stop_reason);
    memcpy(o->rt_note, b->rt_note, sizeof o->rt_note);
    for (i = 0; i < b->n_slaves; i++) {
        const rd_slave *s = &b->slaves[i];
        rd_axis_snapshot *a = &o->axes[i];
        a->position = s->position;
        a->enabled = s->op && s->cw == 0x000F;
        a->fault = s->fault;
        a->busy = s->mode != RD_MODE_HOLD;
        a->tracking = s->tracking;
        a->limit_neg = s->limit_neg;
        a->limit_pos = s->limit_pos;
        a->modes_display = s->mode_disp;
        a->statusword = s->sw;
        a->controlword = s->cw;
        a->di_word = s->di;
        a->pos_counts = s->pos;
        a->torque_raw = s->tq;
        a->ferr_counts = s->ferr;
        a->cmd_counts = s->cmd;
        a->vel_counts_s = s->vel_counts_s;
        memcpy(a->last_error, s->last_error, sizeof a->last_error);
    }
    rd_mutex_unlock(&b->snap_mutex);
}

/* ---- one cycle --------------------------------------------------------- */
static void rt_cycle(rd_bus *b, int64_t now)
{
    rd_transport *tr = b->tr;
    int in_op = rd_atomic_load(&b->in_op) != 0;
    int wkc = 0, frame, i, consume = 0, moving;
    int64_t seq;
    char msg[RD_REASON_LEN];
    rd_sb sb;

    b->cycle_count++;

    /* 1. inputs of the frame sent last cycle */
    frame = tr->ops->rx(tr, &wkc);
    b->wkc = wkc;
    if (frame) rd_atomic_add(&b->good_cycles, 1);
    else rd_atomic_store(&b->good_cycles, 0);
    if (in_op) {
        if (frame && wkc == tr->expected_wkc) {
            b->wkc_ok = 1;
            b->wkc_bad_run = 0;
        } else {
            b->wkc_errors++;
            b->wkc_bad_run++;
            if (b->wkc_bad_run >= b->opt.wkc_error_limit) {
                if (b->wkc_ok) rd_atomic_store(&b->diag_request, 1);
                b->wkc_ok = 0;
                rd_sb_init(&sb, msg, sizeof msg);
                rd_sb_str(&sb, "EtherCAT working counter lost (got ");
                rd_sb_int(&sb, frame ? wkc : -1);
                rd_sb_str(&sb, ", expected ");
                rd_sb_int(&sb, tr->expected_wkc);
                rd_sb_str(&sb, ")");
                rt_latch(b, RD_STOP_COMMS, msg, 0);
            }
        }
    } else {
        b->wkc_ok = frame ? 1 : 0;
    }
    if (frame && (!in_op || wkc == tr->expected_wkc)) {
        for (i = 0; i < b->n_slaves; i++) rt_read_inputs(b, &b->slaves[i]);
    }

    /* 2. host loop follows the reference clock (never the other way round) */
    if (b->opt.dc_enable && tr->has_dc && tr->ops->dc_time) {
        int64_t t;
        if (frame && tr->ops->dc_time(tr, &t)) {
            int64_t delta = t % b->cycle_ns;
            double lim = (double)b->cycle_ns / 50.0 / DC_IGAIN;
            double toff, cap = (double)b->cycle_ns / 20.0;
            if (delta < 0) delta += b->cycle_ns;
            if (delta > b->cycle_ns / 2) delta -= b->cycle_ns;
            b->dc_error_ns = (double)(-delta);
            b->dc_integral += b->dc_error_ns;
            if (b->dc_integral > lim) b->dc_integral = lim;
            if (b->dc_integral < -lim) b->dc_integral = -lim;
            toff = b->dc_error_ns * DC_PGAIN + b->dc_integral * DC_IGAIN;
            if (toff > cap) toff = cap;
            if (toff < -cap) toff = -cap;
            b->dc_toff_ns = (int64_t)toff;
            b->dc_valid = 1;
            rd_atomic_store(&b->dc_err_ns, delta < 0 ? -delta : delta);
            rd_atomic_add(&b->dc_samples, 1);
        }
    }

    /* 3. one command from the API side */
    seq = rd_atomic_load(&b->cmd_seq);
    if (seq != rd_atomic_load(&b->ack_seq)) {
        rt_handle_cmd(b, &b->cmd);
        rd_atomic_store(&b->ack_seq, seq);
    }

    /* 4. limit inputs, heartbeat, drive state */
    for (i = 0; i < b->n_slaves; i++) rt_limits(b, &b->slaves[i]);
    if (in_op) {
        int powered = 0;
        for (i = 0; i < b->n_slaves; i++)
            if (b->slaves[i].want_enable || b->slaves[i].op) powered = 1;
        if (powered && now - rd_atomic_load(&b->last_hb_ns) > (int64_t)b->opt.heartbeat_timeout_ms * 1000000LL &&
            now > rd_atomic_load(&b->sdo_grace_ns))
            rt_latch(b, RD_STOP_HEARTBEAT, "host heartbeat lost", 1);
        if (b->opt.no_enable)
            for (i = 0; i < b->n_slaves; i++) b->slaves[i].want_enable = 0;
        for (i = 0; i < b->n_slaves; i++) rt_cia402(b, &b->slaves[i]);
    } else {
        for (i = 0; i < b->n_slaves; i++) {
            rd_slave *s = &b->slaves[i];
            s->cw = s->cw_prev = 0x0000;
            s->tracking = 1;
            s->cmd = (double)s->pos;
            s->vel = 0.0;
            s->op = 0;
        }
    }

    /* 5. motion */
    if (b->play) consume = rt_play_step(b);
    moving = 0;
    for (i = 0; i < b->n_slaves; i++) {
        rd_slave *s = &b->slaves[i];
        if (s->mode == RD_MODE_STOP) rt_stop_ramp(s);
        if (s->mode != RD_MODE_HOLD) moving = 1;
        else s->vel = 0.0;
    }
    if (b->disable_after_stop && !moving) {
        /* Hold position for 200 ms first, so the motor (which lags the
         * command) is at rest when the power stage switches off. */
        if (++b->disable_settle >= (int)(200000000LL / b->cycle_ns) + 1) {
            for (i = 0; i < b->n_slaves; i++) b->slaves[i].want_enable = 0;
            b->disable_after_stop = 0;
            b->disable_settle = 0;
        }
    } else {
        b->disable_settle = 0;
    }

    /* 6. following error (drive value if mapped, else delayed command - position) */
    for (i = 0; i < b->n_slaves; i++) {
        rd_slave *s = &b->slaves[i];
        if (s->lay.ferr >= 0) {
            s->ferr = s->ferr_raw;
        } else if (s->tracking) {
            s->ferr = 0;
        } else {
            double e = s->cmd_hist[b->opt.ferr_delay_cycles > 0 ? b->opt.ferr_delay_cycles - 1 : 0] - (double)s->pos;
            if (b->opt.ferr_delay_cycles == 0) e = s->cmd - (double)s->pos;
            if (e > 2147483647.0) e = 2147483647.0;
            if (e < -2147483647.0) e = -2147483647.0;
            s->ferr = (int32_t)lrint(e);
        }
        if (in_op && s->op && s->cw == 0x000F && s->ferr_trip > 0.0 && fabs((double)s->ferr) > s->ferr_trip) {
            rd_sb_init(&sb, msg, sizeof msg);
            rd_sb_str(&sb, "following error slave ");
            rd_sb_int(&sb, s->position);
            rd_sb_str(&sb, " (");
            rd_sb_int(&sb, s->ferr);
            rd_sb_str(&sb, " counts)");
            if (!b->stop_latched) slave_error(s, msg);
            rt_latch(b, RD_STOP_FERR, msg, 0);
        }
    }

    /* 7. outputs */
    for (i = 0; i < b->n_slaves; i++) {
        rd_slave *s = &b->slaves[i];
        double c = s->cmd;
        int k;
        if (c > 2147483647.0) c = 2147483647.0;
        if (c < -2147483648.0) c = -2147483648.0;
        rd_put16(s->out + s->lay.cw, s->cw);
        rd_put32(s->out + s->lay.target, (uint32_t)(int32_t)lrint(c));
        if (s->lay.mode >= 0) s->out[s->lay.mode] = 8; /* CSP */
        if (s->lay.tq_off >= 0) rd_put16(s->out + s->lay.tq_off, 0);
        for (k = RD_CMD_HIST - 1; k > 0; k--) s->cmd_hist[k] = s->cmd_hist[k - 1];
        s->cmd_hist[0] = s->cmd;
    }
    tr->ops->tx(tr);

    /* 8. capture, snapshot. No mailbox (SDO) work here, ever: a mailbox
     * datagram is a send-and-wait that takes a 2 ms frame timeout when its
     * reply is lost. SDOs run in the thread that asked for them. */
    if (consume && b->play) rt_capture_row(b);
    rt_publish(b, now);
}

void rd_rt_thread(void *arg)
{
    rd_bus *b = (rd_bus *)arg;
    int64_t next, now, late, end;
    int fast_capable = b->tr->is_sim && b->opt.sim_fast;

    b->rt_scheduled = rd_thread_make_realtime(b->opt.rt_priority, b->opt.cpu_affinity, b->rt_note, sizeof b->rt_note);
    b->jb_len = 1000000000LL / b->cycle_ns;
    if (b->jb_len < 1) b->jb_len = 1;
    rd_atomic_store(&b->thread_alive, 1);

    next = rd_now_ns() + b->cycle_ns;
    while (!rd_atomic_load(&b->thread_stop)) {
        rd_jitter_block *jb;
        if (fast_capable && b->play) {
            now = rd_now_ns();
            next = now;
            late = 0;
        } else {
            rd_sleep_until_ns(next);
            now = rd_now_ns();
            late = now - next;
            if (late > b->cycle_ns) { /* missed a whole period: do not burst to catch up */
                b->overruns++;
                next = now;
            }
        }
        rt_cycle(b, now);
        end = rd_now_ns();

        jb = &b->jb[b->jb_i];
        {
            double us = (double)(late < 0 ? -late : late) / 1000.0;
            double ex = (double)(end - now) / 1000.0;
            if (us > jb->max_us) jb->max_us = us;
            if (us > b->jitter_max_ever_us) b->jitter_max_ever_us = us;
            if (ex > jb->exec_max_us) jb->exec_max_us = ex;
            if (b->dc_valid && fabs(b->dc_error_ns) > jb->dc_max_ns) jb->dc_max_ns = fabs(b->dc_error_ns);
            jb->sumsq += us * us;
            if (++jb->n >= b->jb_len) {
                b->jb_i = (b->jb_i + 1) % RD_JITTER_BLOCKS;
                memset(&b->jb[b->jb_i], 0, sizeof b->jb[0]);
            }
        }
        next += b->cycle_ns + b->dc_toff_ns;
    }
    rd_atomic_store(&b->thread_alive, 0);
}
