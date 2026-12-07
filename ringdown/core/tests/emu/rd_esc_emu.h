/* SPDX-License-Identifier: GPL-3.0-or-later
 * Test-only emulated EtherCAT segment: N CiA402 drives behind one fake
 * network socket. See rd_esc_emu.c. Not part of libringdown_rt. */
#ifndef RD_ESC_EMU_H
#define RD_ESC_EMU_H

#include <stdint.h>

#define RD_EMU_MAX_SLAVES 8

typedef struct rd_emu_stats {
    int64_t frames;             /* frames the master sent */
    int64_t dropped_frames;     /* frames the emulator swallowed on request */
    int64_t pd_frames;          /* frames carrying process data (LRW/LRD/LWR) */
    int64_t pd_gap_max_ns;      /* longest time between two process-data frames with every drive in OP */
    int64_t pd_late;            /* such gaps longer than 1.5 x the SYNC0 cycle */
    int64_t mbx_datagrams;      /* mailbox writes, mailbox reads, repeat requests and mailbox status reads */
    int64_t mbx_from_pd_thread; /* of those, how many came from the thread that sends process data */
    int64_t sdo_requests;       /* CoE SDO requests the drives processed */
    int64_t sdo_repeats;        /* replies sent again after a repeat request */
    int64_t wd_trips;           /* drives that left OP because process data stopped */
    int64_t pd_thread_id;       /* kernel thread id of the process-data sender, 0 = none yet */
    int32_t n_slaves;
    int32_t socket_open;
    int32_t al_state[RD_EMU_MAX_SLAVES];  /* AL status incl. the error bit 0x10 */
    int32_t al_code[RD_EMU_MAX_SLAVES];   /* AL status code */
    int32_t cia_state[RD_EMU_MAX_SLAVES]; /* 0 switch on disabled, 1 ready, 2 switched on, 3 operation enabled, 4 fault */
    int32_t controlword[RD_EMU_MAX_SLAVES];
    int32_t target[RD_EMU_MAX_SLAVES];
    int32_t position[RD_EMU_MAX_SLAVES];
    int32_t sync0_active[RD_EMU_MAX_SLAVES];
    int32_t sync0_cycle_ns[RD_EMU_MAX_SLAVES];
    int32_t sync0_shift_ns[RD_EMU_MAX_SLAVES]; /* SYNC0 start time modulo its cycle */
    int32_t max_target_step[RD_EMU_MAX_SLAVES]; /* largest |target change| between two frames while enabled */
    int32_t enables[RD_EMU_MAX_SLAVES];   /* times the drive entered operation enabled */
} rd_emu_stats;

enum { RD_EMU_DROP_PD = 0, RD_EMU_DROP_MBX_REPLY = 1, RD_EMU_DROP_MBX_REQUEST = 2 };

#define RD_EMU_API __attribute__((visibility("default")))

/* Back to defaults: 4 drives, no faults. Call before opening "emu0". */
RD_EMU_API void rd_emu_reset(int n_slaves);
/* slave -1 = all. Names: fmmu_count, ignore_pdo_remap, refuse_safeop,
 * require_sync0, watchdog_ms, di, position, fault, sdo_silent_index,
 * clear_stats. Returns 0, or -1 for an unknown name. */
RD_EMU_API int rd_emu_set(int slave, const char *name, int64_t value);
/* Lose the next `count` frames of one kind (RD_EMU_DROP_*). */
RD_EMU_API void rd_emu_drop(int kind, int count);
RD_EMU_API void rd_emu_get_stats(rd_emu_stats *out);
RD_EMU_API int rd_emu_stats_size(void);

#endif
