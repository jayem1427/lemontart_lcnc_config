/* SPDX-License-Identifier: GPL-3.0-or-later */
#if !defined(_WIN32)
#  define _GNU_SOURCE
#endif
#include "rd_platform.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void note_set(char *note, size_t len, const char *text)
{
    if (note && len) {
        size_t have = strlen(note);
        if (have && have + 2 < len) {
            note[have++] = ';';
            note[have++] = ' ';
            note[have] = 0;
        }
        if (have < len) {
            strncpy(note + have, text, len - have - 1);
            note[len - 1] = 0;
        }
    }
}

#if defined(_WIN32)
/* ------------------------------------------------------------------ Win32 */
#  include <mmsystem.h>

static LARGE_INTEGER g_qpf;
static int64_t qpc_ns(void)
{
    LARGE_INTEGER c;
    if (g_qpf.QuadPart == 0) QueryPerformanceFrequency(&g_qpf);
    QueryPerformanceCounter(&c);
    return (int64_t)((c.QuadPart / g_qpf.QuadPart) * 1000000000LL +
                     (c.QuadPart % g_qpf.QuadPart) * 1000000000LL / g_qpf.QuadPart);
}

int64_t rd_now_ns(void) { return qpc_ns(); }

void rd_sleep_until_ns(int64_t t_ns)
{
    /* Sleep coarse, then spin the last stretch: Windows timers are ~0.5-1 ms. */
    for (;;) {
        int64_t left = t_ns - qpc_ns();
        if (left <= 0) return;
        if (left > 2000000) Sleep((DWORD)((left - 1500000) / 1000000));
        else if (left > 200000) Sleep(0);
        else YieldProcessor();
    }
}

void rd_sleep_us(int64_t us)
{
    if (us <= 0) return;
    rd_sleep_until_ns(qpc_ns() + us * 1000);
}

int rd_mutex_init(rd_mutex *m) { InitializeCriticalSection(m); return 0; }
void rd_mutex_destroy(rd_mutex *m) { DeleteCriticalSection(m); }
void rd_mutex_lock(rd_mutex *m) { EnterCriticalSection(m); }
int rd_mutex_trylock(rd_mutex *m) { return TryEnterCriticalSection(m) ? 1 : 0; }
void rd_mutex_unlock(rd_mutex *m) { LeaveCriticalSection(m); }

struct tramp { rd_thread_fn fn; void *arg; };
static DWORD WINAPI tramp_fn(LPVOID p)
{
    struct tramp t = *(struct tramp *)p;
    free(p);
    t.fn(t.arg);
    return 0;
}

int rd_thread_start(rd_thread *t, rd_thread_fn fn, void *arg)
{
    struct tramp *tr = (struct tramp *)malloc(sizeof *tr);
    if (!tr) return -1;
    tr->fn = fn;
    tr->arg = arg;
    *t = CreateThread(NULL, 0, tramp_fn, tr, 0, NULL);
    if (!*t) { free(tr); return -1; }
    return 0;
}

void rd_thread_join(rd_thread *t)
{
    WaitForSingleObject(*t, INFINITE);
    CloseHandle(*t);
}

int rd_thread_make_realtime(int priority, int cpu, char *note, size_t note_len)
{
    if (cpu >= 0 && cpu < 64) SetThreadAffinityMask(GetCurrentThread(), ((DWORD_PTR)1) << cpu);
    if (priority <= 0) {
        note_set(note, note_len, "real-time priority not requested");
        return 0;
    }
    timeBeginPeriod(1);
    SetPriorityClass(GetCurrentProcess(), HIGH_PRIORITY_CLASS);
    if (!SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL)) {
        note_set(note, note_len, "could not raise thread priority");
        return 0;
    }
    note_set(note, note_len, "Windows is not real time: expect jitter, use a 2-4 ms cycle");
    return 0;
}

int rd_lock_memory(char *note, size_t note_len)
{
    note_set(note, note_len, "memory locking not available on Windows");
    return 0;
}

int rd_pm_qos_request(void) { return -1; }
void rd_pm_qos_release(int token) { (void)token; }
int rd_find_master_conflict(const char *ifname, char *msg, size_t len)
{
    (void)ifname;
    if (msg && len) msg[0] = 0;
    return 0;
}

/* wpcap.dll and Packet.dll are delay-loaded (core/CMakeLists.txt) so the
 * simulator works on a PC without Npcap. Nothing may call into SOEM's
 * network layer unless this says the DLLs are there: a delay-load failure is
 * a structured exception, not an error code. */
