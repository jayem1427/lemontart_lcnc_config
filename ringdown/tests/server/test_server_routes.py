"""Every REST route in ARCHITECTURE.md, against DemoService."""

import asyncio

from server_harness import Harness, run


def axis(st, name):
    return next(a for a in st["axes"] if a["name"] == name)


def test_interfaces_and_scan():
    async def go():
        async with Harness() as h:
            ifs = await h.get("/api/interfaces")
            assert any(i["is_sim"] for i in ifs)
            assert {"name", "description", "mac", "is_sim"} <= set(ifs[0])
            slaves = await h.post("/api/scan", {"interface": "enp3s0"})
            assert [s["position"] for s in slaves] == list(range(5))
            assert slaves[0]["profile_id"] == "a6ec" and slaves[0]["profile_name"]
            assert slaves[4]["profile_id"] == "generic-cia402"
            assert await h.post("/api/scan", {"interface": "enp4s0"}) == []
            err = await h.post("/api/scan", {"interface": "nope0"}, expect=400)
            assert "nope0" in err["error"]
            await h.post("/api/scan", {}, expect=400)
    run(go())


def test_status_shape_before_and_after_connect():
    async def go():
        async with Harness() as h:
            st = await h.get("/api/status")
            assert st["type"] == "state" and st["connected"] is False and st["axes"] == []
            await h.connect()
            st = await h.get("/api/status")
            assert st["connected"] and st["sim"] and st["interface"] == "sim://a6x4"
            assert {"in_op", "cycle_us", "wkc_ok", "jitter_us_max", "jitter_us_rms",
                    "stop_latched", "stop_reason"} <= set(st["bus"])
            x = axis(st, "X")
            assert {"name", "slave", "armed", "enabled", "fault", "pos", "origin", "cmd", "vel",
                    "torque_pct", "ferr", "di", "limits", "travel", "busy", "error"} <= set(x)
            assert len(x["di"]) == 5 and x["travel"] == [-5.0, 60.0]
            assert st["tune"] == {"running": False, "run_id": "", "phase": "", "axis": ""}
            await h.post("/api/connect", expect=409)  # already connected
            st = await h.post("/api/disconnect")
            assert st["connected"] is False
    run(go())


def test_connect_with_setup_body_and_refusals():
    async def go():
        async with Harness() as h:
            setup = await h.get("/api/setup")
            setup["interface"] = "enp4s0"
            err = await h.post("/api/connect", setup, expect=409)
            assert "enp4s0" in err["error"]
            setup["interface"] = "enp3s0"
            setup["axes"] = setup["axes"][:2]
            st = await h.post("/api/connect", setup)
            assert [a["name"] for a in st["axes"]] == ["X", "Y"] and st["sim"] is False
    run(go())


def test_setup_roundtrip_warnings_and_validation():
    async def go():
        async with Harness() as h:
            setup = await h.get("/api/setup")
            assert [a["name"] for a in setup["axes"]] == ["X", "Y", "Z", "A"]
            assert setup["axes"][0]["limit_inputs"][0] == {"bit": 4, "active_high": True, "side": "both", "label": "X end stops", "source_slave": None}
            setup["axes"][0]["travel_pos"] = 12.0
            setup["axes"][1]["limit_inputs"] = []
            out = await h.put("/api/setup", setup)
            assert out["setup"]["axes"][0]["travel_pos"] == 12.0
            assert any(w.startswith("X:") and "stroke" in w for w in out["warnings"])
            assert any(w.startswith("Y:") and "limit" in w for w in out["warnings"])

            bad = await h.get("/api/setup")
            bad["axes"][1]["name"] = "X"
            assert "unique" in (await h.put("/api/setup", bad, expect=400))["error"]
            bad = await h.get("/api/setup")
            bad["axes"][0]["counts_per_unit"] = "many"
            assert "counts_per_unit" in (await h.put("/api/setup", bad, expect=400))["error"]
            bad = await h.get("/api/setup")
            bad["axes"][0]["unit"] = "furlong"
            await h.put("/api/setup", bad, expect=400)
            bad = await h.get("/api/setup")
            bad["axes"][0]["limit_inputs"] = [{"bit": 1, "side": "up"}]
            await h.put("/api/setup", bad, expect=400)
            await h.put("/api/setup", [1, 2], expect=400)
            # unknown keys from a newer UI are ignored, not fatal
            ok = await h.get("/api/setup")
            ok["future_field"] = 1
            await h.put("/api/setup", ok)
    run(go())


