/* SPDX-License-Identifier: GPL-3.0-or-later
 * Small OS layer: clock, sleep, threads, mutexes, atomics, real-time setup.
 * POSIX (Linux) is the real target; Win32 is best effort. */
#ifndef RD_PLATFORM_H
#define RD_PLATFORM_H

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32)
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  include <windows.h>
typedef CRITICAL_SECTION rd_mutex;
typedef HANDLE rd_thread;
#  define RD_THREAD_LOCAL __declspec(thread)
#else
#  include <pthread.h>
typedef pthread_mutex_t rd_mutex;
typedef pthread_t rd_thread;
#  define RD_THREAD_LOCAL _Thread_local
#endif

/* ---- atomics: one 64-bit integer type is all the core needs ----------- */
#if defined(_MSC_VER) && !defined(__clang__)
typedef struct rd_atomic64 { volatile LONG64 v; } rd_atomic64;
static inline int64_t rd_atomic_load(const rd_atomic64 *a)
{
    return (int64_t)InterlockedCompareExchange64((volatile LONG64 *)&a->v, 0, 0);
}
static inline void rd_atomic_store(rd_atomic64 *a, int64_t x) { InterlockedExchange64(&a->v, x); }
static inline int64_t rd_atomic_add(rd_atomic64 *a, int64_t x)
{
    return (int64_t)InterlockedExchangeAdd64(&a->v, x) + x;
}
#else
#  include <stdatomic.h>
typedef struct rd_atomic64 { _Atomic int64_t v; } rd_atomic64;
static inline int64_t rd_atomic_load(const rd_atomic64 *a)
{
    return atomic_load_explicit(&((rd_atomic64 *)a)->v, memory_order_seq_cst);
}
static inline void rd_atomic_store(rd_atomic64 *a, int64_t x)
{
    atomic_store_explicit(&a->v, x, memory_order_seq_cst);
}
static inline int64_t rd_atomic_add(rd_atomic64 *a, int64_t x)
{
    return atomic_fetch_add_explicit(&a->v, x, memory_order_seq_cst) + x;
}
#endif

int64_t rd_now_ns(void);              /* monotonic */
void rd_sleep_until_ns(int64_t t_ns); /* absolute, monotonic clock */
void rd_sleep_us(int64_t us);

int rd_mutex_init(rd_mutex *m);       /* priority inheritance where available */
void rd_mutex_destroy(rd_mutex *m);
void rd_mutex_lock(rd_mutex *m);
int rd_mutex_trylock(rd_mutex *m);    /* 1 = locked */
void rd_mutex_unlock(rd_mutex *m);

typedef void (*rd_thread_fn)(void *arg);
int rd_thread_start(rd_thread *t, rd_thread_fn fn, void *arg);
void rd_thread_join(rd_thread *t);

/* Called from inside the thread. Returns 1 if real-time scheduling was
 * obtained. On failure writes why into note. */
int rd_thread_make_realtime(int priority, int cpu, char *note, size_t note_len);
/* 1 if the process memory is locked. */
int rd_lock_memory(char *note, size_t note_len);
/* Ask the kernel to keep CPUs out of deep idle states while open (Linux
 * /dev/cpu_dma_latency). Returns a token for rd_pm_qos_release, or -1. */
int rd_pm_qos_request(void);
void rd_pm_qos_release(int token);

/* Can the network layer under SOEM be used at all? Windows: is Npcap
 * installed (1 / 0 with the reason). Always 1 elsewhere. */
int rd_packet_driver_ready(char *why, size_t len);

/* Another EtherCAT master on this machine? 1 = yes, msg says what and how to
 * free the bus. ifname may be NULL. Linux only. */
int rd_find_master_conflict(const char *ifname, char *msg, size_t len);

#endif
