/* Stand-in for lcec's cia402: scales positions, mode 8 only, no drive homing. Simulation only. */
#include <rtapi.h>
#include <rtapi_app.h>
#include <rtapi_math.h>
#include <hal.h>
MODULE_LICENSE("GPL");
static int count=1; RTAPI_MP_INT(count,"n");
typedef struct { hal_real_t pc,vc,pf,sc; hal_sint_t act,tgt,om,omd; hal_uint_t sw,cw; hal_bool_t en,home,flt,fr,sfl,shd,shg,she,sop,afr;} c_t;
static c_t*C_; static int id;
static void rd(void*a,long p){c_t*c=a;(void)p; double s=hal_get_real(c->sc); hal_set_real(c->pf,hal_get_sint(c->act)/(s?s:1));
  hal_set_bool(c->sop,(hal_get_uint(c->sw)&0x6f)==0x27);}
static void wr(void*a,long p){c_t*c=a;(void)p; double s=hal_get_real(c->sc); int e=hal_get_bool(c->en);
  hal_set_uint(c->cw,e?0x0f:0x06); hal_set_sint(c->om,8);
  hal_set_sint(c->tgt, e?(rtapi_s64)floor(hal_get_real(c->pc)*s+0.5):hal_get_sint(c->act));}
#define C(x) do{int r=(x); if(r)return r;}while(0)
int rtapi_app_main(void){ id=hal_init("cia402"); if(id<0)return id; C_=hal_malloc(sizeof(c_t)*count);
 for(int i=0;i<count;i++){c_t*c=&C_[i];
 C(hal_pin_new_real(id,HAL_IN,&c->pc,0,"cia402.%d.pos-cmd",i)); C(hal_pin_new_real(id,HAL_IN,&c->vc,0,"cia402.%d.velocity-cmd",i));
 C(hal_pin_new_real(id,HAL_OUT,&c->pf,0,"cia402.%d.pos-fb",i)); C(hal_pin_new_real(id,HAL_IO,&c->sc,1,"cia402.%d.pos-scale",i));
 C(hal_pin_new_sint(id,HAL_IN,&c->act,0,"cia402.%d.drv-actual-position",i)); C(hal_pin_new_sint(id,HAL_OUT,&c->tgt,0,"cia402.%d.drv-target-position",i));
 C(hal_pin_new_sint(id,HAL_OUT,&c->om,8,"cia402.%d.opmode",i)); C(hal_pin_new_sint(id,HAL_IN,&c->omd,8,"cia402.%d.opmode-display",i));
 C(hal_pin_new_uint(id,HAL_IN,&c->sw,0,"cia402.%d.statusword",i)); C(hal_pin_new_uint(id,HAL_OUT,&c->cw,0,"cia402.%d.controlword",i));
 C(hal_pin_new_bool(id,HAL_IN,&c->en,0,"cia402.%d.enable",i)); C(hal_pin_new_bool(id,HAL_IO,&c->home,0,"cia402.%d.home",i));
 C(hal_pin_new_bool(id,HAL_OUT,&c->flt,0,"cia402.%d.drv-fault",i)); C(hal_pin_new_bool(id,HAL_IN,&c->fr,0,"cia402.%d.fault-reset",i));
 C(hal_pin_new_bool(id,HAL_OUT,&c->sfl,0,"cia402.%d.stat-fault",i)); C(hal_pin_new_bool(id,HAL_OUT,&c->shd,0,"cia402.%d.stat-homed",i));
 C(hal_pin_new_bool(id,HAL_OUT,&c->shg,0,"cia402.%d.stat-homing",i)); C(hal_pin_new_bool(id,HAL_OUT,&c->she,0,"cia402.%d.stat-homing-error",i));
 C(hal_pin_new_bool(id,HAL_OUT,&c->sop,0,"cia402.%d.stat-op-enabled",i)); C(hal_pin_new_bool(id,HAL_IO,&c->afr,1,"cia402.%d.auto-fault-reset",i));
 char n[48]; rtapi_snprintf(n,48,"cia402.%d.read-all",i); C(hal_export_funct(n,rd,c,1,id));
 rtapi_snprintf(n,48,"cia402.%d.write-all",i); C(hal_export_funct(n,wr,c,1,id)); }
 hal_ready(id); return 0;}
void rtapi_app_exit(void){hal_exit(id);}
