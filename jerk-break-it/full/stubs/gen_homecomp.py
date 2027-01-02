"""gen_homecomp.py TREE > cia402_homecomp.comp : the tree's own homecomp.comp + the cia402 pins as pass-through"""
import sys
T=sys.argv[1]
s=open(T+'/src/hal/components/homecomp.comp').read()
def rep(a,b):
    global s
    assert a in s, a
    s=s.replace(a,b)
rep('component homecomp "homing module template"','component cia402_homecomp "stub: base homing + the cia402 pins as pass-through (simulation)"')
rep('// #define HOMING_BASE /home/myname/linuxcnc-dev/src/emc/motion/homing.c','#define HOMING_BASE %s/src/emc/motion/homing.c'%T)
rep('''    hal_bool_t is_custom_homing;        // OUT (echo)
''','''    hal_bool_t is_custom_homing;        // OUT (echo)
    hal_bool_t ein,eout,chome,sh,shg,she,sf,sop; hal_real_t pfi,pfo,pc,vc; hal_sint_t omd,st,to;
''')
rep('''            "joint.%d.is-custom-homing", jno));
''','''            "joint.%d.is-custom-homing", jno));
#define X custom_data[jno]
#define PB(f,dir,n) CHK(hal_pin_new_bool(id,dir,&X.f,0,"joint.%d." n,jno))
#define PR(f,dir,n) CHK(hal_pin_new_real(id,dir,&X.f,0,"joint.%d." n,jno))
#define PS(f,dir,n) CHK(hal_pin_new_sint(id,dir,&X.f,0,"joint.%d." n,jno))
        PB(ein,HAL_IN,"cia-enable-in"); PB(eout,HAL_OUT,"cia-enable-out"); PB(chome,HAL_IO,"cia-home");
        PB(sh,HAL_IN,"cia-stat-homed"); PB(shg,HAL_IN,"cia-stat-homing"); PB(she,HAL_IN,"cia-stat-homing-error");
        PB(sf,HAL_IN,"cia-stat-fault"); PB(sop,HAL_IN,"cia-stat-op-enabled");
        PR(pfi,HAL_IN,"cia-pos-fb-in"); PR(pfo,HAL_OUT,"cia-pos-fb-out"); PR(pc,HAL_IN,"cia-pos-cmd"); PR(vc,HAL_IN,"cia-velocity-cmd");
        PS(omd,HAL_IN,"cia-opmode-display"); PS(st,HAL_OUT,"cia-state"); PS(to,HAL_IO,"cia-timeout-ms");
''')
rep('''    base_read_homing_in_pins(njoints);
''','''    base_read_homing_in_pins(njoints);
    for (int jno=0;jno<njoints;jno++) hal_set_real(X.pfo,hal_get_real(X.pfi));
''')
rep('''    base_write_homing_out_pins(njoints);
''','''    base_write_homing_out_pins(njoints);
    for (jno=0;jno<njoints;jno++) hal_set_bool(X.eout,hal_get_bool(X.ein));
''')
# drive homing itself is not simulated: run the base state machine (search/latch 0 = home in place, then move to HOME)
rep('if (custom_data && hal_get_bool(custom_data[jno].request_custom_homing)) {','if (0) {')
print(s)
