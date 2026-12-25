#!/usr/bin/env python3
"""Tests for the WCS GUARD scan and verdict (no LinuxCNC or Qt required).

    python3 probe_basic/wcs_guard/test_wcs_scan.py
"""

import os
import sys
import tempfile
import unittest

HERE = os.path.abspath(os.path.dirname(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from wcs_scan import DANGER, MISMATCH, NOTICE, offsets_from_var, scan_file, scan_lines, verdict  # noqa: E402

# Shape of a DJR Batch Post / linuxcnc-djr.cps file: two ops, one offset each
POSTED = """%
(OP1 pocket side)
(T3 3FL 1/4 FLAT)
G90 G94 G17 G21
G54
T3 M600
G0 X10 Y10
(op 2 - flipped, G55 fixture)
G55
G0 X0 Y0
M30
%
"""


class ScanTests(unittest.TestCase):
    def test_posted_file_in_order(self):
        self.assertEqual(scan_lines(POSTED.splitlines()), [1, 2])

    def test_comments_do_not_count(self):
        lines = ["(G55 fixture)", "G0 X1 ; G56 here", "(MSG, use G57)", "G1 X2"]
        self.assertEqual(scan_lines(lines), [])

    def test_g59_point_offsets_are_not_g59(self):
        self.assertEqual(scan_lines(["G59.1 G0 X0"]), [7])
        self.assertEqual(scan_lines(["G59.3"]), [9])
        self.assertEqual(scan_lines(["G59"]), [6])

    def test_words_glued_and_spaced(self):
        self.assertEqual(scan_lines(["G0G55X10"]), [2])
        self.assertEqual(scan_lines(["g 5 6 x1"]), [3])
        self.assertEqual(scan_lines(["G054"]), [1])

    def test_lookalikes_are_not_offsets(self):
        # G54.1 is not LinuxCNC, G540 is not a code, X54 / F54 are values, names are names
        lines = ["G54.1 P1", "G540", "G1 X54 F54", "o<go_g55> call", "#<_g56> = 1", "G28 G53 G0 Z0"]
        self.assertEqual(scan_lines(lines), [])

    def test_unclosed_comment_runs_to_end_of_line(self):
        self.assertEqual(scan_lines(["G0 X1 (note G55", "G56"]), [3])

    def test_scan_file_handles_bad_bytes(self):
        with tempfile.NamedTemporaryFile("wb", suffix=".ngc", delete=False) as fh:
            fh.write(b"(caf\xe9)\nG57\n")
        try:
            self.assertEqual(scan_file(fh.name), [4])
        finally:
            os.unlink(fh.name)


SET = {1: (222.048, 165.166, -96.686), 2: (223.432, 165.495, -108.284),
       3: (0.0, 0.0, 0.0), 8: (10.0, 20.0, -30.0)}


class VerdictTests(unittest.TestCase):
    def test_match_is_quiet(self):
        self.assertIsNone(verdict([1], 1, SET))

    def test_mismatch_asks_and_shows_values(self):
        level, title, detail = verdict([1], 2, SET)
        self.assertEqual(level, MISMATCH)
        self.assertIn("G54", title)
        self.assertIn("You are in G55", detail)
        self.assertIn("X 222.048", detail)

    def test_multi_offset_first_wrong_is_mismatch(self):
        level, _, detail = verdict([1, 2], 2, SET)
        self.assertEqual(level, MISMATCH)
        self.assertIn("G54", detail)
        self.assertIn("G55", detail)

    def test_multi_offset_first_right_is_notice_listing_all(self):
        level, _, detail = verdict([1, 2], 1, SET)
        self.assertEqual(level, NOTICE)
        self.assertIn("X 222.048", detail)
        self.assertIn("X 223.432", detail)

    def test_no_offset_is_danger_naming_active(self):
        level, _, detail = verdict([], 8, SET)
        self.assertEqual(level, DANGER)
        self.assertIn("G59.2", detail)

    def test_unset_offset_is_danger_even_when_active(self):
        level, title, detail = verdict([3], 3, SET)
        self.assertEqual(level, DANGER)
        self.assertIn("G56 NOT SET", title)

    def test_unset_second_offset_is_danger(self):
        level, title, _ = verdict([1, 3], 1, SET)
        self.assertEqual(level, DANGER)
        self.assertIn("G56", title)

    def test_unknown_values_do_not_count_as_unset(self):
        self.assertIsNone(verdict([4], 4, {}))
        level, _, detail = verdict([4], 1, {})
        self.assertEqual(level, MISMATCH)
        self.assertIn("values unknown", detail)


class VarTests(unittest.TestCase):
    def test_reads_g54_and_g59_3(self):
        with tempfile.NamedTemporaryFile("w", suffix=".var", delete=False) as fh:
            fh.write("5220\t1.0\n5221\t1.5\n5222\t-2\n5223\t3\n5381\t9\n5382\t8\n5383\t7\n")
        try:
            got = offsets_from_var(fh.name)
        finally:
            os.unlink(fh.name)
        self.assertEqual(got[1], (1.5, -2.0, 3.0))
        self.assertEqual(got[9], (9.0, 8.0, 7.0))
        self.assertNotIn(2, got)

    def test_missing_file_is_empty(self):
        self.assertEqual(offsets_from_var("/nonexistent/linuxcnc.var"), {})


if __name__ == "__main__":
    unittest.main()
