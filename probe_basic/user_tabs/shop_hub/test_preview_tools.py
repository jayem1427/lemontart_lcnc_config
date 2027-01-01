#!/usr/bin/env python3
"""python3 probe_basic/user_tabs/shop_hub/test_preview_tools.py   (no LinuxCNC needed)"""
import collections
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import preview_tools as pt  # noqa: E402

NAMES = ("id xoffset yoffset zoffset aoffset boffset coffset uoffset voffset woffset "
         "diameter frontangle backangle orientation pocketno")
Tool = collections.namedtuple("Tool", NAMES, defaults=(-1,) + (0.0,) * 12 + (0, -1))


def canon():
    class BaseCanon:
        def get_tool(self, pocket):
            return (-1,) + (0.0,) * 12 + (0,)

    class StatCanon(BaseCanon):
        def __init__(self):
            self.stat = types.SimpleNamespace(
                tool_in_spindle=3, tool_table=[Tool(), Tool(id=3, zoffset=23.7, pocketno=3),
                                               Tool(id=99, zoffset=45.0, pocketno=99)])
    return types.SimpleNamespace(BaseCanon=BaseCanon, StatCanon=StatCanon)


class PreviewTools(unittest.TestCase):
    def test_lookup_by_number(self):
        m = canon()
        pt.patch(m, Tool)
        c = m.StatCanon()
        self.assertEqual(c.get_tool(99).zoffset, 45.0)
        self.assertEqual(c.get_tool(77).id, -1)
        self.assertEqual(c.get_tool(0).id, -1)
        self.assertEqual(c.get_tool_in_spindle(), 3)
        c.change_tool(99)                       # must not index a table by tool number

    def test_canon_without_a_table(self):
        m = canon()
        pt.patch(m, Tool)
        t = m.BaseCanon().get_tool(12)
        self.assertEqual((t.id, t.pocketno, t.zoffset), (12, 12, 0.0))

    def test_only_on_builds_that_need_it(self):
        self.assertTrue(pt.needed(Tool))
        self.assertFalse(pt.needed(None))
        self.assertFalse(pt.needed(collections.namedtuple("T", "id pocketno xoffset")))

    def test_old_build_is_left_alone(self):
        keep = {k: sys.modules.get(k) for k in ("rs274", "rs274.interpret")}
        sys.modules["rs274"] = types.ModuleType("rs274")
        sys.modules["rs274.interpret"] = types.ModuleType("rs274.interpret")     # no Tool in it
        try:
            self.assertFalse(pt.install())
        finally:
            for k, v in keep.items():
                sys.modules.pop(k) if v is None else sys.modules.update({k: v})


if __name__ == "__main__":
    unittest.main()
