#!/usr/bin/env python3
"""Mini Plymouth-script interpreter: checks lemontart.script offline and renders what it draws.

It implements the part of the Plymouth 24 script language the theme uses (grammar taken
from script.so's parser messages and the shipped themes), with Plymouth's scoping:
a bare name is looked up local -> global and, if missing, created local; numbers and
strings are copied on assignment, objects are shared.

It is deliberately STRICTER than Plymouth. Plymouth turns most run-time mistakes into a
silent NULL (a blank splash); here they raise:
  - reading an undefined variable or hash field, calling a non-function
  - arithmetic or comparison on mismatched types, division by zero
  - assigning a global through a bare name inside a function (use global.x / local.x)
  - wrong argument counts to built-ins, Image.Scale / Crop to a size < 1
  - non-ASCII bytes, '//' comments, the '|' operator, unary '+', mixed comparison chains
Sprites are drawn with cairo, Image.Text with PangoCairo (what label-pango.so uses).
"""
import math
import os
import random
import re

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402


class ScriptError(Exception):
    pass


# ---------------------------------------------------------------- scanner
TWO = {"==", "!=", "<=", ">=", "&&", "||", "++", "--", "+=", "-=", "*=", "/=", "%="}
ONE = set("(){}[];,.=+-*/%!<>")
KEYWORDS = {"if", "else", "while", "do", "for", "fun", "return", "fail", "break", "continue"}


class Tok:
    __slots__ = ("kind", "val", "line", "col")

    def __init__(self, kind, val, line, col):
        self.kind, self.val, self.line, self.col = kind, val, line, col

    def __repr__(self):
        return f"{self.kind}:{self.val!r}@{self.line}:{self.col}"


def scan(src):
    try:
        src.encode("ascii")
    except UnicodeEncodeError as e:
        line = src[: e.start].count("\n") + 1
        raise ScriptError(f"non-ASCII character on line {line} (keep the script ASCII)")
    toks, i, line, lstart, n = [], 0, 1, 0, len(src)
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            lstart = i + 1
            i += 1
            continue
        if c in " \t\r":
            i += 1
            continue
        col = i - lstart + 1
        if c == "#":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if src.startswith("//", i):
            raise ScriptError(f"L{line}: '//' comment: use '#' (conservative subset)")
        if src.startswith("/*", i):
            end = src.find("*/", i + 2)
            if end < 0:
                raise ScriptError(f"L{line}: End of file before end of comment")
            line += src.count("\n", i, end)
            i = end + 2
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            toks.append(Tok("id", src[i:j], line, col))
            i = j
            continue
        if c.isdigit():
            m = re.compile(r"\d+(\.\d*)?").match(src, i)
            toks.append(Tok("num", float(m.group(0)), line, col))
            i = m.end()
            if i < n and (src[i].isalpha() or src[i] == "_"):
                raise ScriptError(f"L{line}: number followed by a letter")
            continue
        if c == '"':
            j, out = i + 1, []
            while True:
                if j >= n:
                    raise ScriptError(f"L{line}: End of file before end of string")
                ch = src[j]
                if ch == "\n":
                    raise ScriptError(f"L{line}: Line terminator before end of string")
                if ch == '"':
                    break
                if ch == "\\":
                    j += 1
                    ch = {"n": "\n", "0": "\0"}.get(src[j], src[j])
                out.append(ch)
                j += 1
            toks.append(Tok("str", "".join(out), line, col))
            i = j + 1
            continue
        if src[i:i + 2] in TWO:
            toks.append(Tok("sym", src[i:i + 2], line, col))
            i += 2
            continue
        if c in ONE:
            toks.append(Tok("sym", c, line, col))
            i += 1
            continue
        raise ScriptError(f"L{line} C{col}: unexpected character {c!r} (not in the conservative subset)")
    toks.append(Tok("eof", None, line, 0))
    return toks


