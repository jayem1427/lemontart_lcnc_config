# Vibration filter between motion and the drives. Only launch-smooth.sh (or SMOOTH_HZ with
# launch-jerk.sh) loads this file. With the other launchers none of it exists.
# REVERT: start with launch-tpnext.sh.
#
# motion -> x-pos-float-cmd -> cmdsmooth -> x-pos-smooth-cmd -> cia402.0.pos-cmd -> drive
# Drive homing (joint.N.cia-pos-cmd), the tuner and the recorder keep reading the unfiltered
# command. What it does and the tests: docs/JERK_LIMITING.md, "Vibration filter".

set hz $::SMOOTH(FREQUENCY)
set hz2 [expr {[info exists ::SMOOTH(FREQUENCY_2)] ? $::SMOOTH(FREQUENCY_2) : 0}]

# With [FOURTH_AXIS] ENABLED = 0 (scripts/no_4th_axis.py) the A signals don't exist: filter X Y Z only.
set axes {0 x 1 y 2 z 3 a}
if {[info exists ::FOURTH_AXIS(ENABLED)] && [string trim $::FOURTH_AXIS(ENABLED)] eq "0"} { set axes {0 x 1 y 2 z} }

loadrt cmdsmooth personality=[expr {[llength $axes] / 2}]
loadrt lut5 names=smooth-latch,smooth-seen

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

foreach {n ax} $axes {
    unlinkp cia402.$n.pos-cmd
    net $ax-pos-float-cmd   => cmdsmooth.0.in-$n
    net $ax-amp-enable      => cmdsmooth.0.enable-$n
    net $ax-pos-smooth-cmd  cmdsmooth.0.out-$n => cia402.$n.pos-cmd
}
net j0-homing => cmdsmooth.0.homing-0
net j1-homing => cmdsmooth.0.homing-1
net j2-homing => cmdsmooth.0.homing-2
if {[llength $axes] == 8} { net j3-homing joint.3.homing => cmdsmooth.0.homing-3 }

setp cmdsmooth.0.time1 [expr {1000.0 / $hz}]
setp cmdsmooth.0.time2 [expr {$hz2 > 0 ? 1000.0 / $hz2 : 0}]
# SMOOTH_KEEP=1: arcs keep their size, for a longer delay and a slight overshoot at stops.
setp cmdsmooth.0.keep-path [expr {[info exists ::SMOOTH(KEEP_PATH)] ? $::SMOOTH(KEEP_PATH) : 0}]

# On only when a program asks: M203 P1 steps motion.digital-out-03 from off to on. M203 P0, the
# end of the program and an abort turn it off. An output left on by an old program does nothing.
#   on = always  or  (output and program running and (already on or output was off last cycle))
# SMOOTH_ALWAYS=1 in front of the launcher keeps it on, for testing by hand.
addf smooth-latch servo-thread
addf smooth-seen servo-thread
setp smooth-latch.function 0xffff2022
setp smooth-seen.function 0x2
net smooth-ask   motion.digital-out-03 => smooth-latch.in-0 smooth-seen.in-0
net pdnt.program.is-idle => smooth-latch.in-1
net smooth-on    smooth-latch.out => smooth-latch.in-2 cmdsmooth.0.on
net smooth-seen  smooth-seen.out => smooth-latch.in-3
setp smooth-latch.in-4 [expr {[info exists ::SMOOTH(ALWAYS)] ? $::SMOOTH(ALWAYS) : 0}]
