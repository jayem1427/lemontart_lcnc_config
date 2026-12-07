"""aiohttp application: the REST routes and the /ws event stream from
ARCHITECTURE.md, on top of any ``contracts.Service``.

    from ringdown.server.app import run
    run(service)                       # blocks; opens a window or a browser tab

The Service methods block (bus scans, SDO traffic, whole test moves), so every
call runs in a thread pool. ``stop`` and ``cancel`` get a pool of their own so
they are never queued behind a slow call. Service events arrive on worker
threads and are handed to the event loop with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import math
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from aiohttp import WSMsgType, web

from ..contracts import AxisSetup, LimitInput, MachineSetup, TuneRequest

log = logging.getLogger("ringdown.server")

STATIC_DIR = Path(__file__).parent / "static"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}

# Per-client backlog of events that must not be dropped (tune.*, limit, stop, log).
MAX_QUEUE = 2000
# Scope batches kept for a client that is not keeping up (about one second).
MAX_SCOPE = 10

_SERVICE = web.AppKey("service", object)
_HUB = web.AppKey("hub", object)
_POOL = web.AppKey("pool", ThreadPoolExecutor)
_URGENT = web.AppKey("urgent", ThreadPoolExecutor)


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


def _default(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if hasattr(obj, "tolist"):  # numpy arrays and scalars
        return obj.tolist()
    if isinstance(obj, (set, frozenset, tuple)):
        return list(obj)
    if isinstance(obj, (bytes, bytearray)):
        return obj.hex()
    if isinstance(obj, Path):
        return str(obj)
    raise TypeError(f"not JSON serialisable: {type(obj).__name__}")


def _scrub(obj: Any) -> Any:
    """Replace NaN/inf (not valid JSON) with null."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _scrub(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v) for v in obj]
    if hasattr(obj, "tolist"):
        return _scrub(obj.tolist())
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _scrub(dataclasses.asdict(obj))
    return obj


def dumps(obj: Any) -> str:
    try:
        return json.dumps(obj, default=_default, allow_nan=False, separators=(",", ":"))
    except ValueError:
        return json.dumps(_scrub(obj), default=_default, allow_nan=False, separators=(",", ":"))


def _json(data: Any, status: int = 200) -> web.Response:
    return web.Response(text=dumps(data), status=status, content_type="application/json",
                        headers={"Cache-Control": "no-store"})


def _error(message: str, status: int) -> web.Response:
    return _json({"error": message}, status)


# ---------------------------------------------------------------------------
# dict -> contracts dataclasses
# ---------------------------------------------------------------------------


class BadRequest(Exception):
    pass


def _build(cls, data: Any, what: str):
    if not isinstance(data, dict):
        raise BadRequest(f"{what} must be an object")
    names = {f.name for f in dataclasses.fields(cls)}
    unknown = sorted(set(data) - names)
    kwargs = {k: v for k, v in data.items() if k in names}
    try:
        obj = cls(**kwargs)
    except TypeError as exc:
        raise BadRequest(f"{what}: {exc}") from None
    return obj, unknown