int rd_packet_driver_ready(char *why, size_t len)
{
    static int state; /* 0 unknown, 1 present, 2 missing */
    if (state == 0) {
        HMODULE a = LoadLibraryA("wpcap.dll");
        HMODULE b = a ? LoadLibraryA("Packet.dll") : NULL;
        state = (a && b) ? 1 : 2; /* kept loaded on purpose */
    }
    if (state == 1) return 1;
    note_set(why, len, "Npcap is not installed (wpcap.dll / Packet.dll not found). Install Npcap from npcap.com "
                       "to talk to real drives; the simulator works without it");
    return 0;
}

#else
/* ------------------------------------------------------------------ POSIX */
#  include <errno.h>
#  include <fcntl.h>
#  include <sched.h>
#  include <sys/mman.h>
#  include <time.h>
#  include <unistd.h>

int64_t rd_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

void rd_sleep_until_ns(int64_t t_ns)
{
    struct timespec ts;
    ts.tv_sec = (time_t)(t_ns / 1000000000LL);
    ts.tv_nsec = (long)(t_ns % 1000000000LL);
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {
    }
}

void rd_sleep_us(int64_t us)
{
    if (us <= 0) return;
    rd_sleep_until_ns(rd_now_ns() + us * 1000);
}

int rd_mutex_init(rd_mutex *m)
{
    pthread_mutexattr_t a;
    int rc;
    if (pthread_mutexattr_init(&a) != 0) return -1;
#  if defined(_POSIX_THREAD_PRIO_INHERIT) && _POSIX_THREAD_PRIO_INHERIT > 0
    (void)pthread_mutexattr_setprotocol(&a, PTHREAD_PRIO_INHERIT);
#  endif
    rc = pthread_mutex_init(m, &a);
    pthread_mutexattr_destroy(&a);
    return rc == 0 ? 0 : -1;
}
void rd_mutex_destroy(rd_mutex *m) { pthread_mutex_destroy(m); }
void rd_mutex_lock(rd_mutex *m) { pthread_mutex_lock(m); }
int rd_mutex_trylock(rd_mutex *m) { return pthread_mutex_trylock(m) == 0 ? 1 : 0; }
void rd_mutex_unlock(rd_mutex *m) { pthread_mutex_unlock(m); }

struct tramp { rd_thread_fn fn; void *arg; };
static void *tramp_fn(void *p)
{
    struct tramp t = *(struct tramp *)p;
    free(p);
    t.fn(t.arg);
    return NULL;
}

int rd_thread_start(rd_thread *t, rd_thread_fn fn, void *arg)
{
    struct tramp *tr = (struct tramp *)malloc(sizeof *tr);
    pthread_attr_t a;
    int rc;
    if (!tr) return -1;
    tr->fn = fn;
    tr->arg = arg;
    if (pthread_attr_init(&a) != 0) { free(tr); return -1; }
    (void)pthread_attr_setstacksize(&a, 512 * 1024);
    rc = pthread_create(t, &a, tramp_fn, tr);
    pthread_attr_destroy(&a);
    if (rc != 0) { free(tr); return -1; }
    return 0;
}

void rd_thread_join(rd_thread *t) { pthread_join(*t, NULL); }

int rd_thread_make_realtime(int priority, int cpu, char *note, size_t note_len)
{
    int ok = 0;
#  if defined(__linux__)
    if (cpu >= 0 && cpu < CPU_SETSIZE) {
        cpu_set_t set;
        CPU_ZERO(&set);
        CPU_SET(cpu, &set);
        if (pthread_setaffinity_np(pthread_self(), sizeof set, &set) != 0)
            note_set(note, note_len, "could not pin the cyclic thread to the requested CPU");
    }
#  else
    (void)cpu;
#  endif
    if (priority > 0) {
        struct sched_param sp;
        int rc;
        memset(&sp, 0, sizeof sp);
        if (priority > 99) priority = 99;
        sp.sched_priority = priority;
        rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
        if (rc == 0) {
            ok = 1;
        } else {
            note_set(note, note_len,
                     rc == EPERM ? "no permission for SCHED_FIFO (needs CAP_SYS_NICE or an rtprio limit): "
                                   "running with normal priority"
                                 : "SCHED_FIFO refused: running with normal priority");
        }
    } else {
        note_set(note, note_len, "real-time priority not requested");
    }
    return ok;
}

int rd_lock_memory(char *note, size_t note_len)
{
    if (mlockall(MCL_CURRENT | MCL_FUTURE) == 0) return 1;
    note_set(note, note_len, "mlockall failed (needs CAP_IPC_LOCK or a memlock limit): memory not locked");
    return 0;
}