# ---------------------------------------------------------------- parser (AST = tuples)
class Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    @property
    def cur(self):
        return self.t[self.i]

    def peek(self, k=1):
        return self.t[min(self.i + k, len(self.t) - 1)]

    def err(self, msg):
        c = self.cur
        raise ScriptError(f"Parser error L{c.line} C{c.col}: {msg} (at {c.val!r})")

    def is_sym(self, v, tok=None):
        tok = tok or self.cur
        return tok.kind == "sym" and tok.val == v

    def is_id(self, v, tok=None):
        tok = tok or self.cur
        return tok.kind == "id" and tok.val == v

    def expect_sym(self, v, msg):
        if not self.is_sym(v):
            self.err(msg)
        self.i += 1

    def program(self):
        ops = []
        while self.cur.kind != "eof":
            ops.append(self.op())
        return ("block", ops)

    def op(self):
        c = self.cur
        line = c.line
        if self.is_sym("{"):
            self.i += 1
            ops = []
            while not self.is_sym("}"):
                if self.cur.kind == "eof":
                    self.err("Expected a '}' to terminate the operation block")
                ops.append(self.op())
            self.i += 1
            return ("block", ops)
        if self.is_id("if") or self.is_id("while"):
            kind = c.val
            self.i += 1
            self.expect_sym("(", "Expected a '(' at the start of a condition block")
            cond = self.exp()
            self.expect_sym(")", "Expected a ')' at the end of a condition block")
            body = self.op()
            other = None
            if kind == "if" and self.is_id("else"):
                self.i += 1
                other = self.op()
            return (kind, cond, body, other, line)
        if self.is_id("do"):
            self.i += 1
            body = self.op()
            if not self.is_id("while"):
                self.err("Expected a 'while' after a 'do' block")
            self.i += 1
            self.expect_sym("(", "Expected a '(' at the start of a do-while condition block")
            cond = self.exp()
            self.expect_sym(")", "Expected a ')'")
            self.expect_sym(";", "Expected a ';' after a do-while expression")
            return ("dowhile", body, cond, line)
        if self.is_id("for"):
            self.i += 1
            self.expect_sym("(", "Expected a '(' after for")
            first = self.exp()
            self.expect_sym(";", "Expected a ';' after the first 'for' expression")
            cond = self.exp()
            self.expect_sym(";", "Expected a ';' after the 'for' condition")
            last = self.exp()
            self.expect_sym(")", "Expected a ')' at the end of a for block")
            body = self.op()
            return ("for", first, cond, last, body, line)
        if c.kind == "id" and c.val in ("return", "fail", "break", "continue"):
            self.i += 1
            value = None
            if c.val == "return" and not self.is_sym(";"):
                value = self.exp()
            self.expect_sym(";", f"Expected ';' after {c.val}")
            return (c.val, value, line)
        if self.is_id("fun"):
            self.i += 1
            if self.cur.kind != "id" or self.cur.val in KEYWORDS:
                self.err("A function declaration requires a valid name")
            name = self.cur.val
            self.i += 1
            params, body = self.function_rest()
            return ("fundef", name, params, body, line)
        e = self.exp()
        self.expect_sym(";", "Expected ';' after an expression")
        return ("exp", e, line)

    def function_rest(self):
        self.expect_sym("(", "Function declaration requires parameters to be declared within '(' brackets")
        params = []
        while not self.is_sym(")"):
            if self.cur.kind != "id" or self.cur.val in KEYWORDS:
                self.err("Function declaration parameters must be valid identifiers")
            params.append(self.cur.val)
            self.i += 1
            if self.is_sym(")"):
                break
            self.expect_sym(",", "Function declaration parameters must separated with ',' and terminated with a ')'")
        self.i += 1
        if not self.is_sym("{"):
            self.err("function body: use a { } block (conservative subset)")
        return params, self.op()

    # expressions, lowest precedence first
    def exp(self):
        return self.assign()

    def assign(self):
        left = self.lor()
        c = self.cur
        if c.kind == "sym" and c.val in ("=", "+=", "-=", "*=", "/=", "%="):
            if left[0] not in ("var", "member", "index", "global", "local"):
                self.err("assignment to something that is not a variable")
            self.i += 1
            right = self.assign()
            if right is None:
                self.err("An invalid RHS of an assign")
            return ("assign", c.val, left, right, c.line)
        return left

    def binary(self, sub, ops, chain_ok=True):
        left = sub()
        seen = None
        while self.cur.kind == "sym" and self.cur.val in ops:
            op = self.cur.val
            if not chain_ok and seen is not None:
                self.err("comparison chain: add parentheses (conservative subset)")
            seen = op
            line = self.cur.line
            self.i += 1
            right = sub()
            left = ("bin", op, left, right, line)
        return left

    def lor(self):
        return self.binary(self.land, ("||",))

    def land(self):
        return self.binary(self.cmp, ("&&",))

    def cmp(self):
        if self.is_sym("|"):
            self.err("'|' operator not in the conservative subset")
        return self.binary(self.add, ("==", "!=", "<", "<=", ">", ">="), chain_ok=False)

    def add(self):
        return self.binary(self.mul, ("+", "-"))

    def mul(self):
        return self.binary(self.unary, ("*", "/", "%"))

    def unary(self):
        c = self.cur
        if c.kind == "sym" and c.val in ("!", "-", "++", "--"):
            self.i += 1
            return ("unary", c.val, self.unary(), c.line)
        if self.is_sym("+"):
            self.err("unary '+' not in the conservative subset")
        return self.postfix()

    def postfix(self):
        e = self.primary()
        while True:
            c = self.cur
            if self.is_sym("."):
                self.i += 1
                if self.cur.kind != "id":
                    self.err("A dot based hash index must be an identifier")
                e = ("member", e, self.cur.val, self.cur.line)
                self.i += 1
            elif self.is_sym("["):
                self.i += 1
                idx = self.exp()
                self.expect_sym("]", "Expected a ']' to terminate the index expression")
                e = ("index", e, idx, c.line)
            elif self.is_sym("("):
                self.i += 1
                args = []
                while not self.is_sym(")"):
                    args.append(self.exp())
                    if self.is_sym(")"):
                        break
                    self.expect_sym(",", "Function parameters should be separated with a ',' and terminated with a ')'")
                self.i += 1
                e = ("call", e, args, c.line)
            elif c.kind == "sym" and c.val in ("++", "--"):
                self.i += 1
                e = ("postinc", c.val, e, c.line)
            else:
                return e

    def primary(self):
        c = self.cur
        if c.kind == "num":
            self.i += 1
            return ("num", c.val)
        if c.kind == "str":
            self.i += 1
            return ("str", c.val)
        if c.kind == "id":
            if c.val == "global":
                self.i += 1
                return ("global",)
            if c.val == "local":
                self.i += 1
                return ("local",)
            if c.val == "fun":
                self.i += 1
                params, body = self.function_rest()
                return ("lambda", params, body)
            if c.val in KEYWORDS:
                self.err(f"keyword '{c.val}' used as a value")
            self.i += 1
            return ("var", c.val, c.line)
        if self.is_sym("("):
            self.i += 1
            e = self.exp()
            self.expect_sym(")", "Expected bracketed block to be terminated with a ')'")
            return ("paren", e)
        self.err("Expected a valid expression")


