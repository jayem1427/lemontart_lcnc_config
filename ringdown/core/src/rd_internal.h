/* SPDX-License-Identifier: GPL-3.0-or-later
 * Internal structures of the Ringdown real-time core.
 *
 * Thread model
 *   - One cyclic ("RT") thread per bus. It owns every rd_slave, the active
 *     play and the stop latch. It never allocates, never blocks on a lock
 *     (try-lock only) and never formats with stdio.
 *   - Any number of non-RT API threads. They talk to the RT thread through
 *     one command slot (rd_cmd) guarded by api_mutex: fill the slot, bump
 *     cmd_seq, wait for ack_seq. The RT thread executes at most one command
 *     per cycle, between reading inputs and writing outputs.
 *   - The snapshot is published by the RT thread under snap_mutex with
 *     try-lock (skipped for a cycle if a reader holds it).
 *   - A play object is built by an API thread, handed over in a command and
 *     then belongs to the RT thread until it sets state = RD_PLAY_DONE.
 *   - One mailbox thread per bus on a real EtherCAT transport (rd_core.c).
 *     It is the only place transport->service() runs: every mailbox datagram
 *     (SDO request, SDO reply, the repeat requests after a lost reply) is
 *     sent and waited for there, at normal priority. The RT thread never
 *     sends or waits for anything but the process-data frame.
 */
#ifndef RD_INTERNAL_H
#define RD_INTERNAL_H

#include "rd_platform.h"
#include "ringdown_rt.h"

#include <stddef.h>
#include <stdint.h>

#define RD_VERSION_STRING "0.1.0"
#define RD_MAX_PLAYS 4
#define RD_JITTER_BLOCKS 8
#define RD_CMD_HIST 8

/* ---- small allocation-free string builder (usable in the RT thread) ---- */
typedef struct rd_sb { char *p; size_t cap; size_t n; } rd_sb;
void rd_sb_init(rd_sb *sb, char *buf, size_t cap);
void rd_sb_str(rd_sb *sb, const char *s);
void rd_sb_int(rd_sb *sb, int64_t v);
void rd_sb_hex(rd_sb *sb, uint32_t v, int digits);

/* thread-local error message for the public API */
void rd_set_error(const char *fmt, ...)
#if defined(__GNUC__)
    __attribute__((format(printf, 1, 2)))
#endif
    ;
const char *rd_get_error(void);

/* ---- PDO layout: byte offsets of each role in the process image -------- */
typedef struct rd_layout {
    int cw, target, mode, tq_off;                /* outputs, -1 = not mapped */
    int sw, pos, vel, tq, ferr, di, mode_disp;   /* inputs */
    int di_bytes;
    int out_bytes, in_bytes;
} rd_layout;

int rd_layout_build(const rd_slave_config *cfg, rd_layout *lay);

/* ---- transport --------------------------------------------------------- */
struct rd_cmd;
typedef struct rd_transport rd_transport;

typedef struct rd_transport_ops {
    /* non-RT */
    void (*destroy)(rd_transport *tr);
    /* Configure the drives in PREOP and build the process image. On return
     * bus->slaves[i].out/in point into it. The RT thread is not running. */
    int (*start)(rd_transport *tr, rd_bus *bus);
    /* With the RT thread exchanging process data: lock DC, SAFEOP, OP. */
    int (*go_op)(rd_transport *tr, rd_bus *bus);
    /* With the RT thread still running: leave OP. */
    void (*leave_op)(rd_transport *tr, rd_bus *bus);
    int (*sdo_read)(rd_transport *tr, int position, uint16_t index, uint8_t sub, void *buf, int *size);
    int (*sdo_write)(rd_transport *tr, int position, uint16_t index, uint8_t sub, const void *data,
                     int size);
    /* Fill msg with what is wrong with the slaves (after a comms stop). */
    void (*diagnose)(rd_transport *tr, char *msg, size_t len);
    /* RT */
    int (*rx)(rd_transport *tr, int *wkc);            /* 1 = a frame came back */
    void (*tx)(rd_transport *tr);
    int (*dc_time)(rd_transport *tr, int64_t *t_ns);  /* 1 = fresh reference clock time */
    /* NOT RT: mailbox work. Called from the bus's mailbox thread only; may
     * block for a frame timeout. */
    void (*service)(rd_transport *tr);
    void (*rt_cmd)(rd_transport *tr, struct rd_cmd *cmd);
} rd_transport_ops;

struct rd_transport {
    const rd_transport_ops *ops;
    int is_sim;
    int sdo_in_rt;     /* SDOs must run inside the RT thread (simulator) */
    int expected_wkc;
    int has_dc;
    int n_bus_slaves;
};

