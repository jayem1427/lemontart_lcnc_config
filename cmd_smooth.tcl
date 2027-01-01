# Vibration filter between motion and the drives. Only launch-smooth.sh (or SMOOTH_HZ with
# launch-jerk.sh) loads this file. With the other launchers none of it exists.
# REVERT: start with launch-tpnext.sh.
#
# motion -> x-pos-float-cmd -> cmdsmooth -> x-pos-smooth-cmd -> cia402.0.pos-cmd -> drive
# Drive homing (joint.N.cia-pos-cmd), the tuner and the recorder keep reading the unfiltered
# command. What it does and the tests: docs/JERK_LIMITING.md, "Vibration filter".

set hz $::SMOOTH(FREQUENCY)
set hz2 [expr {[info exists ::SMOOTH(FREQUENCY_2)] ? $::SMOOTH(FREQUENCY_2) : 0}]

loadrt cmdsmooth personality=4

# TWOPASS reads every HAL file twice. The first time it only collects the loadrt lines.
if {![catch {::tp::passnumber} pass] && $pass == 0} { return }

# It must run after motion-controller and before the first drive write, in the same cycle.
# At the end of the thread the drives would get every position one cycle late.
set pos 0
foreach line [split [hal show thread servo-thread] \n] {
    if {[regexp {^\s*(\d+)\s+cia402\.0\.write-all\s*$} $line -> n]} { set pos $n }
}
if {$pos < 2} { error "cmd_smooth.tcl: cia402.0.write-all not found in servo-thread" }
addf cmdsmooth.0 servo-thread $pos

foreach {n ax} {0 x 1 y 2 z 3 a} {
    unlinkp cia402.$n.pos-cmd
    net $ax-pos-float-cmd   => cmdsmooth.0.in-$n
    net $ax-amp-enable      => cmdsmooth.0.enable-$n
    net $ax-pos-smooth-cmd  cmdsmooth.0.out-$n => cia402.$n.pos-cmd
}
net j0-homing => cmdsmooth.0.homing-0
net j1-homing => cmdsmooth.0.homing-1
net j2-homing => cmdsmooth.0.homing-2
net j3-homing joint.3.homing => cmdsmooth.0.homing-3

setp cmdsmooth.0.time1 [expr {1000.0 / $hz}]
setp cmdsmooth.0.time2 [expr {$hz2 > 0 ? 1000.0 / $hz2 : 0}]
setp cmdsmooth.0.on 1
