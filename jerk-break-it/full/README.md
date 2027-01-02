# The whole LinuxCNC of the mill in simulation
`bash ../run.sh full` (as root). `sim.sh NAME TREE(jerk|old|fixed) SCRIPT` starts the mill's own launcher and config with stand-ins for the
EtherCAT master, the drives (`stubs/`), the spindle drive's reader, the pendant and the screen. A recorder keeps every servo cycle in
`runs/NAME/rec.bin`. It runs in a private view of files, processes and network: no installed LinuxCNC is touched.