def _num(value: Any, what: str, integer: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BadRequest(f"{what} must be a number")
    if integer and int(value) != value:
        raise BadRequest(f"{what} must be a whole number")
    return int(value) if integer else float(value)


def setup_from_dict(data: Any) -> MachineSetup:
    setup, _ = _build(MachineSetup, data, "setup")
    if not isinstance(setup.name, str) or not isinstance(setup.interface, str):
        raise BadRequest("setup: name and interface must be text")
    setup.cycle_us = _num(setup.cycle_us, "cycle_us", integer=True)
    if not isinstance(setup.axes, list):
        raise BadRequest("setup: axes must be a list")
    axes: List[AxisSetup] = []
    for i, raw in enumerate(setup.axes):
        axis, _ = _build(AxisSetup, raw, f"axes[{i}]")
        label = axis.name if isinstance(axis.name, str) and axis.name else f"axes[{i}]"
        if not isinstance(axis.name, str):
            raise BadRequest(f"{label}: name must be text")
        if axis.unit not in ("mm", "deg"):
            raise BadRequest(f"{label}: unit must be mm or deg")
        axis.slave = _num(axis.slave, f"{label}: slave", integer=True)
        axis.direction = _num(axis.direction, f"{label}: direction", integer=True)
        for f in ("counts_per_unit", "travel_neg", "travel_pos", "max_vel", "max_accel", "max_jerk", "ferr_trip"):
            setattr(axis, f, _num(getattr(axis, f), f"{label}: {f}"))
        axis.vertical = bool(axis.vertical)
        if not isinstance(axis.limit_inputs, list):
            raise BadRequest(f"{label}: limit_inputs must be a list")
        inputs: List[LimitInput] = []
        for j, li_raw in enumerate(axis.limit_inputs):
            li, _ = _build(LimitInput, li_raw, f"{label}: limit_inputs[{j}]")
            li.bit = _num(li.bit, f"{label}: limit input bit", integer=True)
            if li.side not in ("neg", "pos", "both"):
                raise BadRequest(f"{label}: limit input side must be neg, pos or both")
            li.active_high = bool(li.active_high)
            li.label = str(li.label or "")
            inputs.append(li)
        axis.limit_inputs = inputs
        if not isinstance(axis.stimulus, dict):
            raise BadRequest(f"{label}: stimulus must be an object")
        axis.stimulus = {str(k): _num(v, f"{label}: stimulus {k}") for k, v in axis.stimulus.items() if v is not None}
        axes.append(axis)
    setup.axes = axes
    return setup


def tune_request_from_dict(data: Any) -> TuneRequest:
    req, _ = _build(TuneRequest, data, "tune request")
    if not isinstance(req.axes, list) or not all(isinstance(a, str) for a in req.axes):
        raise BadRequest("tune request: axes must be a list of axis names")
    if req.mode not in ("sequential", "simultaneous"):
        raise BadRequest("tune request: mode must be sequential or simultaneous")
    if req.profile not in ("conservative", "balanced", "aggressive"):
        raise BadRequest("tune request: profile must be conservative, balanced or aggressive")
    req.dry_run = bool(req.dry_run)
    if not isinstance(req.options, dict):
        raise BadRequest("tune request: options must be an object")
    return req


# ---------------------------------------------------------------------------
# Event fan-out
# ---------------------------------------------------------------------------


class _Client:
    """One WebSocket. 'state' keeps only the newest, 'scope' keeps the last few,
    everything else is queued in order up to MAX_QUEUE."""

    def __init__(self) -> None:
        self.state: Optional[str] = None
        self.scope: List[str] = []
        self.queue: List[str] = []
        self.dropped = 0
        self.wake = asyncio.Event()
        self.overflow = False

    def push(self, kind: str, text: str) -> None:
        if kind == "state":
            self.state = text
        elif kind == "scope":
            self.scope.append(text)
            if len(self.scope) > MAX_SCOPE:
                del self.scope[0]
                self.dropped += 1
        else:
            if len(self.queue) >= MAX_QUEUE:
                self.overflow = True
            else:
                self.queue.append(text)
        self.wake.set()

    def take(self) -> List[str]:
        out = self.queue
        self.queue = []
        out.extend(self.scope)
        self.scope = []
        if self.state is not None:
            out.append(self.state)
            self.state = None
        self.wake.clear()
        return out


class EventHub:
    """Bridges Service.subscribe (any thread) to the WebSocket clients (loop thread)."""

    def __init__(self, service: Any) -> None:
        self._service = service
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._clients: List[_Client] = []
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._closed = False

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._unsubscribe = self._service.subscribe(self._on_event)

    def stop(self) -> None:
        self._closed = True
        if self._unsubscribe is not None:
            try:
                self._unsubscribe()
            except Exception:  # pragma: no cover
                log.exception("unsubscribe failed")
            self._unsubscribe = None
        for c in self._clients:
            c.wake.set()

    # Called on whatever thread the service emits from.
    def _on_event(self, event: Dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or self._closed or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._dispatch, event)
        except RuntimeError:  # loop shut down between the check and the call
            pass

    def _dispatch(self, event: Dict[str, Any]) -> None:
        if not self._clients:
            return
        try:
            text = dumps(event)
        except Exception:
            log.exception("dropping an event that cannot be serialised")
            return
        kind = event.get("type", "") if isinstance(event, dict) else ""
        for c in self._clients:
            c.push(kind, text)

    def add(self) -> _Client:
        c = _Client()
        self._clients.append(c)
        return c

    def remove(self, c: _Client) -> None:
        if c in self._clients:
            self._clients.remove(c)

    @property
    def closed(self) -> bool:
        return self._closed


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


def _host_only(value: str) -> str:
    value = value.strip().lower()
    if value.startswith("["):
        return value.split("]")[0] + "]"
    return value.rsplit(":", 1)[0] if ":" in value else value


def _make_guard(bound_host: str):
    """This server moves machines. Refuse requests another web page could forge:
    a Host header that is not ours (DNS rebinding, only checked when bound to
    loopback) and cross-origin writes or WebSockets."""
    check_host = bound_host in LOOPBACK_HOSTS

    @web.middleware
    async def guard(request: web.Request, handler):
        host = request.headers.get("Host", "")
        if check_host and _host_only(host) not in LOOPBACK_HOSTS:
            return _error("Unexpected Host header", 403)
        origin = request.headers.get("Origin")
        is_ws = request.path == "/ws"
        if origin and (is_ws or request.method not in ("GET", "HEAD", "OPTIONS")):
            if origin.split("://", 1)[-1].lower() != host.lower():
                return _error("Cross-origin request refused", 403)
        if request.path.startswith("/api/") and request.method in ("POST", "PUT") and request.can_read_body:
            if request.content_type != "application/json":
                return _error("Send JSON (Content-Type: application/json)", 415)
        return await handler(request)

    return guard


@web.middleware
async def _errors(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException as exc:
        if request.path.startswith("/api/") and exc.status >= 400:
            return _error(exc.reason or "error", exc.status)
        raise
    except BadRequest as exc:
        return _error(str(exc), 400)
    except (KeyError, LookupError) as exc:
        msg = exc.args[0] if exc.args and isinstance(exc.args[0], str) else str(exc)
        return _error(msg or "Not found", 404)
    except (ValueError, TypeError) as exc:
        return _error(str(exc) or "Bad request", 400)
    except NotImplementedError as exc:
        return _error(str(exc) or "Not supported by this service", 501)
    except (RuntimeError, PermissionError, OSError) as exc:
        # The service refused: not connected, stop latched, busy, bus error.
        return _error(str(exc) or exc.__class__.__name__, 409)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("unhandled error in %s %s", request.method, request.path)
        return _error(f"{exc.__class__.__name__}: {exc}", 500)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def _call(request: web.Request, fn: Callable, *args, urgent: bool = False):
    pool = request.app[_URGENT if urgent else _POOL]
    return await asyncio.get_running_loop().run_in_executor(pool, lambda: fn(*args))


async def _body(request: web.Request, required: bool = True) -> Any:
    if not request.can_read_body:
        if required:
            raise BadRequest("A JSON body is required")
        return None
    raw = await request.text()
    if not raw.strip():
        if required:
            raise BadRequest("A JSON body is required")
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BadRequest(f"Body is not valid JSON: {exc.msg}") from None


def _svc(request: web.Request) -> Any:
    return request.app[_SERVICE]


def _axis(request: web.Request) -> str:
    return request.match_info["axis"]


async def interfaces(request):
    return _json(await _call(request, _svc(request).interfaces))


async def scan(request):
    body = await _body(request)
    iface = body.get("interface") if isinstance(body, dict) else None
    if not isinstance(iface, str) or not iface:
        raise BadRequest("interface is required")
    return _json(await _call(request, _svc(request).scan, iface))


async def connect(request):
    body = await _body(request, required=False)
    svc = _svc(request)
    if body:
        setup = setup_from_dict(body)
    else:
        setup = await _call(request, svc.get_setup)
    await _call(request, svc.connect, setup)
    return _json(await _call(request, svc.status))


async def disconnect(request):
    svc = _svc(request)
    await _call(request, svc.disconnect)
    return _json(await _call(request, svc.status))


async def status(request):
    return _json(await _call(request, _svc(request).status))


async def get_setup(request):
    return _json(await _call(request, _svc(request).get_setup))


async def put_setup(request):
    svc = _svc(request)
    setup = setup_from_dict(await _body(request))
    warnings = await _call(request, svc.put_setup, setup)
    return _json({"setup": await _call(request, svc.get_setup), "warnings": list(warnings or [])})


async def import_linuxcnc(request):
    body = await _body(request)
    path = body.get("ini_path") if isinstance(body, dict) else None
    if not isinstance(path, str) or not path.strip():
        raise BadRequest("ini_path is required")
    return _json(await _call(request, _svc(request).import_linuxcnc, path.strip()))


async def arm(request):
    await _call(request, _svc(request).arm, _axis(request))
    return _json({"ok": True})


async def disarm(request):
    await _call(request, _svc(request).disarm, _axis(request))
    return _json({"ok": True})


async def jog(request):
    body = await _body(request)
    if not isinstance(body, dict):
        raise BadRequest("Body must be an object")
    distance = _num(body.get("distance"), "distance")
    speed = body.get("speed")
    if speed is not None:
        speed = _num(speed, "speed")
        if speed <= 0:
            raise BadRequest("speed must be greater than zero")
    await _call(request, _svc(request).jog, _axis(request), distance, speed)
    return _json({"ok": True})


async def stop(request):
    await _call(request, _svc(request).stop, urgent=True)
    return _json({"ok": True})


async def clear_stop(request):
    await _call(request, _svc(request).clear_stop, urgent=True)
    return _json({"ok": True})


async def get_params(request):
    return _json(await _call(request, _svc(request).read_params, _axis(request)))


async def put_params(request):
    body = await _body(request)
    values = body.get("values") if isinstance(body, dict) else None
    if not isinstance(values, dict) or not values:
        raise BadRequest("values must be an object of parameter key to number")
    clean = {str(k): _num(v, f"{k}") for k, v in values.items()}
    return _json(await _call(request, _svc(request).write_params, _axis(request), clean))


async def backups(request):
    return _json(await _call(request, _svc(request).list_backups, _axis(request)))


async def restore(request):
    result = await _call(request, _svc(request).restore_backup, _axis(request), request.match_info["id"])
    return _json(result if result is not None else {"ok": True})


async def tune(request):
    req = tune_request_from_dict(await _body(request))
    run_id = await _call(request, _svc(request).start_tune, req)
    return _json({"run_id": run_id})


async def tune_cancel(request):
    await _call(request, _svc(request).cancel_tune, urgent=True)
    return _json({"ok": True})


async def runs(request):
    return _json(await _call(request, _svc(request).list_runs))


async def run_detail(request):
    return _json(await _call(request, _svc(request).get_run, request.match_info["id"]))


async def test_move(request):
    body = await _body(request)
    axes = body.get("axes") if isinstance(body, dict) else None
    if not isinstance(axes, list) or not axes or not all(isinstance(a, str) for a in axes):
        raise BadRequest("axes must be a list of axis names")
    return _json(await _call(request, _svc(request).test_move, axes))


async def demo_input(request):
    """Only registered when the service is a simulator that offers it."""
    body = await _body(request)
    if not isinstance(body, dict):
        raise BadRequest("Body must be an object")
    axis = body.get("axis")
    if not isinstance(axis, str):
        raise BadRequest("axis is required")
    bit = _num(body.get("bit"), "bit", integer=True)
    await _call(request, _svc(request).demo_set_input, axis, bit, bool(body.get("active")))
    return _json({"ok": True})


async def websocket(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=20.0, compress=False, max_msg_size=64 * 1024)
    await ws.prepare(request)
    hub: EventHub = request.app[_HUB]
    client = hub.add()

    async def sender() -> None:
        while not ws.closed and not hub.closed:
            await client.wake.wait()
            if client.overflow:
                await ws.close(code=1013, message=b"client too slow")
                return
            for text in client.take():
                await ws.send_str(text)

    task = asyncio.create_task(sender())
    try:
        # A fresh client gets the current state straight away.
        try:
            client.push("state", dumps(await _call(request, _svc(request).status)))
        except Exception:  # noqa: BLE001
            log.exception("status() failed for a new WebSocket")
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("type") == "ping":
                    client.push("pong", '{"type":"pong"}')
            elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                break
    finally:
        hub.remove(client)
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, ConnectionError, RuntimeError):
            pass
    return ws


# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------

_NO_UI = """<!doctype html><meta charset="utf-8"><title>Ringdown</title>
<body style="font:16px/1.5 system-ui;max-width:40rem;margin:4rem auto;padding:0 1rem">
<h1>Ringdown: the UI has not been built</h1>
<p>The server is running, but <code>ringdown/server/static/index.html</code> is missing.</p>
<pre>cd ringdown/web
npm install
npm run build</pre>
<p>The API is at <a href="/api/status">/api/status</a>.</p>"""


def _static_handlers(static_dir: Path):
    root = static_dir.resolve()

    async def index(request: web.Request) -> web.StreamResponse:
        path = root / "index.html"
        if not path.is_file():
            return web.Response(text=_NO_UI, content_type="text/html", headers={"Cache-Control": "no-cache"})
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def asset(request: web.Request) -> web.StreamResponse:
        rel = request.match_info["path"]
        path = (root / rel).resolve()
        if root not in path.parents or not path.is_file():
            raise web.HTTPNotFound()
        hashed = rel.startswith("assets/")
        cache = "public, max-age=31536000, immutable" if hashed else "no-cache"
        return web.FileResponse(path, headers={"Cache-Control": cache})

    return index, asset


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------


def create_app(service: Any, host: str = "127.0.0.1", static_dir: Optional[Path] = None) -> web.Application:
    app = web.Application(middlewares=[_errors, _make_guard(host)], client_max_size=4 * 1024 * 1024)
    hub = EventHub(service)
    app[_SERVICE] = service
    app[_HUB] = hub
    app[_POOL] = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ringdown-svc")
    app[_URGENT] = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ringdown-stop")

    async def on_startup(app: web.Application) -> None:
        hub.start(asyncio.get_running_loop())

    async def on_shutdown(app: web.Application) -> None:
        hub.stop()

    async def on_cleanup(app: web.Application) -> None:
        app[_POOL].shutdown(wait=False, cancel_futures=True)
        app[_URGENT].shutdown(wait=False, cancel_futures=True)

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    app.on_cleanup.append(on_cleanup)

    r = app.router
    r.add_get("/api/interfaces", interfaces)
    r.add_post("/api/scan", scan)
    r.add_post("/api/connect", connect)
    r.add_post("/api/disconnect", disconnect)
    r.add_get("/api/status", status)
    r.add_get("/api/setup", get_setup)
    r.add_put("/api/setup", put_setup)
    r.add_post("/api/import/linuxcnc", import_linuxcnc)
    r.add_post("/api/axes/{axis}/arm", arm)
    r.add_post("/api/axes/{axis}/disarm", disarm)
    r.add_post("/api/axes/{axis}/jog", jog)
    r.add_post("/api/stop", stop)
    r.add_post("/api/clear_stop", clear_stop)
    r.add_get("/api/axes/{axis}/params", get_params)
    r.add_put("/api/axes/{axis}/params", put_params)
    r.add_get("/api/axes/{axis}/backups", backups)
    r.add_post("/api/axes/{axis}/backups/{id}/restore", restore)
    r.add_post("/api/tune", tune)
    r.add_post("/api/tune/cancel", tune_cancel)
    r.add_get("/api/runs", runs)
    r.add_get("/api/runs/{id}", run_detail)
    r.add_post("/api/test_move", test_move)
    if callable(getattr(service, "demo_set_input", None)):
        r.add_post("/api/demo/input", demo_input)
    r.add_get("/ws", websocket)

    async def api_404(request: web.Request) -> web.Response:
        return _error(f"No such route: {request.method} {request.path}", 404)

    r.add_route("*", "/api/{tail:.*}", api_404)

    index, asset = _static_handlers(static_dir or STATIC_DIR)
    r.add_get("/", index)
    r.add_get("/index.html", index)
    r.add_get("/{path:.+}", asset)
    return app


def _open_ui(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        log.info("Open %s in a browser", url)


def run(service: Any, host: str = "127.0.0.1", port: int = 8765, open_window: bool = True) -> None:
    """Serve the UI and block until interrupted (or until the window closes)."""
    app = create_app(service, host=host)
    shown = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    url = f"http://{shown}:{port}/"

    webview = None
    if open_window:
        try:
            import webview  # type: ignore  # pywebview, optional
        except Exception:  # noqa: BLE001
            webview = None

    if webview is None:
        async def announce(app: web.Application) -> None:
            print(f"Ringdown is at {url}  (Ctrl+C to quit)", flush=True)
            if open_window:
                asyncio.get_running_loop().call_later(0.3, _open_ui, url)

        app.on_startup.append(announce)
        web.run_app(app, host=host, port=port, print=None, handle_signals=True)
        return

    # pywebview owns the main thread, so the server runs on its own.
    ready = threading.Event()
    failure: List[BaseException] = []
    state: Dict[str, Any] = {}

    def serve() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(app, handle_signals=False)
        try:
            loop.run_until_complete(runner.setup())
            loop.run_until_complete(web.TCPSite(runner, host, port).start())
        except BaseException as exc:  # noqa: BLE001
            failure.append(exc)
            ready.set()
            return
        state["loop"] = loop
        ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(runner.cleanup())
            loop.close()

    thread = threading.Thread(target=serve, name="ringdown-http", daemon=True)
    thread.start()
    ready.wait()
    if failure:
        raise failure[0]
    try:
        webview.create_window("Ringdown", url, width=1440, height=900, min_size=(1280, 720))
        webview.start()
    finally:
        loop = state.get("loop")
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5.0)
