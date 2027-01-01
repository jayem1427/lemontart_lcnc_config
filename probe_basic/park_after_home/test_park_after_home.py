#!/usr/bin/env python3
"""When does PARK AFTER HOME move? Runs on any PC: python3 test_park_after_home.py"""
import os
import sys
import types
import unittest

sys.modules.setdefault("linuxcnc", types.ModuleType("linuxcnc"))
if "qtpy" not in sys.modules:
    try:
        import qtpy.QtCore  # noqa: F401
    except Exception:
        core = types.ModuleType("qtpy.QtCore")
        core.QObject, core.QTimer = object, object
        sys.modules["qtpy"], sys.modules["qtpy.QtCore"] = types.ModuleType("qtpy"), core
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from park_after_home import Watcher  # noqa: E402

YES, NO = [1, 1, 1], [0, 0, 0]


def play(watch, steps):
    """steps: (homing, homed, ready, polls). Returns how many times it would have moved."""
    return sum(watch.step(0.1, h, d, r) for h, d, r, n in steps for _ in range(n))


REF_ALL = [([0, 0, 1], [0, 0, 0], 0, 20), ([1, 0, 0], [0, 0, 1], 0, 20), ([0, 1, 0], [1, 0, 1], 0, 20)]


class Test(unittest.TestCase):
    def test_ref_all_parks_once(self):
        self.assertEqual(play(Watcher(), REF_ALL + [(NO, YES, 1, 200)]), 1)

    def test_already_homed_at_start(self):
        self.assertEqual(play(Watcher(), [(NO, YES, 1, 200)]), 0)

    def test_one_axis_again_does_not_park(self):
        w = Watcher()
        self.assertEqual(play(w, REF_ALL + [(NO, YES, 1, 50)]), 1)
        for j in range(3):
            homing = [int(i == j) for i in range(3)]
            self.assertEqual(play(w, [(homing, [1 - v for v in homing], 0, 20), (NO, YES, 1, 50)]), 0)

    def test_aborted_homing(self):
        self.assertEqual(play(Watcher(), REF_ALL[:2] + [(NO, [1, 0, 1], 1, 200)]), 0)

    def test_busy_too_long_never_moves_later(self):
        self.assertEqual(play(Watcher(), REF_ALL + [(NO, YES, 0, 40), (NO, YES, 1, 200)]), 0)

    def test_ref_all_from_homed(self):
        w = Watcher()
        steps = [([0, 0, 1], [1, 1, 0], 0, 20), ([1, 0, 0], [0, 1, 1], 0, 20), ([0, 1, 0], [1, 0, 1], 0, 20)]
        self.assertEqual(play(w, steps + [(NO, YES, 1, 50)]), 1)


if __name__ == "__main__":
    unittest.main()