# ---------------------------------------------------------------- values
class Hash(dict):
    pass


class Func:
    def __init__(self, name, params, body):
        self.name, self.params, self.body = name, params, body


class Native:
    def __init__(self, name, fn, nmin, nmax=None, this=None):
        self.name, self.fn, self.nmin = name, fn, nmin
        self.nmax = nmin if nmax is None else nmax
        self.this = this


class Return(Exception):
    def __init__(self, value):
        self.value = value


class Break(Exception):
    pass


class Continue(Exception):
    pass


def type_name(v):
    if v is None:
        return "NULL"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    return type(v).__name__


def as_bool(v):
    if v is None:
        return False
    if isinstance(v, float):
        return not (v == 0 or math.isnan(v))
    if isinstance(v, str):
        return v != ""
    return True


def to_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, float):
        if math.isnan(v):
            return "NAN"
        if math.isinf(v):
            return "INFINITY" if v > 0 else "-INFINITY"
        return "%g" % v                      # script.so formats numbers with %g
    raise ScriptError(f"cannot turn {type_name(v)} into text")


# ---------------------------------------------------------------- built-ins: Image, Sprite, Window, ...
class Img:
    def __init__(self, surf, note=""):
        self.surf, self.note = surf, note

    @property
    def w(self):
        return self.surf.get_width()

    @property
    def h(self):
        return self.surf.get_height()


class Spr:
    def __init__(self, order):
        self.image, self.x, self.y, self.z, self.opacity, self.order = None, 0.0, 0.0, 0.0, 1.0, order


def num(v, what):
    if not isinstance(v, float):
        raise ScriptError(f"{what}: expected a number, got {type_name(v)}")
    if math.isnan(v) or math.isinf(v):
        raise ScriptError(f"{what}: got {to_str(v)}")
    return v