def test_import_linuxcnc():
    async def go():
        async with Harness() as h:
            setup = await h.post("/api/import/linuxcnc", {"ini_path": "/home/jon/linuxcnc/configs/ethercat_mill/ethercat_mill.ini"})
            assert setup["source"].endswith("ethercat_mill.ini") and setup["name"] == "ethercat_mill"
            assert len(setup["axes"]) == 4
            await h.post("/api/import/linuxcnc", {"ini_path": "/tmp/notes.txt"}, expect=400)
            await h.post("/api/import/linuxcnc", {}, expect=400)
    run(go())


def test_arm_jog_disarm():
    async def go():
        async with Harness() as h:
            await h.post("/api/axes/X/arm", expect=409)  # not connected
            await h.connect()
            await h.post("/api/axes/Q/arm", expect=404)
            err = await h.post("/api/axes/X/jog", {"distance": 1}, expect=409)
            assert "not armed" in err["error"]
            await h.post("/api/axes/X/arm")
            st = await h.get("/api/status")
            x0 = axis(st, "X")
            assert x0["armed"] and x0["enabled"] and abs(x0["origin"] - x0["cmd"]) < 1e-9
            await h.post("/api/axes/X/jog", {"distance": 1.5, "speed": 400})
            st = await h.wait_status(lambda s: not axis(s, "X")["busy"] and abs(axis(s, "X")["cmd"] - x0["origin"] - 1.5) < 1e-6)
            assert abs(axis(st, "X")["pos"] - x0["origin"] - 1.5) < 0.01
            err = await h.post("/api/axes/X/jog", {"distance": 500}, expect=400)
            assert "travel window" in err["error"]
            await h.post("/api/axes/X/jog", {"distance": "far"}, expect=400)
            await h.post("/api/axes/X/jog", {"distance": 1, "speed": -3}, expect=400)
            await h.post("/api/axes/X/jog", {}, expect=400)
            await h.post("/api/axes/X/disarm")
            assert axis(await h.get("/api/status"), "X")["armed"] is False
    run(go())


def test_stop_latches_and_clear_stop():
    async def go():
        async with Harness() as h:
            await h.connect(arm="X")
            await h.post("/api/axes/X/jog", {"distance": 20, "speed": 5})
            await h.post("/api/stop")
            st = await h.get("/api/status")
            assert st["bus"]["stop_latched"] and st["bus"]["stop_reason"] == "user stop"
            assert axis(st, "X")["busy"] is False
            err = await h.post("/api/axes/X/jog", {"distance": 1}, expect=409)
            assert "latched" in err["error"]
            await h.post("/api/clear_stop")
            assert (await h.get("/api/status"))["bus"]["stop_latched"] is False
            await h.post("/api/axes/X/jog", {"distance": 0.1})
    run(go())


def test_limit_switch_stops_motion():
    async def go():
        async with Harness() as h:
            await h.connect(arm="X")
            await h.post("/api/axes/X/jog", {"distance": -5, "speed": 400})
            st = await h.wait_status(lambda s: s["bus"]["stop_latched"])
            assert st["bus"]["stop_reason"].startswith("limit X")
            assert axis(st, "X")["limits"]["neg"] is True and axis(st, "X")["di"][4] is True
    run(go())


def test_demo_input_route():
    async def go():
        async with Harness() as h:
            await h.connect()
            await h.post("/api/demo/input", {"axis": "Y", "bit": 0, "active": True})
            st = await h.wait_status(lambda s: axis(s, "Y")["di"][0])
            assert axis(st, "Y")["limits"] == {"neg": True, "pos": True}
            assert st["bus"]["stop_latched"] is False  # nothing armed, nothing to stop
            await h.post("/api/demo/input", {"axis": "Y", "bit": 9, "active": True}, expect=400)
    run(go())


