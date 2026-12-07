/* SPDX-License-Identifier: GPL-3.0-or-later
 * C tests of the core against the built-in simulator (no hardware).
 * Run with ctest; also the binary that is run under AddressSanitizer. */
#include "ringdown_rt.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_fail, g_checks;

#define CHECK(cond)                                                                        \
    do {                                                                                   \
        g_checks++;                                                                        \
        if (!(cond)) {                                                                     \
            g_fail++;                                                                      \
            printf("  FAIL %s:%d: %s   [last error: %s]\n", __FILE__, __LINE__, #cond, rd_last_error()); \
        }                                                                                  \
    } while (0)

static void a6_config(rd_slave_config *c, int position)
{
    memset(c, 0, sizeof *c);
    c->position = position;
    c->rx[0] = (rd_pdo_entry){0x6040, 0, 16, RD_ROLE_CONTROLWORD};
    c->rx[1] = (rd_pdo_entry){0x607A, 0, 32, RD_ROLE_TARGET_POSITION};
    c->rx[2] = (rd_pdo_entry){0x6060, 0, 8, RD_ROLE_MODES_OF_OPERATION};
    c->n_rx = 3;
    c->tx[0] = (rd_pdo_entry){0x6041, 0, 16, RD_ROLE_STATUSWORD};
    c->tx[1] = (rd_pdo_entry){0x6061, 0, 8, RD_ROLE_MODES_DISPLAY};
    c->tx[2] = (rd_pdo_entry){0x6064, 0, 32, RD_ROLE_POSITION_ACTUAL};
    c->tx[3] = (rd_pdo_entry){0x606C, 0, 32, RD_ROLE_VELOCITY_ACTUAL};
    c->tx[4] = (rd_pdo_entry){0x6077, 0, 16, RD_ROLE_TORQUE_ACTUAL};
    c->tx[5] = (rd_pdo_entry){0x60F4, 0, 32, RD_ROLE_FOLLOWING_ERROR};
    c->tx[6] = (rd_pdo_entry){0x2040, 5, 16, RD_ROLE_DIGITAL_INPUTS};
    c->n_tx = 7;
    c->dc_sync0_shift_ns = 300000;
}

static rd_bus *open_sim(int n, int fast)
{
    rd_slave_config cfg[RD_MAX_SLAVES];
    rd_open_options opt;
    char name[64];
    int i;
    for (i = 0; i < n; i++) a6_config(&cfg[i], i);
    rd_default_options(&opt);
    opt.sim_fast = fast;
    opt.rt_priority = 0;
    opt.lock_memory = 0;
    snprintf(name, sizeof name, "sim://a6x%d", n);
    return rd_open(name, cfg, n, &opt);
}

/* quintic point-to-point move, starts and ends at rest */
static double *make_move(double start, double dist, int n)
{
    double *x = (double *)malloc((size_t)(n + 1) * sizeof *x);
    int i;
    if (!x) abort();
    x[0] = start;
    for (i = 1; i <= n; i++) {
        double t = (double)i / n;
        x[i] = start + dist * (10 * t * t * t - 15 * t * t * t * t + 6 * t * t * t * t * t);
    }
    return x;
}

static double cmd_of(rd_bus *b, int axis)
{
    static rd_bus_snapshot s;
    if (rd_snapshot(b, &s) != RD_OK) return NAN;
    return s.axes[axis].cmd_counts;
}

static int play1(rd_bus *b, int slave, const double *x, int64_t n, double pre, double post, int64_t *id)
{
    int32_t sl = slave;
    const double *tr[1];
    tr[0] = x;
    return rd_play(b, &sl, tr, &n, 1, pre, post, NULL, 0, id);
}

static void test_library(void)
{
    rd_interface_info ifs[32];
    rd_slave_info sl[16];
    int n, i, sims = 0;
    printf("library: %s\n", rd_version());
    CHECK(rd_abi_version() == RD_ABI_VERSION);
    CHECK(rd_sizeof(0) == (int)sizeof(rd_slave_config));
    CHECK(rd_sizeof(2) == (int)sizeof(rd_bus_snapshot));
    n = rd_list_interfaces(ifs, 32);
    for (i = 0; i < n; i++) sims += ifs[i].is_sim;
    CHECK(sims >= 1);
    n = rd_scan("sim://a6x4", sl, 16);
    CHECK(n == 4);
    CHECK(sl[2].vendor_id == 0x00400000u && sl[2].product_code == 0x715u && sl[2].position == 2 && sl[2].has_dc);
    CHECK(rd_scan("sim://nope", sl, 16) < 0);
    CHECK(rd_scan("sim://a6x99", sl, 16) < 0);
}

static void test_open_refusals(void)
{
    rd_slave_config cfg[2];
    rd_open_options opt;
    rd_startup_sdo sdo;
    rd_default_options(&opt);
    opt.rt_priority = 0;
    opt.lock_memory = 0;

    a6_config(&cfg[0], 0);
    cfg[0].tx[2].role = RD_ROLE_NONE; /* no position_actual */
    CHECK(rd_open("sim://a6x1", cfg, 1, &opt) == NULL);

    a6_config(&cfg[0], 0);
    cfg[0].rx[1].index = 0x6064; /* not RxPDO mappable in the drive */
    CHECK(rd_open("sim://a6x1", cfg, 1, &opt) == NULL);
    CHECK(strstr(rd_last_error(), "cannot be mapped") != NULL);

    a6_config(&cfg[0], 0);
    a6_config(&cfg[1], 0); /* same position twice */
    CHECK(rd_open("sim://a6x2", cfg, 2, &opt) == NULL);

    a6_config(&cfg[0], 5); /* not on the bus */
    CHECK(rd_open("sim://a6x2", cfg, 1, &opt) == NULL);

    /* loop gains as startup SDOs are refused for the A6-EC */
    a6_config(&cfg[0], 0);
    memset(&sdo, 0, sizeof sdo);
    sdo.index = 0x2001;
    sdo.subindex = 0x02;
    sdo.size = 2;
    sdo.data[0] = 0xDC;
    sdo.data[1] = 0x05;
    cfg[0].startup_sdos = &sdo;
    cfg[0].n_startup_sdos = 1;
    CHECK(rd_open("sim://a6x1", cfg, 1, &opt) == NULL);
    CHECK(strstr(rd_last_error(), "never written at startup") != NULL);

    opt.cycle_us = 10;
    a6_config(&cfg[0], 0);
    CHECK(rd_open("sim://a6x1", cfg, 1, &opt) == NULL);
}

static void test_startup_sdo_and_csp(void)
{
    rd_slave_config cfg;
    rd_open_options opt;
    rd_startup_sdo sdo[2];
    rd_bus *b;
    uint8_t buf[8];
    int size;
    rd_default_options(&opt);
    opt.rt_priority = 0;
    opt.lock_memory = 0;
    opt.sim_fast = 1;
    a6_config(&cfg, 0);
    cfg.n_rx = 2; /* 0x6060 not mapped: the core must set CSP by SDO */
    memset(sdo, 0, sizeof sdo);
    sdo[0].index = 0x6065; sdo[0].size = 4; sdo[0].data[0] = 0x9A; sdo[0].data[1] = 0x19; /* 6554 */
    sdo[1].index = 0x2001; sdo[1].subindex = 0x11; sdo[1].size = 2; sdo[1].data[0] = 3;  /* allowed exception */
    cfg.startup_sdos = sdo;
    cfg.n_startup_sdos = 2;
    b = rd_open("sim://a6x1", &cfg, 1, &opt);
    CHECK(b != NULL);
    if (!b) return;
    size = 8;
    CHECK(rd_sdo_read(b, 0, 0x6065, 0, buf, &size) == RD_OK && size == 4 && buf[0] == 0x9A && buf[1] == 0x19);
    size = 8;
    CHECK(rd_sdo_read(b, 0, 0x6060, 0, buf, &size) == RD_OK && size == 1 && buf[0] == 8);
    size = 8;
    CHECK(rd_sdo_read(b, 0, 0x6061, 0, buf, &size) == RD_OK && buf[0] == 8);
    CHECK(rd_enable(b, 0, 2000) == RD_OK);
    rd_close(b);
}

static void test_motion(void)
{
    rd_bus *b = open_sim(2, 1);
    static rd_bus_snapshot s;
    rd_play_status st;
    int64_t id = 0, n = 301;
    double *x, *bad, start;
    double *cmd, *pos;
    int64_t rows;
    CHECK(b != NULL);
    if (!b) return;
    CHECK(rd_snapshot(b, &s) == RD_OK && s.in_op && s.wkc_ok && s.n_axes == 2 && s.sim);

    /* not enabled: refused */
    x = make_move(cmd_of(b, 0), 20000, 300);
    CHECK(play1(b, 0, x, n, 0.05, 0.1, &id) == RD_ERR_STATE);
    free(x);

    CHECK(rd_enable(b, 0, 2000) == RD_OK);
    CHECK(rd_snapshot(b, &s) == RD_OK && s.axes[0].enabled && !s.axes[1].enabled);
    CHECK(fabs(s.axes[0].cmd_counts - s.axes[0].pos_counts) <= 2.0); /* command latched to position */
    start = s.axes[0].cmd_counts;

    /* first sample too far from the command */
    bad = make_move(start + 5.0, 20000, 300);
    CHECK(play1(b, 0, bad, n, 0.05, 0.1, &id) == RD_ERR_REFUSED);
    free(bad);

    /* max step */
    CHECK(rd_set_max_step(b, 0, 50.0) == RD_OK);
    x = make_move(start, 200000, 300);
    CHECK(play1(b, 0, x, n, 0.05, 0.1, &id) == RD_ERR_REFUSED);
    CHECK(strstr(rd_last_error(), "max_step") != NULL);
    CHECK(rd_set_max_step(b, 0, 0.0) == RD_OK);

    /* soft limit */
    CHECK(rd_set_soft_limits(b, 0, 1, start - 1000, 1, start + 100000) == RD_OK);
    CHECK(play1(b, 0, x, n, 0.05, 0.1, &id) == RD_ERR_REFUSED);
    CHECK(strstr(rd_last_error(), "soft limit") != NULL);
    CHECK(rd_set_soft_limits(b, 0, 0, 0, 0, 0) == RD_OK);

    /* a good move: exact capture length, no gaps */
    CHECK(play1(b, 0, x, n, 0.05, 0.1, &id) == RD_OK);
    CHECK(rd_play_wait(b, id, 10000) == RD_OK);
    CHECK(rd_play_status_get(b, id, &st) == RD_OK);
    CHECK(st.state == RD_PLAY_DONE && !st.aborted);
    CHECK(st.rows == 50 + n + 100);
    CHECK(st.last_cycle - st.first_cycle + 1 == st.rows);
    CHECK(st.n_capture_slaves == 2);
    cmd = (double *)malloc((size_t)st.rows * sizeof *cmd);
    pos = (double *)malloc((size_t)st.rows * sizeof *pos);
    if (!cmd || !pos) abort();
    rows = rd_play_read(b, id, 0, cmd, pos, NULL, NULL, NULL, NULL, st.rows);
    CHECK(rows == st.rows);
    CHECK(cmd[0] == start && cmd[49] == start && cmd[50] == x[0] && cmd[51] == x[1]);
    CHECK(cmd[rows - 1] == x[n - 1]);
    CHECK(fabs(pos[rows - 1] - x[n - 1]) < 2000.0);
    free(cmd);
    free(pos);
    CHECK(rd_play_free(b, id) == RD_OK);
    CHECK(rd_play_status_get(b, id, &st) != RD_OK);
    free(x);

    /* stop_all latches, refuses motion, clear_stop releases */
    CHECK(rd_stop_all(b, "test") == RD_OK);
    CHECK(rd_snapshot(b, &s) == RD_OK);
    x = make_move(cmd_of(b, 0), 1000, 100);
    n = 101;
    CHECK(play1(b, 0, x, n, 0.0, 0.0, &id) == RD_ERR_STOPPED);
    CHECK(rd_clear_stop(b) == RD_OK);
    CHECK(play1(b, 0, x, n, 0.0, 0.0, &id) == RD_OK);
    CHECK(rd_play_wait(b, id, 10000) == RD_OK);
    free(x);

    /* capture at rest */
    {
        int32_t sl = 1;
        CHECK(rd_play(b, NULL, NULL, NULL, 0, 0.25, 0.0, &sl, 1, &id) == RD_OK);
        CHECK(rd_play_wait(b, id, 10000) == RD_OK);
        CHECK(rd_play_status_get(b, id, &st) == RD_OK && st.rows == 250 && st.n_capture_slaves == 1);
        CHECK(rd_play_read(b, id, 0, NULL, NULL, NULL, NULL, NULL, NULL, 0) < 0); /* slave 0 not captured */
    }
    CHECK(rd_disable(b, 0, 2000) == RD_OK);
    rd_close(b);
}

static void test_limit_and_fault(void)
{
    rd_bus *b = open_sim(1, 1);
    static rd_bus_snapshot s;
    rd_play_status st;
    rd_limit_input lim = {4, 1, RD_SIDE_POS, 0};
    int64_t id = 0, n = 401;
    double *x, start;
    uint8_t v[4];
    CHECK(b != NULL);
    if (!b) return;
    CHECK(rd_enable(b, 0, 2000) == RD_OK);
    start = cmd_of(b, 0);

    /* a switch at +30000..+inf on DI5, configured as the positive limit */
    CHECK(rd_set_limit_inputs(b, 0, &lim, 1) == RD_OK);
    CHECK(rd_sim_set_limit_switch(b, 0, 0, 4, start + 30000, 1e12, 1) == RD_OK);
    x = make_move(start, 100000, 400);
    CHECK(play1(b, 0, x, n, 0.02, 0.1, &id) == RD_OK);
    CHECK(rd_play_wait(b, id, 10000) == RD_OK);
    CHECK(rd_play_status_get(b, id, &st) == RD_OK && st.aborted);
    CHECK(strstr(st.abort_reason, "limit") != NULL);
    CHECK(rd_snapshot(b, &s) == RD_OK && s.stop_latched && s.stop_code == RD_STOP_LIMIT && s.axes[0].limit_pos);
    CHECK(s.axes[0].enabled && !s.axes[0].busy);
    CHECK(s.axes[0].cmd_counts > start + 30000 && s.axes[0].cmd_counts < start + 100000);
    free(x);
    CHECK(rd_clear_stop(b) == RD_OK);

    /* further into the switch: refused. Away from it: allowed. */
    start = cmd_of(b, 0);
    x = make_move(start, 5000, 200);
    n = 201;
    CHECK(play1(b, 0, x, n, 0.0, 0.05, &id) == RD_ERR_REFUSED);
    free(x);
    x = make_move(start, -40000, 300);
    n = 301;
    CHECK(play1(b, 0, x, n, 0.0, 0.05, &id) == RD_OK);
    CHECK(rd_play_wait(b, id, 10000) == RD_OK);
    CHECK(rd_play_status_get(b, id, &st) == RD_OK && !st.aborted);
    free(x);
    CHECK(rd_snapshot(b, &s) == RD_OK && !s.stop_latched && !s.axes[0].limit_pos);

    /* let the axis settle (default gains are soft), then:
     * drive-side following error (0x6065 / 0x6066) -> fault bit -> latched stop */
    CHECK(rd_play(b, NULL, NULL, NULL, 0, 1.0, 0.0, NULL, 0, &id) == RD_OK);
    CHECK(rd_play_wait(b, id, 10000) == RD_OK);
    v[0] = 200; v[1] = 0; v[2] = 0; v[3] = 0;
    CHECK(rd_sdo_write(b, 0, 0x6065, 0, v, 4) == RD_OK);
    v[0] = 5; v[1] = 0;
    CHECK(rd_sdo_write(b, 0, 0x6066, 0, v, 2) == RD_OK);
    start = cmd_of(b, 0);
    x = make_move(start, 300000, 300);
    CHECK(play1(b, 0, x, n, 0.0, 0.05, &id) == RD_OK);
    CHECK(rd_play_wait(b, id, 10000) == RD_OK);
    free(x);
    CHECK(rd_snapshot(b, &s) == RD_OK && s.stop_latched && s.stop_code == RD_STOP_DRIVE_FAULT);
    CHECK(s.axes[0].fault && !s.axes[0].enabled && (s.axes[0].statusword & 0x08));
    CHECK(rd_enable(b, 0, 500) != RD_OK);
    CHECK(rd_fault_reset(b, 0, 2000) == RD_OK);
    CHECK(rd_clear_stop(b) == RD_OK);
    v[0] = 0; v[1] = 0; v[2] = 6; v[3] = 0;
    CHECK(rd_sdo_write(b, 0, 0x6065, 0, v, 4) == RD_OK);
    CHECK(rd_enable(b, 0, 2000) == RD_OK);
    CHECK(rd_snapshot(b, &s) == RD_OK && s.axes[0].enabled && !s.axes[0].fault);

    /* SDO errors */
    {
        int size = 4;
        CHECK(rd_sdo_read(b, 0, 0x5555, 0, v, &size) == RD_ERR_SDO);
        CHECK(rd_sdo_write(b, 0, 0x6041, 0, v, 2) == RD_ERR_SDO);
        CHECK(rd_sdo_write(b, 0, 0x2001, 2, v, 4) == RD_ERR_SDO);
        CHECK(rd_sdo_read(b, 3, 0x6041, 0, v, &size) == RD_ERR_ARG);
    }
    rd_close(b); /* with the drive still enabled: close must disable it */
}

int main(void)
{
    test_library();
    test_open_refusals();
    test_startup_sdo_and_csp();
    test_motion();
    test_limit_and_fault();
    printf("%d checks, %d failed\n", g_checks, g_fail);
    return g_fail ? 1 : 0;
}
