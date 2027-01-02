// Runs the real, installed LinuxCNC motion modules (motmod, tpnextmod, homemod, trivkins) without HAL or
// realtime: each call to b_cycle() is one 1 ms servo cycle. HAL and RTAPI are replaced by the few functions
// those modules import. Compile once per build: the command and status structs differ between builds.
#include <dlfcn.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <map>
#include <string>
#include <vector>
#include <deque>
#include <rtapi.h>
#include <hal.h>
#include "emc/motion/motion.h"
#include "emc/motion/motion_struct.h"
#include <motion_types.h>
using std::string;
static std::map<string, void *> pins;
static std::map<string, void (*)(void *, long)> functs;
static void *shm = 0;
static std::vector<string> errs;
static int verbose = 0;
static rtapi_msg_handler_t handler;
static rtapi_s64 now_ns = 0;
static void defhandler(msg_level_t l, const char *fmt, va_list ap) { char s[600]; vsnprintf(s, sizeof s, fmt, ap); if (l <= RTAPI_MSG_ERR) errs.push_back(s); if (verbose) fputs(s, stderr); }
#define NAME char nm[256]; va_list ap; va_start(ap, fmt); vsnprintf(nm, sizeof nm, fmt, ap); va_end(ap)
extern "C" {
#define E __attribute__((visibility("default")))
E int hal_init(const char *) { return 7; }
E int hal_ready(int) { return 0; }
E int hal_exit(int) { return 0; }
E void *hal_malloc(long n) { return calloc(1, n); }
E int hal_create_thread(const char *, unsigned long) { return 1; }
E int hal_stop_threads(void) { return 0; }
E int hal_export_funct(const char *n, void (*f)(void *, long), void *, int, int, int) { functs[n] = f; return 0; }
#define MK(kind, T, C) E int hal_##kind##_new_##T(int, hal_pdir_t, hal_##T##_t *ref, rtapi_##T def, const char *fmt, ...) { \
    NAME; void *p = calloc(1, 32); *(C *)p = def; *ref = (hal_##T##_t)p; pins[nm] = p; return 0; }
MK(pin, bool, rtapi_u64) MK(pin, real, double) MK(pin, sint, rtapi_s64) MK(pin, uint, rtapi_u64)
#define MK32(k, H, T, C) E int hal_pin_new_##k(int, hal_pdir_t, H *ref, T def, const char *fmt, ...) { NAME; void *p = calloc(1, 32); *(C *)p = def; *ref = (H)p; pins[nm] = p; return 0; }
MK32(ui32, hal_uint_t, rtapi_u32, rtapi_u64) MK32(si32, hal_sint_t, rtapi_s32, rtapi_s64)
MK(param, bool, rtapi_u64) MK(param, real, double) MK(param, sint, rtapi_s64) MK(param, uint, rtapi_u64)
E int rtapi_shmem_new(int, int, unsigned long n) { shm = calloc(1, n + 4096); return 1; }
E int rtapi_shmem_getptr(int, void **p) { *p = shm; return 0; }
E int rtapi_shmem_delete(int, int) { return 0; }
E long long int rtapi_get_time(void) { return now_ns; }
E int rtapi_get_msg_level(void) { return 1; }
E int rtapi_set_msg_level(int) { return 0; }
E rtapi_msg_handler_t rtapi_get_msg_handler(void) { return handler ? handler : defhandler; }
E void rtapi_set_msg_handler(rtapi_msg_handler_t h) { handler = h; }
E void rtapi_print(const char *fmt, ...) { if (!verbose) return; va_list a; va_start(a, fmt); vfprintf(stderr, fmt, a); va_end(a); }
E void rtapi_print_msg(msg_level_t l, const char *fmt, ...) {
    if (l > RTAPI_MSG_ERR) return;
    char s[512]; va_list a; va_start(a, fmt); vsnprintf(s, sizeof s, fmt, a); va_end(a); errs.push_back(s);
    if (verbose) fputs(s, stderr); }
E int rtapi_snprintf(char *b, unsigned long n, const char *fmt, ...) { va_list a; va_start(a, fmt); int r = vsnprintf(b, n, fmt, a); va_end(a); return r; }
}
static emcmot_struct_t *S; static emcmot_command_t *C; static emcmot_status_t *T; static emcmot_config_t *G; static emcmot_error_t *ER;
static void (*ctl)(void *, long), (*cmdh)(void *, long);
static int num = 0;
static long PERIOD = 1000000;
static void *load(const string &f, std::map<string, int> ip, std::map<string, const char *> sp) {
    void *h = dlopen(f.c_str(), RTLD_NOW | RTLD_GLOBAL);
    if (!h) { fprintf(stderr, "%s\n", dlerror()); exit(3); }
    for (auto &k : ip) { int **a = (int **)dlsym(h, ("rtapi_info_address_" + k.first).c_str()); if (!a) { fprintf(stderr, "no param %s\n", k.first.c_str()); exit(3); }
        const char **ty = (const char **)dlsym(h, ("rtapi_info_type_" + k.first).c_str());
        if (strchr(*ty, 'l')) **(long **)a = k.second; else **a = k.second; }
    for (auto &k : sp) { char ***a = (char ***)dlsym(h, ("rtapi_info_address_" + k.first).c_str()); if (!a) { fprintf(stderr, "no param %s\n", k.first.c_str()); exit(3); } **a = (char *)k.second; }
    int (*m)(void) = (int (*)(void))dlsym(h, "rtapi_app_main");
    if (m && m() < 0) { fprintf(stderr, "app_main %s failed\n", f.c_str()); exit(3); }
    return h;
}
#define REC 30
static std::vector<double> rec; static int recording = 1;
extern "C" void *b_pin(const char *n);
static int fb_mode = 1; static double lagbuf[9][64]; static int lagn = 0, lagi = 0; static double lagtau = 0, lagx[9]; static int laginit = 0;
// simple spindle: rpm follows spindle.0.speed-out through an acceleration limit, drives revs, speed-in, at-speed, index
static int sp_on = 0; static double sp_rps = 0, sp_revs = 0, sp_acc = 50, sp_idx = 0, sp_noise = 0; static unsigned sp_cpr = 4096; static double sp_scale_load = 1;
extern "C" {
E void *b_pin(const char *n);
E void b_fbmode(int m, double tau) { fb_mode = m; lagtau = tau; laginit = 0; }
E void b_spin(int on, double acc, int cpr) { sp_on = on; sp_acc = acc; sp_cpr = cpr; }
E void b_spload(double f) { sp_scale_load = f; }
E double b_sprps() { return sp_rps; }
E void b_verbose(int v) { verbose = v; }
E void *b_pin(const char *n) { auto i = pins.find(n); return i == pins.end() ? 0 : i->second; }
E void b_setreal(const char *n, double v) { *(double *)b_pin(n) = v; }
E void b_setbit(const char *n, int v) { *(rtapi_u64 *)b_pin(n) = v ? 1 : 0; }
E void b_setint(const char *n, long long v) { *(rtapi_s64 *)b_pin(n) = v; }
E double b_getreal(const char *n) { return *(double *)b_pin(n); }
E long long b_getint(const char *n) { return *(rtapi_s64 *)b_pin(n); }
// the next command, as task writes it; taken at once by the command handler
static int send() { C->commandNum = ++num; cmdh(0, PERIOD); return T->commandStatus; }
static std::vector<double *> mcmd, mfb;
E int b_init(const char *rtlib, int joints) {
    string d = string(rtlib) + "/";
    load(d + "trivkins.so", {}, {{"coordinates", "XYZA"}});
    load(d + "tpnextmod.so", {}, {});
    load(d + "homemod.so", {}, {});
    load(d + "motmod.so", {{"servo_period_nsec", 1000000}, {"num_joints", joints}, {"num_spindles", 1}}, {});
    S = (emcmot_struct_t *)shm; C = &S->command; T = &S->status; G = &S->config; ER = &S->error;
    ctl = functs["motion-controller"]; cmdh = functs["motion-command-handler"];
    memset(C, 0, sizeof *C);
    mcmd.clear(); mfb.clear();   /* pins of an earlier instance */
    return ctl && cmdh ? 0 : -1;
}
E void b_cycle(int n) {
    int nj = G->numJoints;
    if ((int)mcmd.size() != nj) { mcmd.clear(); mfb.clear(); for (int j = 0; j < nj; j++) { char b[64]; snprintf(b, 64, "joint.%d.motor-pos-cmd", j); mcmd.push_back((double *)b_pin(b)); snprintf(b, 64, "joint.%d.motor-pos-fb", j); mfb.push_back((double *)b_pin(b)); } }
    while (n-- > 0) {
        if (fb_mode == 1) for (int j = 0; j < nj; j++) *mfb[j] = *mcmd[j];
        if (fb_mode == 2) for (int j = 0; j < nj; j++) { if (!laginit) lagx[j] = *mcmd[j]; lagx[j] += (*mcmd[j] - lagx[j]) * (0.001 / lagtau); *mfb[j] = lagx[j]; if (j == nj - 1) laginit = 1; }
        if (sp_on) {
            double want = *(double *)b_pin("spindle.0.speed-out") / 60. * sp_scale_load, d = want - sp_rps, mx = sp_acc * 0.001;
            sp_rps += d > mx ? mx : d < -mx ? -mx : d;
            double before = sp_revs; sp_revs += sp_rps * 0.001; 
            rtapi_u64 *ie = (rtapi_u64 *)b_pin("spindle.0.index-enable");
            double a = before - sp_idx, b = sp_revs - sp_idx;
            if (*ie && sp_rps != 0 && floor(a) != floor(b)) { sp_idx += sp_rps > 0 ? floor(b) : ceil(b); *ie = 0; }
            double sgn = 1; // encoder counts signed turns
            *(double *)b_pin("spindle.0.revs") = sgn * floor((sp_revs - sp_idx) * sp_cpr) / sp_cpr;
            *(double *)b_pin("spindle.0.speed-in") = sp_rps;
            *(rtapi_u64 *)b_pin("spindle.0.at-speed") = fabs(d) < 0.02 * fabs(want) + 0.01;
        }
        now_ns += PERIOD;
        cmdh(0, PERIOD); ctl(0, PERIOD);
        if (recording) { double r[REC]; r[0] = T->carte_pos_cmd.tran.x; r[1] = T->carte_pos_cmd.tran.y; r[2] = T->carte_pos_cmd.tran.z; r[3] = T->carte_pos_cmd.a;
            for (int j = 0; j < 4; j++) r[4 + j] = *mcmd[j];
            r[8] = T->id; r[9] = T->depth; r[10] = T->current_vel; r[11] = T->motionFlag; r[12] = T->distance_to_go; r[13] = T->motionType;
            r[14] = T->probeTripped; r[15] = T->probing; r[16] = T->probedPos.tran.x; r[17] = T->probedPos.tran.y; r[18] = T->probedPos.tran.z;
            r[19] = T->motion_state; r[20] = T->net_feed_scale; r[21] = T->current_acc; r[22] = T->current_jerk; r[23] = T->paused; r[24] = sp_revs - sp_idx; r[25] = sp_rps; r[26] = T->commandStatus; r[27] = T->net_feed_scale; r[28] = (T->motionFlag & EMCMOT_MOTION_INPOS_BIT) != 0; r[29] = *(rtapi_u64 *)b_pin("motion.digital-out-00");
            rec.insert(rec.end(), r, r + REC); }
    }
}
E long b_reclen() { return rec.size() / REC; }
E void b_recget(double *out) { memcpy(out, rec.data(), rec.size() * sizeof(double)); }
E void b_recclear() { rec.clear(); }
E void b_record(int on) { recording = on; }
E int b_nerr() { return errs.size(); }
E const char *b_err(int i) { return errs[i].c_str(); }
E int b_depth() { return T->depth; }
E int b_inpos() { return (T->motionFlag & EMCMOT_MOTION_INPOS_BIT) != 0; }
E int b_state() { return T->motion_state; }
E int b_planner() { return T->planner_type; }
E void b_pos(double *o) { o[0] = T->carte_pos_cmd.tran.x; o[1] = T->carte_pos_cmd.tran.y; o[2] = T->carte_pos_cmd.tran.z; o[3] = T->carte_pos_cmd.a; }
E void b_period(long p) { PERIOD = p; }
E int b_simple(int code) { C->command = (cmd_code_t)code; return send(); }
E int b_code(const char *n) {
#define K(x) if (!strcmp(n, #x)) return EMCMOT_##x;
    K(ABORT) K(ENABLE) K(DISABLE) K(PAUSE) K(RESUME) K(STEP) K(FREE) K(COORD) K(TELEOP) K(REVERSE) K(FORWARD) K(CLEAR_PROBE_FLAGS) return -1; }
E int b_scale(int what, double s, int mode) { // 0 feed 1 rapid 2 FS_ENABLE 3 FH_ENABLE
    static const cmd_code_t c[] = {EMCMOT_FEED_SCALE, EMCMOT_RAPID_SCALE, EMCMOT_FS_ENABLE, EMCMOT_FH_ENABLE};
    C->command = c[what]; C->scale = s; C->mode = mode; return send(); }
E int b_limits(int j, double lo, double hi, double v, double a, double jk, int angular) {
    int r = 0; C->joint = j; C->axis = j;
    C->minLimit = lo; C->maxLimit = hi; C->vel = v; C->acc = a; C->jerk = jk; C->flags = angular;
    cmd_code_t c[] = {EMCMOT_SET_JOINT_POSITION_LIMITS, EMCMOT_SET_JOINT_VEL_LIMIT, EMCMOT_SET_JOINT_ACC_LIMIT, EMCMOT_SET_JOINT_JERK_LIMIT,
        EMCMOT_SET_AXIS_POSITION_LIMITS, EMCMOT_SET_AXIS_VEL_LIMIT, EMCMOT_SET_AXIS_ACC_LIMIT, EMCMOT_SET_AXIS_JERK_LIMIT};
    for (auto x : c) { C->command = x; C->ext_offset_vel = 0; C->ext_offset_acc = 0; r |= send(); }
    C->command = EMCMOT_SET_AXIS_LOCKING_JOINT; C->joint = -1; r |= send(); C->joint = j;
    C->command = EMCMOT_SET_JOINT_MAX_FERROR; C->maxFerror = 1270; r |= send();
    C->command = EMCMOT_SET_JOINT_MIN_FERROR; C->minFerror = 254; r |= send();
    C->command = EMCMOT_JOINT_ACTIVATE; r |= send();
    C->command = EMCMOT_SET_JOINT_HOMING_PARAMS; C->offset = 0; C->home = 0; C->home_final_vel = 0; C->search_vel = 0; C->latch_vel = 0; C->flags = 0; C->home_sequence = j; C->volatile_home = 0; r |= send();
    return r; }
E int b_axjerk(int j, double jk) { C->axis = j; C->joint = j; C->jerk = jk; C->command = EMCMOT_SET_AXIS_JERK_LIMIT; int r = send(); C->command = EMCMOT_SET_JOINT_JERK_LIMIT; return r | send(); }
E int b_axtype(int j, int ang) {
    C->command = EMCMOT_SET_AXIS_TYPE; C->axis = j; C->flags = ang; return send(); }
E int b_traj(double v, double a, double jk, int type) {
    C->command = EMCMOT_SET_VEL; C->vel = v; C->ini_maxvel = v; send();
    C->command = EMCMOT_SET_VEL_LIMIT; C->vel = v; send();
    C->command = EMCMOT_SET_ACC; C->acc = a; send();
    C->command = EMCMOT_SET_JERK; C->jerk = jk; send();
    C->command = EMCMOT_SET_PLANNER_TYPE; C->planner_type = type; return send(); }
E int b_jerk(double jk) { C->command = EMCMOT_SET_JERK; C->jerk = jk; return send(); }
E int b_type(int t) { C->command = EMCMOT_SET_PLANNER_TYPE; C->planner_type = t; return send(); }
E int b_opts(double maxfeed, double chain_angle, double chain_len, double hump) {
    C->command = EMCMOT_SET_MAX_FEED_OVERRIDE; C->maxFeedScale = maxfeed; send();
    C->command = EMCMOT_SETUP_TP_OPTIONS; C->singularStop = 1; C->singularFloor = 0.001; C->speedHumpTime = hump;
#ifdef HAVE_CHAIN
    C->chainAngle = chain_angle; C->chainLength = chain_len;
#endif
    return send(); }
E int b_arcblend() { C->command = EMCMOT_SETUP_ARC_BLENDS; C->arcBlendEnable = 1; C->arcBlendFallbackEnable = 0; C->arcBlendOptDepth = 50; C->arcBlendGapCycles = 4; C->arcBlendRampFreq = 100; C->arcBlendTangentKinkRatio = 0.1; return send(); }
E int b_njoints(int n) { C->command = EMCMOT_SET_NUM_JOINTS; C->joint = n; return send(); }
E int b_home(int j) { C->command = EMCMOT_JOINT_HOME; C->joint = j; return send(); }
E int b_term(int cond, double tol) { C->command = EMCMOT_SET_TERM_COND; C->termCond = cond; C->tolerance = tol; return send(); }
E int b_line(int id, const double *e, int type, double vel, double maxvel, double acc, double jk, double vscale, int probe) {
    memset(&C->pos, 0, sizeof C->pos);
    C->command = probe >= 0 ? EMCMOT_PROBE : EMCMOT_SET_LINE; C->probe_type = probe >= 0 ? probe : 0;
    C->pos.tran.x = e[0]; C->pos.tran.y = e[1]; C->pos.tran.z = e[2]; C->pos.a = e[3];
    C->id = id; C->motion_type = type; C->vel = vel; C->ini_maxvel = maxvel; C->acc = acc; C->ini_maxjerk = jk; C->vlimit_scale = vscale; C->turn = -1;
    memset(&C->tag, 0, sizeof C->tag); return send(); }
E int b_arc(int id, const double *e, const double *c, const double *n, int turn, double vel, double maxvel, double acc, double jk) {
    memset(&C->pos, 0, sizeof C->pos);
    C->command = EMCMOT_SET_CIRCLE; C->pos.tran.x = e[0]; C->pos.tran.y = e[1]; C->pos.tran.z = e[2]; C->pos.a = e[3];
    C->center.x = c[0]; C->center.y = c[1]; C->center.z = c[2]; C->normal.x = n[0]; C->normal.y = n[1]; C->normal.z = n[2];
    C->turn = turn; C->id = id; C->motion_type = EMC_MOTION_TYPE_ARC; C->vel = vel; C->ini_maxvel = maxvel; C->acc = acc; C->ini_maxjerk = jk; C->vlimit_scale = 1;
    memset(&C->tag, 0, sizeof C->tag); return send(); }
E int b_sync(double upr, int velmode) { C->command = EMCMOT_SET_SPINDLESYNC; C->spindle = 0; C->spindlesync = upr; C->flags = velmode; C->angular_offset_degrees = 0; return send(); }
E int b_tap(int id, const double *e, double vel, double maxvel, double acc, double jk, double scale) {
    memset(&C->pos, 0, sizeof C->pos); C->command = EMCMOT_RIGID_TAP; C->pos.tran.x = e[0]; C->pos.tran.y = e[1]; C->pos.tran.z = e[2]; C->pos.a = e[3];
    C->id = id; C->vel = vel; C->ini_maxvel = maxvel; C->acc = acc; C->ini_maxjerk = jk; C->scale = scale; return send(); }
E int b_spindle(double rpm) { C->command = rpm != 0 ? EMCMOT_SPINDLE_ON : EMCMOT_SPINDLE_OFF; C->spindle = 0; C->vel = rpm; C->state = rpm != 0; C->wait_for_spindle_at_speed = 1; C->ini_maxvel = 0; C->acc = 0; return send(); }
E int b_spparam(double mx) { C->command = EMCMOT_SET_SPINDLE_PARAMS; C->spindle = 0; C->maxLimit = mx; C->minLimit = -mx; C->max_neg_speed = 0; C->min_pos_speed = 0; C->home = 0; C->home_sequence = 0; C->search_vel = 0; C->offset = 100; return send(); }
E int b_af(int on) { C->command = EMCMOT_AF_ENABLE; C->flags = on; return send(); }
E int b_ssen(int mode) { C->command = EMCMOT_SS_ENABLE; C->mode = mode; C->spindle = 0; return send(); }
E int b_dout(int idx, int now, int start) { C->command = EMCMOT_SET_DOUT; C->now = now; C->out = idx; C->start = start; C->end = start; return send(); }
E int b_jog(int inc, int axis, double off, double vel, int teleop) {
    C->command = inc ? EMCMOT_JOG_INCR : EMCMOT_JOG_CONT; C->joint = teleop ? -1 : axis; C->axis = teleop ? axis : -1; C->offset = off; C->vel = vel; return send(); }
E int b_jogstop(int axis, int teleop) { C->command = EMCMOT_JOG_ABORT; C->joint = teleop ? -1 : axis; C->axis = teleop ? axis : -1; return send(); }
}