def test_params_write_backup_restore():
    async def go():
        async with Harness() as h:
            await h.connect()
            data = await h.get("/api/axes/X/params")
            keys = {s["key"] for s in data["schema"]}
            assert keys == set(data["params"])
            for s in data["schema"]:
                assert {"key", "label", "unit", "min", "max", "group", "writable", "help"} <= set(s)
            before = data["params"]["C01.01"]
            n_backups = len(await h.get("/api/axes/X/backups"))

            out = await h.put("/api/axes/X/params", {"values": {"C01.01": 44.0}})
            assert out["params"]["C01.01"] == 44.0 and out["backup_id"]
            listing = await h.get("/api/axes/X/backups")
            assert len(listing) == n_backups + 1
            assert listing[0]["id"] == out["backup_id"] and {"id", "created", "label"} <= set(listing[0])

            await h.post(f"/api/axes/X/backups/{out['backup_id']}/restore")
            assert (await h.get("/api/axes/X/params"))["params"]["C01.01"] == before

            assert "outside" in (await h.put("/api/axes/X/params", {"values": {"C01.01": 99999}}, expect=400))["error"]
            assert "read only" in (await h.put("/api/axes/X/params", {"values": {"C13.09": 0}}, expect=400))["error"]
            await h.put("/api/axes/X/params", {"values": {"C99.99": 1}}, expect=400)
            await h.put("/api/axes/X/params", {"values": {}}, expect=400)
            await h.put("/api/axes/X/params", {"values": {"C01.01": "fast"}}, expect=400)
            await h.post("/api/axes/X/backups/nope/restore", expect=404)
            await h.get("/api/axes/Q/params", expect=404)
    run(go())


def test_tune_run_and_history():
    async def go():
        async with Harness() as h:
            seeded = await h.get("/api/runs")
            assert len(seeded) == 2 and "measurements" not in seeded[0]
            await h.post("/api/tune", {"axes": ["X"]}, expect=409)  # not connected
            await h.connect()
            assert "not armed" in (await h.post("/api/tune", {"axes": ["X"]}, expect=409))["error"]
            await h.post("/api/tune", {"axes": []}, expect=400)
            await h.post("/api/tune", {"axes": ["X"], "profile": "reckless"}, expect=400)
            await h.post("/api/tune", {"axes": ["X"], "mode": "both"}, expect=400)
            await h.post("/api/axes/X/arm")
            start_gain = (await h.get("/api/axes/X/params"))["params"]["C01.01"]

            run_id = (await h.post("/api/tune", {"axes": ["X"], "profile": "balanced"}))["run_id"]
            await h.post("/api/tune", {"axes": ["X"]}, expect=409)  # already running
            await h.wait_status(lambda s: not s["tune"]["running"], timeout=20)

            runs = await h.get("/api/runs")
            assert runs[0]["run_id"] == run_id and runs[0]["status"] == "improved"
            full = await h.get(f"/api/runs/{run_id}")
            x = full["summary"]["X"]
            assert x["after"]["metrics"]["score"] < x["before"]["metrics"]["score"]
            assert x["after"]["gains"]["speed_gain_hz"] > x["before"]["gains"]["speed_gain_hz"]
            labels = [m["label"] for m in full["measurements"]]
            assert len(labels) == len(set(labels)) and "verify" in labels
            assert any(m["verdict"] == "ringing" for m in full["measurements"])
            m = full["measurements"][0]
            assert len(m["trace"]["cmd"]) == len(m["trace"]["ferr"]) == len(m["trace"]["torque_pct"]) <= 2000
            assert len(m["spectrum"]["freq_hz"]) == len(m["spectrum"]["amp"])
            # gains were written to the drive, with a backup first
            assert (await h.get("/api/axes/X/params"))["params"]["C01.01"] > start_gain
            assert any(run_id in b["label"] for b in await h.get("/api/axes/X/backups"))
            await h.get("/api/runs/nope", expect=404)
    run(go())


