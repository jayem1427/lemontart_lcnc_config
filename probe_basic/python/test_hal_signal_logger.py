#!/usr/bin/env python3
"""Tests for the signal logger: program name, failed start, live stats. No LinuxCNC needed.

    python3 probe_basic/python/test_hal_signal_logger.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest

HERE = os.path.abspath(os.path.dirname(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


class _Stat:
    task_mode, interp_state, file = 2, 1, ""
    current_line = current_vel = motion_type = enabled = 0

    def poll(self):
        pass


class _Ini:
    def __init__(self, path):
        pass

    def find(self, section, key):
        return {"PROGRAM_PREFIX": "/home/jon/linuxcnc/nc_files", "SUBROUTINE_PATH": ".:probe_basic/subroutines"}.get(key)


sys.modules["linuxcnc"] = types.SimpleNamespace(MODE_AUTO=2, INTERP_IDLE=1, stat=_Stat, ini=_Ini)

import hal_signal_logger as hsl  # noqa: E402

SUB = "/cfg/probe_basic/subroutines/unload_spindle.ngc"
JOB = "/home/jon/linuxcnc/nc_files/LT base OP2.ngc"


class LoggerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = hsl.LoggerConfig.from_dict({"name": "t", "channels": [{"id": "c", "pin": "a.b"}], "live_buffer": 100})
        self.log = hsl.HalSignalLogger(config, log_root=self.tmp.name, ini_path="/cfg/x.ini")
        self.log._ensure_fast_hal = lambda: True
        self.log._read_channel = lambda ch: 0.0
        self.stat = self.log.stat

    def run_program(self, *files):
        self.stat.interp_state = 2
        for name in files:
            self.stat.file = name
            self.log._retry_at = 0.0
            self.log.poll()
        self.stat.interp_state = 1
        self.log.poll()

    def test_log_is_named_after_the_program_not_the_sub_it_started_in(self):
        self.log.arm_for_next_program()
        self.run_program(SUB, SUB, JOB, SUB, JOB)
        names = sorted(os.listdir(self.log.log_dir))
        self.assertEqual([n[16:] for n in names], ["LT_base_OP2.ngc.csv", "LT_base_OP2.ngc.summary.txt"])
        self.assertIn("session: LT_base_OP2.ngc", open(self.log.last_summary_path).read())

    def test_program_outside_the_gcode_folder_beats_a_sub(self):
        self.assertEqual(hsl.pick_program([SUB, "/tmp/job.ngc"], "/nc", [os.path.dirname(SUB)]), "/tmp/job.ngc")

    def test_failed_start_stays_armed_and_is_retried(self):
        def broken():
            raise OSError("disk full")

        self.log._ensure_fast_hal = broken
        self.log.arm_for_next_program()
        self.stat.interp_state, self.stat.file = 2, JOB
        self.log.poll()
        self.assertTrue(self.log.is_armed())
        self.assertEqual(self.log.start_failed, "disk full")
        self.log._ensure_fast_hal = lambda: True
        self.log._retry_at = 0.0
        self.log.poll()
        self.assertEqual((self.log.status, self.log.start_failed), ("logging", ""))

    def test_constant_channel_does_not_rescan_the_buffer(self):
        class Counting(list):
            scans = 0
            maxlen = 4

            def __iter__(self):
                Counting.scans += 1
                return super().__iter__()

            def append(self, value):
                super().append(value)
                if len(self) > self.maxlen:
                    del self[0]

        self.log._buffers["c"] = Counting()
        for _ in range(50):
            self.log._push_sample("c", 0.0)
        self.assertEqual(Counting.scans, 0)
        for value in (5.0, 1.0, 1.0, 1.0, 1.0):
            self.log._push_sample("c", value)
        self.assertEqual(self.log._rolling_peak["c"], 1.0)


if __name__ == "__main__":
    unittest.main()
