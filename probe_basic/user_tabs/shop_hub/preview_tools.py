"""
Keep Probe Basic's 3D preview working on the newer planner build.

LinuxCNC builds from 2026-11-24 on ask the preview for a tool by its NUMBER and
want an answer with named fields.  QtPyVCP 5.1.0 still answers with a plain
tuple looked up by table position, so any program with a tool change or a G43
stops the preview with "get_tool: expected a tool table entry with named
fields".  Only the picture is affected, never the motion.

install() replaces those answers, and only on such a build.  On the older tpnext
build and on stock 2.9 it changes nothing.  Delete the call in shop_hub.py once
QtPyVCP handles this itself.

Docs: docs/JERK_LIMITING.md
"""


def needed(tool_type):
    """True when this LinuxCNC wants named fields (rs274.interpret.Tool)."""
    fields = getattr(tool_type, "_fields", ())
    return bool(fields) and fields[0] == "id" and fields[-1] == "pocketno"


def patch(base_canon, tool_type):
    """Patch the two canon classes every QtPyVCP preview is built on."""
    empty = tool_type()

    def base_get_tool(self, toolno):
        # This canon has no tool table.  Saying "not found" would end the parse at the first
        # T word (program size, distances), so every tool exists with no offsets.
        return tool_type(id=toolno, pocketno=max(toolno, 0))

    def stat_get_tool(self, toolno):
        for entry in self.stat.tool_table:
            if entry.id == toolno and toolno > 0:
                return entry
        return empty

    def stat_change_tool(self, toolno):
        """The interpreter keeps track of the loaded tool itself."""

    def stat_tool_in_spindle(self):
        return self.stat.tool_in_spindle

    base_canon.BaseCanon.get_tool = base_get_tool
    base_canon.StatCanon.get_tool = stat_get_tool
    base_canon.StatCanon.change_tool = stat_change_tool
    base_canon.StatCanon.get_tool_in_spindle = stat_tool_in_spindle


def install():
    """Returns True when the patch went in."""
    try:
        from rs274.interpret import Tool
    except ImportError:             # stock 2.9 and older tpnext builds
        return False
    if not needed(Tool):
        return False
    from qtpyvcp.widgets.display_widgets.vtk_backplot import base_canon
    patch(base_canon, Tool)
    return True