def test_tune_dry_run_and_cancel():
    async def go():
        async with Harness(step_s=0.05) as h:
            await h.connect(arm="XY")
            gain = (await h.get("/api/axes/Y/params"))["params"]["C01.01"]
            run_id = (await h.post("/api/tune", {"axes": ["X", "Y"], "mode": "simultaneous"}))["run_id"]
            await h.wait_status(lambda s: s["tune"]["running"])
            await asyncio.sleep(0.2)
            await h.post("/api/tune/cancel")
            st = await h.get("/api/status")
            assert st["tune"]["running"] is False
            assert (await h.get(f"/api/runs/{run_id}"))["status"] == "cancelled"
            assert (await h.get("/api/axes/Y/params"))["params"]["C01.01"] == gain
            await h.post("/api/tune/cancel")  # harmless when idle
        async with Harness() as h:
            await h.connect(arm="Y")
            gain = (await h.get("/api/axes/Y/params"))["params"]["C01.01"]
            run_id = (await h.post("/api/tune", {"axes": ["Y"], "dry_run": True}))["run_id"]
            await h.wait_status(lambda s: not s["tune"]["running"], timeout=20)
            assert (await h.get(f"/api/runs/{run_id}"))["status"] == "dry_run"
            assert (await h.get("/api/axes/Y/params"))["params"]["C01.01"] == gain
    run(go())


def test_stop_during_tune_ends_the_run():
    async def go():
        async with Harness(step_s=0.05) as h:
            await h.connect(arm="X")
            await h.post("/api/tune", {"axes": ["X"]})
            await h.wait_status(lambda s: s["tune"]["running"])
            await h.post("/api/stop")
            st = await h.wait_status(lambda s: not s["tune"]["running"])
            assert st["bus"]["stop_latched"]
    run(go())


def test_test_move():
    async def go():
        async with Harness() as h:
            await h.connect()
            await h.post("/api/test_move", {"axes": ["X"]}, expect=409)
            await h.post("/api/test_move", {"axes": []}, expect=400)
            await h.post("/api/axes/X/arm")
            out = await h.post("/api/test_move", {"axes": ["X"]})
            m = out["measurements"][0]
            assert m["axis"] == "X" and m["verdict"] in ("stable", "ringing", "hf", "fault")
            assert {"ferr_rms", "ferr_peak", "torque_peak_pct", "ms", "score"} <= set(m["metrics"])
    run(go())


def test_errors_are_json_and_routes_are_guarded():
    async def go():
        async with Harness() as h:
            c = h.client
            r = await c.get("/api/nothing")
            assert r.status == 404 and "error" in await r.json()
            r = await c.post("/api/scan", data="interface=eth0", headers={"Content-Type": "text/plain"})
            assert r.status == 415 and "error" in await r.json()
            r = await c.post("/api/scan", data="{not json", headers={"Content-Type": "application/json"})
            assert r.status == 400 and "JSON" in (await r.json())["error"]
            # a page on another origin must not be able to move the machine
            r = await c.post("/api/stop", headers={"Origin": "http://evil.example"})
            assert r.status == 403
            r = await c.get("/api/status", headers={"Host": "evil.example"})
            assert r.status == 403
            host = f"127.0.0.1:{c.port}"
            r = await c.post("/api/stop", headers={"Origin": f"http://{host}"})
            assert r.status == 200
    run(go())


def test_static_files_and_caching(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Ringdown</title>")
    (tmp_path / "assets" / "app-abc123.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("no")

    async def go():
        async with Harness(static_dir=tmp_path) as h:
            c = h.client
            r = await c.get("/")
            assert r.status == 200 and "Ringdown" in await r.text()
            assert r.headers["Cache-Control"] == "no-cache"
            r = await c.get("/assets/app-abc123.js")
            assert r.status == 200 and "immutable" in r.headers["Cache-Control"]
            assert "javascript" in r.headers["Content-Type"]
            assert (await c.get("/assets/missing.js")).status == 404
            assert (await c.get("/../secret.txt")).status in (403, 404)
            assert (await c.get("/%2e%2e/secret.txt")).status in (403, 404)
        async with Harness(static_dir=tmp_path / "empty") as h:
            r = await h.client.get("/")
            assert r.status == 200 and "has not been built" in await r.text()
    run(go())
