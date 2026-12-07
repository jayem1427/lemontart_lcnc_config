# Ringdown UI

What the interface looks like, why, and where things are. The code is in
[../web/](../web/README.md) (source) and `ringdown/server/static/` (built).

![Tune screen during a run](screenshots/10-tune-running-1920.png)

## Direction: an instrument, not a dashboard

Ringdown is a measuring instrument that also moves a machine. The interface
borrows from the things that sit on a bench next to a servo drive: an
oscilloscope, a DRO, a dial indicator, a dimensioned drawing.

**Panel and glass.** There are two surfaces. Controls sit on a light, matte
panel the colour of anodised aluminium. Anything that is *measured* sits on
dark glass: the axis readouts, the traces, the spectrum, the gain ladder, the
jitter strip. If it is on glass it came from the drives; if it is on the panel
it is something you set. Nothing else is dark, and there are no cards, shadows
or gradients.

**Scope conventions for plots.** Traces use the channel colours every
four-channel scope uses (yellow, cyan, magenta, green), on a dotted graticule.
Scales are printed per division next to the channel name (`ERR 5 µm/div`)
instead of as axis ticks, and each channel has a zero marker on the left edge.
Command, following error and torque share one time base but each has its own
lane, so a 40 mm stroke and a 5 µm error are both readable.

**Drawing conventions for travel.** The travel window is drawn like a
dimension: extension lines at both ends, a datum triangle at the session
origin, a pointer where the axis is. A tripped end turns the extension line red.

**The STOP key.** It is the one loud thing: red, top right on every screen,
with the yellow edge of an E-stop station. A latched stop puts a red band with
a hazard edge across the whole window and it stays until cleared.

**Calm otherwise.** Sentence case, no icons standing in for words, no toasts.
Errors appear where they happened and stay there. Motion on screen is data
moving, nothing else; `prefers-reduced-motion` removes the one transition
there is.

### Colour

| Role | Value | Used for |
|---|---|---|
| Panel | `#d8dbd7` | page |
| Raised / well | `#e5e8e4` / `#f4f5f3` | bars and groups / inputs and keys |
| Ink | `#161a1c`, `#434b4f`, `#626b6f` | text, three steps |
| Glass | `#101c22` | every measured surface |
| Graticule | `#2c424d` | grid on glass |
| CH1 to CH4 | `#f3d34a` `#56d6e6` `#f27db8` `#86e07a` | command, error, torque, notch |
| Action | `#1b529c` | the primary key on a screen, selection, focus ring |
| Stop | `#cc2a1e` | STOP, cancel, tripped, errors |
| Caution | `#f1b62f` | warnings, a lit input lamp |
| Verdicts | `#7be0a0` `#f5b84a` `#c79bff` `#ff6b5e` | stable, ringing, high-frequency, fault |

Verdicts are never colour alone: the ladder uses a different marker shape for
each (disc, triangle, diamond, cross) and the words are written next to them.

### Type

| Face | Role | Licence |
|---|---|---|
| **Barlow Semi Condensed** 400/500/600/700 (Jeremy Tribby) | All text. A condensed grotesk in the DIN / road-sign family, the lettering of engineering drawings and equipment labels. Narrow enough for dense tables at a readable size | SIL Open Font License 1.1 |
| **B612** 400/700 (Airbus, ENAC, Intactile) | Every number: readouts, table values, plot labels. It was designed for aircraft cockpit displays, so digits stay distinct at a distance and in bad light. Figures are tabular; the decimal point is narrow, so `+10.0000` reads as one number | SIL Open Font License 1.1 |

Both are vendored as latin-subset WOFF2 in `web/src/fonts/`, with their licence
texts beside them. Nothing is fetched from a CDN.

Sizes: 16 px body, 14 px labels, 17 px section headings, 22 px page titles,
27 px axis readouts (legible from about a metre on a 24 inch 1080p screen).

### Layout

```
+-----------------------------------------------------------------------------+
| ~ Ringdown | Connect  Machine setup  Jog  Tune  ...     bus state |  STOP   |  panel
+-----------------------------------------------------------------------------+
| X +12.3456 mm  err trq | Y ...            | Z ...            | A ...        |  glass
+-----------------------------------------------------------------------------+
| (stop latched band, only while latched)                                     |
+-----------------------------------------------------------------------------+
| screen                                                                      |  panel
```

The top two rows never change. Screens are left aligned, split into sections
by a 2 px rule, and sized to fit 1366x768 without sideways scrolling. Machine
setup also fits that screen without scrolling down: the LinuxCNC import is a
dialog, and the result of a save is one line in the page head.

## Screens

| Screen | Route | What it is for |
|---|---|---|
| Connect | `#/connect` | Pick the network interface (or the simulator), scan, see the bus as a rail of drives in cable order with identity and matched profile, connect, read bus health |
| Machine setup | `#/setup` | One axis at a time: drive, unit, direction, scale (with a counts-per-unit calculator), travel window, motion limits, test move, limit inputs with live lamps, following-error trip. Import from a LinuxCNC INI (a dialog). A prompt when a change needs the bus reopened. Warnings from the service appear on the axis they belong to |
| Jog | `#/jog` | Arm and disarm, position from origin on the travel dimension, step jogs, a live error/torque strip, and a single test move with its trace |
| Tune | `#/tune` | Choose axes, mode and profile; a confirmation that lists every move; then the live run: phase timeline per axis, gain ladder, last move, spectrum with resonance and notch, event log, Cancel; then before and after |
| Drive parameters | `#/params` | The drive's parameter table by group with units and ranges. Edits collect in a diff, are confirmed, then written. Backups with restore |
| Limits | `#/limits` | Every digital input as a lamp, which ones are limits, trip history, bus timing strip chart. On synthetic data there are buttons that stand in for pressing a switch |
| Runs | `#/runs/<id>` | History of runs. Each opens to its before and after, ladders, and every measurement's trace and spectrum |

