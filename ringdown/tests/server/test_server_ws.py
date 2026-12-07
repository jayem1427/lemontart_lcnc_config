"""The /ws event stream and the fan-out from service threads."""

import asyncio
import threading

from server_harness import Harness, run, ws_collect

from ringdown.server import app as server_app
from ringdown.server.app import EventHub, _Client, dumps


def test_ws_first_message_is_state_then_live_updates():
    async def go():
        async with Harness() as h:
            ws = await h.client.ws_connect("/ws")
            first = await ws.receive_json(timeout=2)
            assert first["type"] == "state" and first["connected"] is False
            await h.connect()
            evs = await ws_collect(ws, lambda e: e["type"] == "scope")
            assert any(e["type"] == "state" and e["connected"] for e in evs)
            scope = evs[-1]
            assert scope["dt"] > 0 and set(scope["axes"]) == {"X", "Y", "Z", "A"}
            assert {"ferr", "torque_pct", "vel"} <= set(scope["axes"]["X"])
            await ws.send_json({"type": "ping"})
            await ws_collect(ws, lambda e: e["type"] == "pong")
            await ws.send_str("not json")  # ignored, connection stays up
            await ws_collect(ws, lambda e: e["type"] == "state")
            await ws.close()
    run(go())


def test_ws_tune_event_sequence():
    async def go():
        async with Harness() as h:
            await h.connect(arm="Z")
            ws = await h.client.ws_connect("/ws")
            run_id = (await h.post("/api/tune", {"axes": ["Z"]}))["run_id"]
            evs = await ws_collect(ws, lambda e: e["type"] == "tune.finished", timeout=20)
            tune = [e for e in evs if e["type"].startswith("tune.")]
            assert tune[0]["type"] == "tune.started" and tune[0]["run_id"] == run_id
            assert tune[0]["request"]["axes"] == ["Z"] and tune[0]["estimate_s"] > 0
            phases = [e["phase"] for e in tune if e["type"] == "tune.progress"]
            order = [p for i, p in enumerate(phases) if i == 0 or phases[i - 1] != p]
            assert order[:3] == ["preflight", "baseline", "speed"] and order[-2:] == ["verify", "finalize"]
            meas = [e for e in tune if e["type"] == "tune.measurement"]
            assert all(e["run_id"] == run_id and e["axis"] == "Z" for e in meas)
            assert any(e["verdict"] == "hf" and e["resonance"] for e in meas)
            fin = tune[-1]
            assert fin["status"] in ("improved", "margin_limited", "no_change")
            assert {"before", "after", "notes"} <= set(fin["summary"]["Z"])
            assert any(e["type"] == "log" for e in evs)
            await ws.close()
    run(go())


def test_ws_limit_and_stop_events():
    async def go():
        async with Harness() as h:
            await h.connect(arm="Y")
            ws = await h.client.ws_connect("/ws")
            await h.post("/api/demo/input", {"axis": "Y", "bit": 0, "active": True})
            evs = await ws_collect(ws, lambda e: e["type"] == "stop")
            limits = [e for e in evs if e["type"] == "limit"]
            assert {(e["axis"], e["side"], e["active"]) for e in limits} == {("Y", "neg", True), ("Y", "pos", True)}
            assert evs[-1]["reason"].startswith("limit Y")
            await ws.close()
    run(go())


def test_ws_cross_origin_refused():
    async def go():
        async with Harness() as h:
            r = await h.client.get("/ws", headers={"Origin": "http://evil.example"})
            assert r.status == 403
    run(go())


def test_two_clients_and_disconnect_cleanup():
    async def go():
        async with Harness() as h:
            hub = h.client.app[server_app._HUB]
            a = await h.client.ws_connect("/ws")
            b = await h.client.ws_connect("/ws")
            assert (await a.receive_json(timeout=2))["type"] == "state"
            assert (await b.receive_json(timeout=2))["type"] == "state"
            assert len(hub._clients) == 2
            await a.close()
            for _ in range(50):
                if len(hub._clients) == 1:
                    break
                await asyncio.sleep(0.02)
            assert len(hub._clients) == 1
            await h.connect()
            await ws_collect(b, lambda e: e["type"] == "state" and e["connected"])
            await b.close()
    run(go())


def test_slow_client_merges_state_and_scope_but_keeps_tune_events():
    async def go():
        c = _Client()
        for i in range(500):
            c.push("state", f'{{"type":"state","i":{i}}}')
            c.push("scope", f'{{"type":"scope","i":{i}}}')
        c.push("tune.progress", '{"type":"tune.progress","n":1}')
        c.push("log", '{"type":"log","n":2}')
        out = c.take()
        assert out[0] == '{"type":"tune.progress","n":1}' and out[1] == '{"type":"log","n":2}'
        assert sum('"scope"' in t for t in out) == server_app.MAX_SCOPE
        states = [t for t in out if '"state"' in t]
        assert states == ['{"type":"state","i":499}'] and out[-1] == states[0]
        assert c.take() == [] and not c.overflow
        for i in range(server_app.MAX_QUEUE + 1):
            c.push("log", "{}")
        assert c.overflow  # the socket gets closed rather than growing forever
    run(go())


def test_hub_accepts_events_from_other_threads():
    class Svc:
        def subscribe(self, cb):
            self.cb = cb
            return lambda: setattr(self, "cb", None)

    async def go():
        svc = Svc()
        hub = EventHub(svc)
        hub.start(asyncio.get_running_loop())
        client = hub.add()

        def worker(k):
            for i in range(200):
                svc.cb({"type": "log", "k": k, "i": i})

        threads = [threading.Thread(target=worker, args=(k,)) for k in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        await asyncio.sleep(0.05)
        got = client.take()
        assert len(got) == 800
        hub.stop()
        assert svc.cb is None
    run(go())


def test_dumps_handles_numpy_dataclasses_and_nan():
    import json

    import numpy as np

    from ringdown.contracts import LimitInput

    text = dumps({"a": np.arange(3), "b": np.float32(1.5), "c": float("nan"), "d": LimitInput(bit=2),
                  "e": [float("inf"), 1.0]})
    data = json.loads(text)
    assert data["a"] == [0, 1, 2] and data["b"] == 1.5 and data["c"] is None
    assert data["d"]["bit"] == 2 and data["e"] == [None, 1.0]