rd_transport *rd_sim_create(const char *ifname, const rd_open_options *opt);
int rd_sim_scan(const char *ifname, rd_slave_info *out, int max);
int rd_sim_parse(const char *ifname, int *n_drives);
int rd_sim_url_flag(const char *ifname, const char *key, int dflt);
#if defined(RD_WITH_SOEM)
rd_transport *rd_soem_create(const char *ifname, const rd_open_options *opt);
int rd_soem_scan(const char *ifname, rd_slave_info *out, int max);
int rd_soem_list(rd_interface_info *out, int max);
const char *rd_soem_version(void);
#endif

/* Shared by both transports: startup SDOs, PDO mapping, CSP. Uses
 * tr->ops->sdo_write/sdo_read. vendor/product are for the gain guard. */
int rd_configure_drive(rd_transport *tr, const rd_slave_config *cfg, uint32_t vendor, uint32_t product);

/* ---- commands (API thread -> RT thread) -------------------------------- */
typedef enum rd_cmd_type {
    RD_CMD_NONE = 0,
    RD_CMD_ENABLE,
    RD_CMD_DISABLE,
    RD_CMD_FAULT_RESET,
    RD_CMD_QUICK_STOP,
    RD_CMD_STOP_ALL,
    RD_CMD_CLEAR_STOP,
    RD_CMD_SET_SOFT,
    RD_CMD_SET_LIMITS,
    RD_CMD_SET_FERR,
    RD_CMD_SET_MAX_STEP,
    RD_CMD_SET_DECEL,
    RD_CMD_SET_CREEP,
    RD_CMD_PLAY_START,
    RD_CMD_PLAY_ABORT,
    RD_CMD_TRANSPORT /* handled by transport->rt_cmd (simulator) */
} rd_cmd_type;

typedef enum rd_sim_op {
    RD_SIM_SDO_READ = 1,
    RD_SIM_SDO_WRITE,
    RD_SIM_SET_SWITCH,
    RD_SIM_CLEAR_SWITCHES,
    RD_SIM_SET_PARAM,
    RD_SIM_GET_PARAM,
    RD_SIM_DROP
} rd_sim_op;

struct rd_playrec;

typedef struct rd_cmd {
    int type;
    int slave;  /* internal index for core commands, bus position for transport commands */
    int i[4];
    double d[4];
    rd_limit_input limits[RD_MAX_LIMIT_INPUTS];
    int limit_src[RD_MAX_LIMIT_INPUTS]; /* internal slave index, resolved by the API side */
    struct rd_playrec *play;
    uint8_t data[64];
    int size;
    char text[RD_REASON_LEN];
    /* reply */
    int result;
    char err[RD_REASON_LEN];
} rd_cmd;

/* ---- play / capture ---------------------------------------------------- */
typedef enum rd_phase {
    RD_PH_PRE = 0,
    RD_PH_RUN,
    RD_PH_POST,
    RD_PH_STOPPING,
    RD_PH_POST_ABORT
} rd_phase;

typedef struct rd_playrec {
    int64_t id;
    rd_atomic64 state; /* rd_play_state */
    rd_atomic64 rows;
    void *block;       /* one allocation holding every array below */
    /* trajectories */
    int n_traj;
    int traj_slave[RD_MAX_SLAVES]; /* internal slave index */
    double *traj[RD_MAX_SLAVES];
    int64_t len[RD_MAX_SLAVES];
    double a_max[RD_MAX_SLAVES];   /* largest |second difference|, counts/cycle^2 */
    double v_max[RD_MAX_SLAVES];   /* largest |step|, counts/cycle */
    int64_t pre_n, run_n, post_n;
    /* capture */
    int n_cap;
    int cap_slave[RD_MAX_SLAVES];  /* internal slave index */
    int64_t capacity;
    double *c_cmd[RD_MAX_SLAVES];
    int32_t *c_pos[RD_MAX_SLAVES];
    float *c_vel[RD_MAX_SLAVES];
    int32_t *c_ferr[RD_MAX_SLAVES];
    int16_t *c_tq[RD_MAX_SLAVES];
    uint32_t *c_di[RD_MAX_SLAVES];
    /* RT state */
    int phase;
    int64_t phase_i;
    int aborted;
    int64_t first_cycle, last_cycle;
    char reason[RD_REASON_LEN];
} rd_playrec;

/* ---- one configured drive (RT-owned) ----------------------------------- */
typedef enum rd_motion_mode { RD_MODE_HOLD = 0, RD_MODE_PLAY, RD_MODE_STOP } rd_motion_mode;