Screenshots of each, at 1920x1080 and 1366x768, are in
[screenshots/](screenshots/) (`npm run screenshots` in `web/` regenerates them).

| | |
|---|---|
| ![Connect](screenshots/01-connect-scan-1366.png) | ![Machine setup](screenshots/03-setup-1366.png) |
| ![Jog](screenshots/04-jog-1366.png) | ![Limits with a latched stop](screenshots/05-limits-1366.png) |
| ![Drive parameters](screenshots/06-params-1366.png) | ![Confirm before a run](screenshots/09-tune-confirm-1366.png) |
| ![Run finished](screenshots/11-tune-finished-1366.png) | ![Runs](screenshots/12-runs-1366.png) |
| ![Reconnect prompt](screenshots/03b-setup-reconnect-1366.png) | ![Ladder from the keyboard](screenshots/10b-tune-ladder-keyboard-1366.png) |

## Behaviour worth knowing

- **Stop.** The STOP key and the Escape key call `POST /api/stop`. Escape only
  does this while a drive is armed or a run is going; with nothing enabled it
  keeps its normal job of closing a dialog. If the server does not confirm the
  stop, a red band says so and tells the user to use the machine's E-stop.
- **Starting motion** always takes two steps for a tune run: the confirmation
  lists stroke, feed, cycles and the travel window per axis, and the start key
  stays disabled until "I am at the machine" is ticked. Jogs and the single
  test move are one click, and say on the key what they will do.
- **Writes** to a drive are never one click: edits are collected, shown as
  old and new, and confirmed.
- **Lost server.** If the WebSocket drops, an amber band says the values are
  stale; the page reconnects by itself.
- **Reloading mid-run** shows the whole run again. The page asks
  `GET /api/runs/<id>` for the events so far and rebuilds the timeline, the
  ladder, every move and the event log from them; events that arrive on the
  socket meanwhile are held and replayed after. The same happens when the
  socket drops and comes back during a run. If the server cannot give the
  events (DemoService only keeps a run once it has finished), the run view says
  it joined part way through and shows what happens from then on.
- **Keyboard.** Everything is reachable with Tab; focus is a blue ring on the
  panel and a light outline on glass. The gain ladder is one tab stop: Left and
  Right (or Up and Down) walk the steps, Home and End jump to the first and
  last, and the move and spectrum follow. Each step is also a listbox option
  with its gain, score and verdict in words, for a screen reader.
- **Saving the setup on a connected bus.** The interface, the bus cycle, which
  drive is which axis and the limit inputs are fixed when the bus is opened.
  Changing one of them turns Save into a prompt that lists what will happen
  (disarm, disconnect, save, connect again) and does it in one go. Any other
  change with an axis armed prompts to disarm first, because the origin is
  lost. Everything else saves directly and applies the next time an axis is
  armed.
- **What a peak is called.** The service reports the largest spectral peak on
  every move. The spectrum calls it a resonance only when the engine judged
  the move ringing or high-frequency; on a stable move it is marked "largest
  peak" in grey, because it is usually the test move's own harmonic.
- **Jitter.** The top bar shows worst and RMS. The worst value turns amber over
  a quarter of the cycle time and red over half. `bus.realtime: false` in the
  state adds a "not real-time" tag (the service does not send that key yet).
- **Optional state keys.** `sim` puts a "simulator" tag in the top bar;
  `fallback` with `fallback_reason` adds a one-line notice that only the
  simulator can be opened, with the reason behind "Why". Per axis,
  `profile_name` is shown on Tune and Machine setup, `tunable: false` makes
  the axis jog-and-monitor only (it cannot be ticked on Tune), and `di_labels`
  name the inputs on Machine setup and Limits. `unit` is used when the saved
  setup has not arrived yet. The UI works without any of them.

## The server side

`ringdown/server/app.py` serves the built UI and implements the HTTP API and
`/ws` from [../ARCHITECTURE.md](../ARCHITECTURE.md) on top of any
`contracts.Service`:

- Service calls block, so each runs in a thread pool. `stop`, `clear_stop` and
  `tune/cancel` use a separate small pool so they are never queued behind a
  slow call.
- Events from `Service.subscribe` arrive on worker threads and are handed to
  the event loop with `call_soon_threadsafe`. Each WebSocket keeps only the
  newest `state`, the last ten `scope` batches, and an ordered queue of
  everything else (2000 deep; a client that falls further behind is closed
  and reconnects).
- Because it can move a machine, the server refuses requests another web page
  could forge: writes and WebSockets with a foreign `Origin`, non-JSON bodies,
  and (when bound to loopback) a `Host` header that is not loopback.
- `index.html` is served `no-cache`; hashed files under `assets/` are
  immutable for a year.
- Service errors map to HTTP: `ValueError` 400, `KeyError` 404, `RuntimeError`
  and `OSError` 409, anything else 500, always as `{"error": "..."}`.

`python -m ringdown.server.demo` runs it on `DemoService`
(`ringdown/server/demo_service.py`): four synthetic A6-EC drives, live state,
jogging, limit switches, parameters with backups, and tune runs that emit the
same events the real engine does. It also registers `POST /api/demo/input`
(press a simulated switch), which exists only for services that offer
`demo_set_input`.
