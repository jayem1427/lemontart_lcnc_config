"""LinuxCNC side of the CAMERA PROBE tab: one stat/command pair, plain dict snapshots.

Kept apart from the Qt code so cam_sequencer.py can be tested without a machine.
"""

import os

import linuxcnc

AOUT_TOKEN = 7          # M68 E7, see cam_probe_xy.ngc


def read_var(var_file, number, default=0.0):
    """One numbered parameter from linuxcnc.var on disk."""
    try:
        with open(var_file, "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == str(number):
                    return float(parts[1])
    except (OSError, ValueError):
        pass
    return default


class Machine(object):
    def __init__(self):
        self.stat = linuxcnc.stat()
        self.cmd = linuxcnc.command()

    def poll(self):
        s = self.stat
        s.poll()
        length = diameter = 0.0
        try:
            entry = s.tool_table[0]              # slot 0 is the tool in the spindle
            if entry.id == s.tool_in_spindle:
                length, diameter = float(entry.zoffset), float(entry.diameter)
        except (IndexError, AttributeError):
            pass
        aout = s.aout[AOUT_TOKEN] if len(s.aout) > AOUT_TOKEN else -1.0
        return dict(
            estop=bool(s.estop), enabled=bool(s.enabled), homed=tuple(s.homed),
            idle=(s.interp_state == linuxcnc.INTERP_IDLE),
            tool=int(s.tool_in_spindle), tool_length=length, tool_diameter=diameter,
            probe_val=int(s.probe_val), probed=tuple(s.probed_position[:3]),
            probe_tripped=bool(s.probe_tripped), aout7=float(aout),
            pos=tuple(s.actual_position[:3]), g5x_index=int(s.g5x_index),
            mailbox=len(s.aout) > AOUT_TOKEN)

    def mdi(self, text):
        self.cmd.mode(linuxcnc.MODE_MDI)
        self.cmd.wait_complete(2.0)
        self.cmd.mdi(text)

    def abort(self):
        self.cmd.abort()