class Env:
    def __init__(self, local, this):
        self.local, self.this = local, this


class Interp:
    def __init__(self, theme_dir, mode="boot", width=1920, height=1080, extra_dirs=()):
        self.theme_dir, self.extra_dirs = theme_dir, list(extra_dirs)
        self.mode, self.width, self.height = mode, width, height
        self.top = (0.0, 0.0, 0.0)
        self.bottom = (0.0, 0.0, 0.0)
        self.sprites = []
        self.callbacks = {}
        self.textcalls = []
        self.loaded = []
        self.ops = 0
        import collections
        self.stats = collections.Counter()
        g = Hash()
        self.g = g
        g["Image"] = self.make_image_class()
        g["Sprite"] = self.make_sprite_class()
        g["Window"] = self.make_window()
        g["Plymouth"] = self.make_plymouth()
        g["Math"] = self.make_math()

    # ---- built-in objects
    def make_image_class(self):
        cls = Hash()

        def new(filename):
            if not isinstance(filename, str):
                raise ScriptError("Image(): filename must be a string")
            for d in [self.theme_dir] + self.extra_dirs:
                p = os.path.join(d, filename)
                if os.path.isfile(p):
                    self.loaded.append(filename)
                    return Img(cairo.ImageSurface.create_from_png(p), filename)
            raise ScriptError(f"Image(\"{filename}\"): no such file in the theme (Plymouth would give NULL)")

        def text(t, r, g, b, a=1.0, font=None, align=None):
            if not isinstance(t, str):
                raise ScriptError("Image.Text: text must be a string")
            for v, nm in ((r, "red"), (g, "green"), (b, "blue"), (a, "alpha")):
                num(v, f"Image.Text {nm}")
            if font is None:
                raise ScriptError("Image.Text without a font: Pango's default is 'serif 12' (Serif on the real root, Sans in the initramfs)")
            if not isinstance(font, str):
                raise ScriptError("Image.Text font must be a string")
            if align not in (None, "left", "center", "right"):
                raise ScriptError(f"Image.Text align {align!r}")
            self.textcalls.append((t, font))
            probe = cairo.ImageSurface(cairo.FORMAT_ARGB32, 4, 4)
            lay = PangoCairo.create_layout(cairo.Context(probe))
            lay.set_font_description(Pango.FontDescription.from_string(font))
            lay.set_text(t, -1)
            w, h = lay.get_pixel_size()
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(w, 1), max(h, 1))
            cr = cairo.Context(surf)
            cr.set_source_rgba(r, g, b, a)
            lay2 = PangoCairo.create_layout(cr)
            lay2.set_font_description(Pango.FontDescription.from_string(font))
            lay2.set_text(t, -1)
            PangoCairo.show_layout(cr, lay2)
            if w == 0:
                raise ScriptError("Image.Text of an empty string (zero-width image)")
            return Img(surf, f"text:{t}")

        cls["__call__"] = Native("Image", new, 1)
        cls["Text"] = Native("Image.Text", text, 4, 7)
        return cls

    def image_method(self, img, name):
        def get_w():
            return float(img.w)

        def get_h():
            return float(img.h)

        def scale(w, h):
            w, h = int(num(w, "Image.Scale width")), int(num(h, "Image.Scale height"))
            if w < 1 or h < 1:
                raise ScriptError(f"Image.Scale to {w}x{h}")
            self.stats["Scale"] += 1
            self.stats["scaled_px"] += w * h
            out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
            cr = cairo.Context(out)
            cr.scale(w / img.w, h / img.h)
            pat = cairo.SurfacePattern(img.surf)
            pat.set_filter(cairo.FILTER_BILINEAR)
            pat.set_extend(cairo.EXTEND_PAD)
            cr.set_source(pat)
            cr.paint()
            return Img(out, f"{img.note}@{w}x{h}")

        def crop(x, y, w, h):
            x, y = int(num(x, "Crop x")), int(num(y, "Crop y"))
            w, h = int(num(w, "Crop width")), int(num(h, "Crop height"))
            if w < 1 or h < 1 or x < 0 or y < 0 or x + w > img.w or y + h > img.h:
                raise ScriptError(f"Image.Crop({x},{y},{w},{h}) outside {img.w}x{img.h}")
            out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
            cr = cairo.Context(out)
            cr.set_source_surface(img.surf, -x, -y)
            cr.paint()
            return Img(out, f"{img.note}[crop]")

        table = {"GetWidth": (get_w, 0), "GetHeight": (get_h, 0), "Scale": (scale, 2), "Crop": (crop, 4)}
        if name not in table:
            raise ScriptError(f"Image has no method {name} (in this checker)")
        fn, n = table[name]
        return Native(f"Image.{name}", fn, n)

    def make_sprite_class(self):
        cls = Hash()

        def new(image=None):
            s = Spr(len(self.sprites))
            self.sprites.append(s)
            if image is not None:
                if not isinstance(image, Img):
                    raise ScriptError(f"Sprite(): not an image ({type_name(image)})")
                s.image = image
            return s

        cls["__call__"] = Native("Sprite", new, 0, 1)
        return cls

    def sprite_method(self, s, name):
        st = self.stats

        def set_image(img):
            if not isinstance(img, Img):
                raise ScriptError(f"Sprite.SetImage: not an image ({type_name(img)})")
            if img is not s.image:
                st["dirty"] += 1
            s.image = img

        def setter(attr, what):
            def f(v):
                v = num(v, what)
                if getattr(s, attr) != v:
                    st["dirty"] += 1
                setattr(s, attr, v)
            return f

        def getter(attr):
            return lambda: float(getattr(s, attr))

        def set_pos(x, y, z):
            new = (num(x, "SetPosition x"), num(y, "SetPosition y"), num(z, "SetPosition z"))
            if (s.x, s.y, s.z) != new:
                st["dirty"] += 1
            s.x, s.y, s.z = new

        table = {
            "SetImage": (set_image, 1), "GetImage": (lambda: s.image, 0),
            "SetX": (setter("x", "SetX"), 1), "SetY": (setter("y", "SetY"), 1), "SetZ": (setter("z", "SetZ"), 1),
            "GetX": (getter("x"), 0), "GetY": (getter("y"), 0), "GetZ": (getter("z"), 0),
            "SetOpacity": (setter("opacity", "SetOpacity"), 1), "GetOpacity": (getter("opacity"), 0),
            "SetPosition": (set_pos, 3),
        }
        if name not in table:
            raise ScriptError(f"Sprite has no method {name}")
        fn, n = table[name]
        return Native(f"Sprite.{name}", fn, n)

    def make_window(self):
        w = Hash()

        def idx_ok(i):
            if i is not None and num(i, "window index") != 0:
                return False
            return True

        w["GetWidth"] = Native("Window.GetWidth", lambda i=None: float(self.width) if idx_ok(i) else None, 0, 1)
        w["GetHeight"] = Native("Window.GetHeight", lambda i=None: float(self.height) if idx_ok(i) else None, 0, 1)
        w["GetX"] = Native("Window.GetX", lambda i=None: 0.0, 0, 1)
        w["GetY"] = Native("Window.GetY", lambda i=None: 0.0, 0, 1)
        w["GetBitsPerPixel"] = Native("Window.GetBitsPerPixel", lambda i=None: 32.0, 0, 1)

        def top(r, g, b):
            self.top = (num(r, "r"), num(g, "g"), num(b, "b"))

        def bottom(r, g, b):
            self.bottom = (num(r, "r"), num(g, "g"), num(b, "b"))

        w["SetBackgroundTopColor"] = Native("Window.SetBackgroundTopColor", top, 3)
        w["SetBackgroundBottomColor"] = Native("Window.SetBackgroundBottomColor", bottom, 3)
        return w

    def make_plymouth(self):
        p = Hash()
        names = ["SetRefreshFunction", "SetBootProgressFunction", "SetRootMountedFunction",
                 "SetKeyboardInputFunction", "SetUpdateStatusFunction", "SetDisplayNormalFunction",
                 "SetDisplayPasswordFunction", "SetDisplayQuestionFunction", "SetDisplayPromptFunction",
                 "SetDisplayHotplugFunction", "SetValidateInputFunction", "SetDisplayMessageFunction",
                 "SetHideMessageFunction", "SetQuitFunction", "SetSystemUpdateFunction"]

        def reg(nm):
            def f(fn):
                if not isinstance(fn, Func):
                    raise ScriptError(f"Plymouth.{nm}: not a function")
                self.callbacks[nm[3:-8]] = fn
            return f

        for nm in names:
            p[nm] = Native("Plymouth." + nm, reg(nm), 1)
        p["SetMessageFunction"] = p["SetDisplayMessageFunction"]
        p["GetMode"] = Native("Plymouth.GetMode", lambda: self.mode, 0)
        return p

    def make_math(self):
        m = Hash()

        def f1(nm, fn):
            m[nm] = Native("Math." + nm, lambda v: float(fn(num(v, "Math." + nm))), 1)

        f1("Cos", math.cos)
        f1("Sin", math.sin)
        f1("Tan", math.tan)
        f1("Sqrt", math.sqrt)
        f1("Int", lambda v: int(v))
        f1("Abs", abs)
        m["ATan2"] = Native("Math.ATan2", lambda a, b: math.atan2(num(a, "y"), num(b, "x")), 2)
        m["Min"] = Native("Math.Min", lambda a, b: min(num(a, "Min"), num(b, "Min")), 2)
        m["Max"] = Native("Math.Max", lambda a, b: max(num(a, "Max"), num(b, "Max")), 2)
        m["Clamp"] = Native("Math.Clamp", lambda v, lo, hi: min(max(num(v, "Clamp"), num(lo, "lo")), num(hi, "hi")), 3)
        m["Random"] = Native("Math.Random", lambda: random.random(), 0)
        m["Pi"] = math.pi
        return m

    # ---- evaluation
    def run_file(self, path):
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.ast = Parser(scan(src)).program()
        self.top_env = Env(self.g, None)
        try:
            self.exec(self.ast, self.top_env, in_fun=False)
        except (Return, Break, Continue):
            raise ScriptError("return/break/continue at top level")

    def call_cb(self, name, *args):
        fn = self.callbacks.get(name)
        if fn is None:
            return False
        self.call(fn, [float(a) if isinstance(a, (int, float)) and not isinstance(a, bool) else a for a in args], None, 0)
        return True

    def exec(self, op, env, in_fun):
        self.ops += 1
        if self.ops > 5_000_000:
            raise ScriptError("too many steps (infinite loop?)")
        k = op[0]
        if k == "block":
            for o in op[1]:
                self.exec(o, env, in_fun)
        elif k == "exp":
            self.eval(op[1], env, in_fun)
        elif k == "if":
            if as_bool(self.eval(op[1], env, in_fun)):
                self.exec(op[2], env, in_fun)
            elif op[3] is not None:
                self.exec(op[3], env, in_fun)
        elif k == "while":
            while as_bool(self.eval(op[1], env, in_fun)):
                try:
                    self.exec(op[2], env, in_fun)
                except Break:
                    break
                except Continue:
                    continue
        elif k == "for":
            self.eval(op[1], env, in_fun)
            while as_bool(self.eval(op[2], env, in_fun)):
                try:
                    self.exec(op[4], env, in_fun)
                except Break:
                    break
                except Continue:
                    pass
                self.eval(op[3], env, in_fun)
        elif k == "dowhile":
            while True:
                try:
                    self.exec(op[1], env, in_fun)
                except Break:
                    break
                except Continue:
                    pass
                if not as_bool(self.eval(op[2], env, in_fun)):
                    break
        elif k == "return":
            if not in_fun:
                raise ScriptError(f"L{op[2]}: return outside a function")
            raise Return(None if op[1] is None else self.eval(op[1], env, in_fun))
        elif k == "break":
            raise Break()
        elif k == "continue":
            raise Continue()
        elif k == "fail":
            raise ScriptError("fail")
        elif k == "fundef":
            if in_fun:
                raise ScriptError(f"L{op[4]}: function defined inside a function (keep it top level)")
            if op[1] in self.g and not isinstance(self.g[op[1]], Func):
                raise ScriptError(f"L{op[4]}: fun {op[1]} overwrites a non-function global")
            self.g[op[1]] = Func(op[1], op[2], op[3])
        else:
            raise ScriptError(f"unknown op {k}")

    def lookup(self, name, env):
        if name in env.local:
            return env.local
        if isinstance(env.this, Hash) and name in env.this:
            return env.this
        if name in self.g:
            return self.g
        return None

    def ref(self, e, env, in_fun, direct=True):
        """Return (container, key) for an assignable expression, creating hashes like Plymouth.

        direct=False: the expression is the base of a field/index write (mutating the object
        a global names is fine; creating a fresh hash through an undefined bare name is not)."""
        k = e[0]
        if k == "var":
            name = e[1]
            cont = self.lookup(name, env)
            if cont is None:
                if not direct and in_fun:
                    raise ScriptError(f"L{e[2]}: field write through undefined '{name}' (Plymouth makes a throw-away local hash)")
                return env.local, name
            if direct and in_fun and cont is self.g and env.local is not self.g:
                raise ScriptError(f"L{e[2]}: '{name}' assigned inside a function writes the GLOBAL "
                                  f"(Plymouth scoping). Write global.{name} or local.{name}.")
            return cont, name
        if k == "member":
            base = e[1]
            if base[0] == "global":
                return self.g, e[2]
            if base[0] == "local":
                return env.local, e[2]
            cont, key = self.ref(base, env, in_fun, direct=False)
            v = cont.get(key)
            if v is None:
                v = Hash()
                cont[key] = v
            if not isinstance(v, Hash):
                raise ScriptError(f"L{e[3]}: field '.{e[2]}' set on a {type_name(v)} (Plymouth would turn it into a hash)")
            return v, e[2]
        if k == "index":
            cont, key = self.ref(e[1], env, in_fun, direct=False)
            v = cont.get(key)
            if v is None:
                v = Hash()
                cont[key] = v
            if not isinstance(v, Hash):
                raise ScriptError(f"L{e[3]}: index on a {type_name(v)}")
            return v, to_str(self.eval(e[2], env, in_fun))
        if k == "paren":
            return self.ref(e[1], env, in_fun)
        raise ScriptError(f"cannot assign to {k}")

    def eval(self, e, env, in_fun):
        k = e[0]
        if k == "num":
            return e[1]
        if k == "str":
            return e[1]
        if k == "paren":
            return self.eval(e[1], env, in_fun)
        if k == "global":
            return self.g
        if k == "local":
            return env.local
        if k == "var":
            cont = self.lookup(e[1], env)
            if cont is None:
                raise ScriptError(f"L{e[2]}: undefined variable '{e[1]}'")
            return cont[e[1]]
        if k == "member":
            base_e = e[1]
            if base_e[0] in ("global", "local"):
                cont = self.g if base_e[0] == "global" else env.local
                if e[2] not in cont:
                    raise ScriptError(f"L{e[3]}: undefined {base_e[0]}.{e[2]}")
                return cont[e[2]]
            base = self.eval(base_e, env, in_fun)
            return self.get_member(base, e[2], e[3])
        if k == "index":
            base = self.eval(e[1], env, in_fun)
            key = to_str(self.eval(e[2], env, in_fun))
            if not isinstance(base, Hash) or key not in base:
                raise ScriptError(f"L{e[3]}: undefined index [{key}]")
            return base[key]
        if k == "call":
            callee_e = e[1]
            this = None
            if callee_e[0] == "member":
                b = callee_e[1]
                if b[0] in ("global", "local"):
                    this = None
                else:
                    this = self.eval(b, env, in_fun)
                fn = self.get_member(this, callee_e[2], callee_e[3]) if this is not None else self.eval(callee_e, env, in_fun)
            else:
                fn = self.eval(callee_e, env, in_fun)
            args = [self.eval(a, env, in_fun) for a in e[2]]
            return self.call(fn, args, this, e[3])
        if k == "assign":
            op, target, value_e = e[1], e[2], e[3]
            value = self.eval(value_e, env, in_fun)
            cont, key = self.ref(target, env, in_fun)
            if op != "=":
                if key not in cont:
                    raise ScriptError(f"L{e[4]}: '{op}' on undefined '{key}'")
                value = self.arith(op[0], cont[key], value, e[4])
            cont[key] = value
            return value
        if k == "bin":
            op = e[1]
            if op == "&&":
                a = self.eval(e[2], env, in_fun)
                return self.eval(e[3], env, in_fun) if as_bool(a) else a
            if op == "||":
                a = self.eval(e[2], env, in_fun)
                return a if as_bool(a) else self.eval(e[3], env, in_fun)
            a = self.eval(e[2], env, in_fun)
            b = self.eval(e[3], env, in_fun)
            if op in ("==", "!="):
                if a is None or b is None:
                    same = a is None and b is None
                elif type(a) is not type(b):
                    raise ScriptError(f"L{e[4]}: '{op}' between {type_name(a)} and {type_name(b)}")
                else:
                    same = a == b if isinstance(a, (float, str)) else a is b
                return 1.0 if same == (op == "==") else 0.0
            if op in ("<", "<=", ">", ">="):
                a, b = num(a, f"L{e[4]} '{op}'"), num(b, f"L{e[4]} '{op}'")
                return 1.0 if {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op] else 0.0
            return self.arith(op, a, b, e[4])
        if k == "unary":
            op = e[1]
            if op == "!":
                return 0.0 if as_bool(self.eval(e[2], env, in_fun)) else 1.0
            if op == "-":
                return -num(self.eval(e[2], env, in_fun), f"L{e[3]} negate")
            cont, key = self.ref(e[2], env, in_fun)
            v = num(cont.get(key), f"L{e[3]} {op}")
            cont[key] = v + (1 if op == "++" else -1)
            return cont[key]
        if k == "postinc":
            cont, key = self.ref(e[2], env, in_fun)
            v = num(cont.get(key), f"L{e[3]} {e[1]}")
            cont[key] = v + (1 if e[1] == "++" else -1)
            return v
        if k == "lambda":
            return Func("<anon>", e[1], e[2])
        raise ScriptError(f"unknown expression {k}")

    def get_member(self, base, name, line):
        if isinstance(base, Img):
            return self.image_method(base, name)
        if isinstance(base, Spr):
            return self.sprite_method(base, name)
        if isinstance(base, Hash):
            if name not in base:
                raise ScriptError(f"L{line}: undefined field '.{name}'")
            return base[name]
        raise ScriptError(f"L{line}: '.{name}' on a {type_name(base)}")

    def arith(self, op, a, b, line):
        if op == "+" and (isinstance(a, str) or isinstance(b, str)):
            return to_str(a) + to_str(b)
        a, b = num(a, f"L{line} '{op}'"), num(b, f"L{line} '{op}'")
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op in ("/", "%"):
            if b == 0:
                raise ScriptError(f"L{line}: division by zero")
            return a / b if op == "/" else math.fmod(a, b)
        raise ScriptError(f"operator {op}")

    def call(self, fn, args, this, line):
        if isinstance(fn, Hash) and "__call__" in fn:
            fn = fn["__call__"]
        if isinstance(fn, Native):
            if not (fn.nmin <= len(args) <= fn.nmax):
                raise ScriptError(f"L{line}: {fn.name} takes {fn.nmin}..{fn.nmax} arguments, got {len(args)}")
            return fn.fn(*args)
        if isinstance(fn, Func):
            if len(args) > len(fn.params):
                raise ScriptError(f"L{line}: {fn.name} called with {len(args)} arguments, takes {len(fn.params)}")
            if len(args) < len(fn.params):
                raise ScriptError(f"L{line}: {fn.name} called with too few arguments")
            local = Hash(zip(fn.params, args))
            try:
                self.exec(fn.body, Env(local, this if isinstance(this, Hash) else None), in_fun=True)
            except Return as r:
                return r.value
            except (Break, Continue):
                raise ScriptError(f"break/continue outside a loop in {fn.name}")
            return None
        raise ScriptError(f"L{line}: calling a {type_name(fn)}")

    # ---- drawing
    def render(self, path=None, scale=1.0):
        W, H = self.width, self.height
        surf = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H)
        cr = cairo.Context(surf)
        if self.top == self.bottom:
            cr.set_source_rgb(*self.top)
        else:
            g = cairo.LinearGradient(0, 0, 0, H)
            g.add_color_stop_rgb(0, *self.top)
            g.add_color_stop_rgb(1, *self.bottom)
            cr.set_source(g)
        cr.paint()
        for s in sorted(self.sprites, key=lambda s: (s.z, s.order)):
            if s.image is None or s.opacity <= 0.0:
                continue
            cr.set_source_surface(s.image.surf, int(s.x), int(s.y))
            cr.paint_with_alpha(min(1.0, s.opacity))
        if path:
            if scale != 1.0:
                small = cairo.ImageSurface(cairo.FORMAT_RGB24, int(W * scale), int(H * scale))
                sc = cairo.Context(small)
                sc.scale(scale, scale)
                sc.set_source_surface(surf)
                sc.get_source().set_filter(cairo.FILTER_GOOD)
                sc.paint()
                small.write_to_png(path)
            else:
                surf.write_to_png(path)
        return surf
