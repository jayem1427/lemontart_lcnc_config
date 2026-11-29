"""Just enough fake qtpy / qtpyvcp / linuxcnc to build the tab and call its handlers
on a machine without Qt.  It checks logic and names, not what the tab looks like."""
import sys, types


class Sig(object):
    def __init__(self): self.slots = []
    def connect(self, f): self.slots.append(f)
    def emit(self, *a):
        for f in self.slots: f(*a)
    def __get__(self, obj, cls):
        if obj is None: return self
        return obj.__dict__.setdefault("_sig_%d" % id(self), Sig())


def Signal(*a): return Sig()


class _Meta(type):
    def __getattr__(cls, name):            # enum-style class attributes: QSizePolicy.Expanding
        if name.startswith("_"): raise AttributeError(name)
        return 0


class W(object, metaclass=_Meta):
    """Stateful stand-in for any widget."""
    def __init__(self, *a, **k):
        self._text = a[0] if a and isinstance(a[0], str) else ""
        self._checked = False; self._enabled = True; self._value = 0.0; self._index = 0
        self._props = {}; self._items = []; self._children = []; self._name = ""
        self.clicked = Sig(); self.buttonClicked = Sig(); self.timeout = Sig()
    def setText(self, t): self._text = t
    def text(self): return self._text
    def setChecked(self, v): self._checked = bool(v)
    def isChecked(self): return self._checked
    def setEnabled(self, v): self._enabled = bool(v)
    def isEnabled(self): return self._enabled
    def setValue(self, v): self._value = float(v)
    def value(self): return self._value
    def addItems(self, items): self._items += list(items)
    def setCurrentIndex(self, i): self._index = int(i)
    def currentIndex(self): return self._index
    def setProperty(self, k, v): self._props[k] = v
    def property(self, k): return self._props.get(k)
    def setObjectName(self, n): self._name = n
    def addButton(self, b, i=-1): self._children.append((b, i))
    def id(self, b): return [i for w, i in self._children if w is b][0]
    def checkedId(self):
        on = [i for w, i in self._children if w.isChecked()]
        return on[0] if on else -1
    def addWidget(self, w, *a):
        self._children.append((w, None)); return len(self._children) - 1
    def isVisible(self): return True
    def width(self): return 1100
    def height(self): return 603
    def update(self): pass
    def start(self, *a): pass
    def __getattr__(self, name):
        if name.startswith("__"): raise AttributeError(name)
        return lambda *a, **k: W()


class Any(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"): raise AttributeError(name)
        return W


class QtNS(object):
    def __getattr__(self, name): return 0


def install():
    core, gui, wid, top = Any("qtpy.QtCore"), Any("qtpy.QtGui"), Any("qtpy.QtWidgets"), Any("qtpy")
    core.Signal, core.Qt = Signal, QtNS()
    class Uic(object):
        @staticmethod
        def loadUi(path, obj):
            assert open(path).read().count("rootLayout") == 1
            obj.rootLayout = W()
    top.uic = Uic
    class Log(object):
        def __getattr__(self, n): return lambda *a, **k: None
    vcp, util, logger = Any("qtpyvcp"), Any("qtpyvcp.utilities"), Any("qtpyvcp.utilities.logger")
    logger.getLogger = lambda name: Log()
    util.logger = logger
    lc = types.ModuleType("linuxcnc")
    lc.MODE_MDI, lc.INTERP_IDLE = 3, 1
    lc.stat = lc.command = lambda: (_ for _ in ()).throw(RuntimeError("no linuxcnc here"))
    sys.modules.update({"qtpy": top, "qtpy.QtCore": core, "qtpy.QtGui": gui, "qtpy.QtWidgets": wid,
                        "qtpyvcp": vcp, "qtpyvcp.utilities": util, "qtpyvcp.utilities.logger": logger,
                        "linuxcnc": lc})