int rd_pm_qos_request(void)
{
#  if defined(__linux__)
    int fd = open("/dev/cpu_dma_latency", O_WRONLY | O_CLOEXEC);
    if (fd >= 0) {
        int32_t zero = 0;
        if (write(fd, &zero, sizeof zero) != (ssize_t)sizeof zero) {
            close(fd);
            return -1;
        }
    }
    return fd;
#  else
    return -1;
#  endif
}

void rd_pm_qos_release(int token)
{
    if (token >= 0) close(token);
}

int rd_packet_driver_ready(char *why, size_t len)
{
    (void)why;
    (void)len;
    return 1; /* raw sockets are part of the kernel */
}

/* ---- another EtherCAT master on this machine --------------------------- */
#  if defined(__linux__)
#    include <dirent.h>
#    include <stdio.h>
#    include <stdlib.h>
#    include <string.h>
#    include <sys/stat.h>

static void cat(char *msg, size_t len, const char *text)
{
    size_t n = strlen(msg);
    if (n + 1 < len) snprintf(msg + n, len - n, "%s", text);
}

/* RINGDOWN_SYSROOT lets the tests point this at a fake /sys and /dev. */
int rd_find_master_conflict(const char *ifname, char *msg, size_t len)
{
    const char *root = getenv("RINGDOWN_SYSROOT");
    char path[512], link[512], found[400], native[64];
    struct stat st;
    DIR *d;
    int master = 0, dev = 0, n_found = 0, sim;
    ssize_t k;

    if (msg && len) msg[0] = 0;
    sim = ifname && strncmp(ifname, "sim://", 6) == 0;
    if (sim) return 0;
    if (!root) root = "";
    found[0] = 0;
    native[0] = 0;

    snprintf(path, sizeof path, "%s/sys/module", root);
    d = opendir(path);
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (strncmp(e->d_name, "ec_", 3) != 0) continue;
            if (strcmp(e->d_name, "ec_master") == 0) {
                master = 1;
            } else if (!native[0]) {
                /* ec_e1000e, ec_igb, ec_r8169, ec_generic, ...: IgH device drivers */
                snprintf(native, sizeof native, "%.60s", e->d_name);
            }
        }
        closedir(d);
    }
    snprintf(path, sizeof path, "%s/dev/EtherCAT0", root);
    dev = stat(path, &st) == 0;
    if (ifname && ifname[0] && !strchr(ifname, '/')) {
        snprintf(path, sizeof path, "%s/sys/class/net/%.100s/device/driver", root, ifname);
        k = readlink(path, link, sizeof link - 1);
        if (k > 0) {
            const char *base;
            link[k] = 0;
            base = strrchr(link, '/');
            base = base ? base + 1 : link;
            if (strncmp(base, "ec_", 3) == 0 && !native[0]) snprintf(native, sizeof native, "%.60s", base);
        }
    }
    if (!master && !dev && !native[0]) return 0;
    if (!msg || !len) return 1;

    if (master) {
        cat(found, sizeof found, "the IgH master module ec_master is loaded");
        n_found++;
    }
    if (native[0]) {
        cat(found, sizeof found, n_found ? "; " : "");
        cat(found, sizeof found, "its network driver ");
        cat(found, sizeof found, native);
        cat(found, sizeof found, strcmp(native, "ec_generic") == 0 ? " is loaded" : " holds the network card");
        n_found++;
    }
    if (dev) {
        cat(found, sizeof found, n_found ? "; " : "");
        cat(found, sizeof found, "/dev/EtherCAT0 exists");
    }
    snprintf(msg, len,
             "Another EtherCAT master (IgH, the one LinuxCNC uses) has the bus: %s. Only one master can drive a "
             "network card, so Ringdown will not touch it. Close LinuxCNC, then run: sudo systemctl stop ethercat",
             found);
    if (native[0] && strcmp(native, "ec_generic") != 0) {
        cat(msg, len, " (that unloads ");
        cat(msg, len, native);
        cat(msg, len, " and gives the card back to its normal driver; while ");
        cat(msg, len, native);
        cat(msg, len, " is loaded the card is not listed as a network interface at all. If it is still "
                      "missing afterwards: sudo modprobe ");
        cat(msg, len, native + 3);
        cat(msg, len, ")");
    }
    cat(msg, len, ". To go back to LinuxCNC, close Ringdown and run: sudo systemctl start ethercat");
    return 1;
}
#  else
int rd_find_master_conflict(const char *ifname, char *msg, size_t len)
{
    (void)ifname;
    if (msg && len) msg[0] = 0;
    return 0;
}
#  endif
#endif