typedef struct rd_slave {
    int position;
    rd_layout lay;
    uint8_t *out;
    uint8_t *in;
    /* limits and checks */
    rd_limit_input lim[RD_MAX_LIMIT_INPUTS];
    int n_lim;
    int lim_src[RD_MAX_LIMIT_INPUTS];     /* internal index of the drive whose DI word carries it */
    int lim_count[RD_MAX_LIMIT_INPUTS];   /* debounce integrators, 0..limit_debounce_cycles */
    int lim_active[RD_MAX_LIMIT_INPUTS];
    int lim_at_start[RD_MAX_LIMIT_INPUTS];/* active when the current play started */
    int has_min, has_max;
    double soft_min, soft_max;
    double max_step;
    double ferr_trip;
    double stop_decel;  /* counts/cycle^2, 0 = derive */
    double creep_step, creep_dist;
    /* inputs */
    uint16_t sw;
    int32_t pos, vel_raw, ferr_raw;
    int16_t tq;
    uint32_t di;
    int mode_disp;
    int32_t prev_pos;
    int have_inputs;
    double vel_counts_s;
    int32_t ferr;       /* what the trip and the capture use */
    /* CiA402 */
    int want_enable;
    int op;             /* statusword says operation enabled */
    int was_op;
    int fault, fault_prev;
    int reset_cycles;
    int qstop;
    uint16_t cw, cw_prev;
    int tracking;
    /* motion */
    int mode;
    double cmd;
    double vel;         /* last applied step, counts/cycle */
    double stop_a;      /* decel of the running stop ramp, counts/cycle^2 */
    double play_a_max;
    double play_start_cmd;
    double cmd_hist[RD_CMD_HIST];
    int limit_neg, limit_pos;
    char last_error[RD_REASON_LEN];
} rd_slave;

typedef struct rd_shadow { /* API-side copy of the limits, for validating a play */
    int has_min, has_max;
    double soft_min, soft_max;
    double max_step;
} rd_shadow;

typedef struct rd_jitter_block { double max_us, sumsq, exec_max_us, dc_max_ns; int64_t n; } rd_jitter_block;

struct rd_bus {
    rd_transport *tr;
    rd_open_options opt;
    char ifname[RD_NAME_LEN];
    int n_slaves;
    rd_slave slaves[RD_MAX_SLAVES];
    rd_slave_config cfg[RD_MAX_SLAVES]; /* as given to rd_open (startup_sdos pointer cleared after open) */
    int pos_to_idx[256];
    int64_t cycle_ns;

    /* API side */
    rd_mutex api_mutex;   /* command slot, shadow, play table */
    rd_mutex sdo_mutex;   /* one mailbox user at a time */
    rd_mutex snap_mutex;
    rd_shadow shadow[RD_MAX_SLAVES];
    rd_playrec *plays[RD_MAX_PLAYS];
    int64_t next_play_id;
    char diag[RD_REASON_LEN]; /* guarded by snap_mutex */

    /* command slot */
    rd_cmd cmd;
    rd_atomic64 cmd_seq, ack_seq;

    /* thread */
    rd_thread thread;
    int thread_started;
    rd_thread mbx_thread;     /* mailbox work, never real-time */
    int mbx_started;
    rd_atomic64 mbx_stop;
    rd_atomic64 mbx_cycles;
    rd_atomic64 mbx_max_ns;   /* longest single service() call */
    rd_atomic64 thread_stop;
    rd_atomic64 thread_alive;
    rd_atomic64 in_op;        /* set by rd_open once the bus is in OP */
    rd_atomic64 last_hb_ns;
    rd_atomic64 dc_err_ns;    /* latest |phase error|, for the DC lock wait */
    rd_atomic64 dc_samples;
    rd_atomic64 diag_request;
    rd_atomic64 good_cycles;  /* consecutive cycles with a returned frame */
    int pm_qos;

    /* RT state */
    int64_t cycle_count;
    int wkc, wkc_ok, wkc_bad_run;
    int64_t wkc_errors, overruns;
    int stop_latched, stop_code, disable_after_stop;
    int disable_settle; /* cycles at rest since the stop ramp ended */
    char stop_reason[RD_REASON_LEN];
    rd_playrec *play;
    int rt_scheduled, memory_locked;
    char rt_note[RD_REASON_LEN];
    /* DC follower */
    double dc_integral;
    int64_t dc_toff_ns;
    double dc_error_ns;
    int dc_valid;
    /* jitter */
    rd_jitter_block jb[RD_JITTER_BLOCKS];
    int jb_i;
    int64_t jb_len;
    double jitter_max_ever_us;

    rd_bus_snapshot snap; /* guarded by snap_mutex */
};

/* rd_core.c: run one command in the RT thread (takes api_mutex) */
int rd_bus_cmd(rd_bus *bus, struct rd_cmd *cmd);
/* rd_core.c: wait until the host loop is phase locked to the reference clock */
int rd_wait_dc_lock(rd_bus *bus);

/* rd_rt.c */
void rd_rt_thread(void *arg);

/* little-endian process image access */
static inline uint16_t rd_get16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static inline uint32_t rd_get32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static inline void rd_put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static inline void rd_put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

#endif
