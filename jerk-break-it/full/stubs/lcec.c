/* Stand-in for linuxcnc-ethercat's lcec: 4 perfect drives that follow the command one cycle later.
   Same pin names as ethercat_mill.hal uses. Simulation only. */
#include <rtapi.h>
#include <rtapi_app.h>
#include <hal.h>
MODULE_LICENSE("GPL");
typedef struct {
  hal_sint_t pos_fb,pos_cmd,ferr,torque,vel; hal_uint_t status,ctrl; hal_sint_t opmode,opdisp;
  hal_sint_t hm,hcalc,hoff; hal_uint_t hf,hs,ha; hal_bool_t oper; hal_bool_t di[6];
} dr_t;
typedef struct { dr_t d[4]; hal_bool_t allop; hal_sint_t pllerr; hal_uint_t pllres; hal_real_t tripz; hal_bool_t setter; } dat_t;
static dat_t *D; static int id;
/* the toolsetter trips while the Z motor is below sim-trip-z (mm) */
static void rd(void*a,long p){(void)a;(void)p; if(hal_get_bool(D->setter)) hal_set_bool(D->d[1].di[5], hal_get_sint(D->d[2].pos_fb)/13107.2 < hal_get_real(D->tripz));
  for(int i=0;i<4;i++){dr_t*d=&D->d[i];
    int on=(hal_get_uint(d->ctrl)&0xf)==0xf;
    hal_set_uint(d->status,on?0x27:0x21);
    hal_set_sint(d->opdisp,hal_get_sint(d->opmode));
    if(on){ long o=hal_get_sint(d->pos_fb),n=hal_get_sint(d->pos_cmd); hal_set_sint(d->pos_fb,n); hal_set_sint(d->vel,(n-o)*1000);} else hal_set_sint(d->vel,0);
  }}
static void wr(void*a,long p){(void)a;(void)p;}
static void act(void*a,long p){(void)a;(void)p;}
#define C(x) do{int r=(x); if(r){rtapi_print_msg(RTAPI_MSG_ERR,"lcec stub: pin line %d\n",__LINE__);return r;}}while(0)
int rtapi_app_main(void){
  id=hal_init("lcec"); if(id<0)return id;
  D=hal_malloc(sizeof(*D));
  for(int i=0;i<4;i++){dr_t*d=&D->d[i];
    C(hal_pin_new_sint(id,HAL_OUT,&d->pos_fb,0,"lcec.0.%d.pos-fb",i));
    C(hal_pin_new_sint(id,HAL_IN,&d->pos_cmd,0,"lcec.0.%d.pos-cmd",i));
    C(hal_pin_new_sint(id,HAL_OUT,&d->ferr,0,"lcec.0.%d.ferr-fb",i));
    C(hal_pin_new_sint(id,HAL_OUT,&d->torque,0,"lcec.0.%d.torque-fb",i));
    C(hal_pin_new_sint(id,HAL_OUT,&d->vel,0,"lcec.0.%d.vel-fb",i));
    C(hal_pin_new_uint(id,HAL_OUT,&d->status,0,"lcec.0.%d.status-word",i));
    C(hal_pin_new_uint(id,HAL_IN,&d->ctrl,0,"lcec.0.%d.ctrl-word",i));
    C(hal_pin_new_sint(id,HAL_IN,&d->opmode,0,"lcec.0.%d.opmode",i));
    C(hal_pin_new_sint(id,HAL_OUT,&d->opdisp,0,"lcec.0.%d.opmode-display",i));
    C(hal_pin_new_sint(id,HAL_IN,&d->hm,0,"lcec.0.%d.home-method",i));
    C(hal_pin_new_uint(id,HAL_IN,&d->hf,0,"lcec.0.%d.home-speed-fast",i));
    C(hal_pin_new_uint(id,HAL_IN,&d->hs,0,"lcec.0.%d.home-speed-slow",i));
    C(hal_pin_new_uint(id,HAL_IN,&d->ha,0,"lcec.0.%d.home-accel",i));
    C(hal_pin_new_sint(id,HAL_IN,&d->hoff,0,"lcec.0.%d.home-offset",i));
    C(hal_pin_new_sint(id,HAL_IN,&d->hcalc,0,"lcec.0.%d.home-calc-method",i));
    C(hal_pin_new_bool(id,HAL_OUT,&d->oper,1,"lcec.0.%d.slave-oper",i));
    for(int k=1;k<6;k++){ /* switches idle TRUE; probe, toolsetter, laser (1.di-2, 1.di-5, 2.di-5) idle FALSE */
      int v=!((i==1&&(k==2||k==5))||(i==2&&k==5));
      C(hal_pin_new_bool(id,HAL_IO,&d->di[k],v,"lcec.0.%d.di-%d",i,k)); }
  }
  C(hal_pin_new_bool(id,HAL_IO,&D->allop,1,"lcec.0.all-op"));
  C(hal_pin_new_sint(id,HAL_OUT,&D->pllerr,0,"lcec.0.pll-err"));
  C(hal_pin_new_uint(id,HAL_OUT,&D->pllres,0,"lcec.0.pll-reset-count"));
  C(hal_pin_new_real(id,HAL_IO,&D->tripz,-1e9,"lcec.0.sim-trip-z")); C(hal_pin_new_bool(id,HAL_IO,&D->setter,0,"lcec.0.sim-setter"));
  C(hal_export_funct("lcec.read-all",rd,0,1,id));
  C(hal_export_funct("lcec.write-all",wr,0,1,id));
  C(hal_export_funct("lcec.activate",act,0,1,id));
  hal_ready(id); return 0;}
void rtapi_app_exit(void){hal_exit(id);}
