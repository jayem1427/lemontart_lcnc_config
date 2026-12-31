# MQL coolant (Microject)

Coolant on this mill is minimum-quantity lubrication: an automotive fuel
injector pulsed by Dan Mills' **Microject** controller. LinuxCNC controls it
over Modbus. You set how often it pulses (Hz) and what fraction of each pulse
the valve is open (duty %). M7/M8/M9 turn it on and off as usual, so CAM output
needs no changes.

New to Modbus in LinuxCNC? Read [MODBUS.md](MODBUS.md) first.

---

## Using it

| G-code | Does |
|--------|------|
| `M201 P<Hz> Q<duty%>` | Set pulse rate (0.1–50 Hz) and duty (0–100 %) |
| `M202` | Load the all-tools recipe from `probe_basic/coolant_tools.ini` (same for every tool; T99 stays dry), then same as M201 |
| `M7` or `M8` | Injector on |
| `M9` | Injector off. Aborts also issue M9 |

```
T3 M600
M202        (the all-tools recipe)
M8
...
M9
```

`M201 P10 Q1` gives a 100 ms period with a 1 ms pulse, the controller's
default. These are custom M-codes in the 200s because LinuxCNC can't remap
M100–M199 (they're reserved for user M-files).

### Presets and tools

**Every tool gets the standard recipe, and you trim it live with FLOW
OVERRIDE.** Presets aren't tied to tools: a preset is a named Hz/duty formula.
M202 gives *any* tool the same standard recipe, which you can point at a
preset. While a program runs, the FLOW OVERRIDE on the MQL tab scales the
duty (see below). (Which preset a job should use is a CAM decision; put
`M201 P… Q…` in the program for anything different. The Fusion side isn't
wired to presets yet.) All of it lives in `probe_basic/coolant_tools.ini`,
which M202 re-reads every call, so edits need no restart:

```ini
[DEFAULT]                 ; what M202 gives every tool
PRESET = Heavy            ; optional: use this preset (the tab's ALL TOOLS card sets it)
FREQ = 10                 ; numbers used when no PRESET is named, and for
DUTY = 1                  ; keys a preset leaves out
PRESSURE = 0

[PRESET Heavy]            ; a named formula
FREQ = 10
DUTY = 2

[T99]                     ; an exception for one tool: the probe never sprays
PRESET = Dry
```

- Editing the preset `[DEFAULT]` names changes what every tool gets.
- A `[T<n>]` section is an exception for that tool only. It can name a preset
  and/or carry its own `FREQ` / `DUTY` / `PRESSURE`. The tab doesn't create
  these; the shipped file has one, T99 (touch probe) → Dry.
- T0 (empty spindle) is always dry.
- If `[DEFAULT]` or a tool names a preset that doesn't exist, M202 falls back
  to the `[DEFAULT]` numbers and shows one message saying so.

Presets on this mill (2026-12-22): **iwp023 mql** 1.1 Hz / 10.2 % (was 2 Hz / 3 % until 2026-12-22), **Light pulse**
1 Hz / 0.3 %, **Dry** 0 / 0 % (Heavy was removed). The all-tools preset is
**iwp023 mql** (`[DEFAULT] PRESET = iwp023 mql`), so every tool change (M600
runs M202) gives every cutting tool 1.1 Hz / 10.2 % (a 93 ms pulse every 909 ms); T99 stays dry. The `[DEFAULT]`
numbers, 10 Hz / 1 %, are only the fallback if that preset is deleted.
Programs from the Fusion post have `M8` but no `M202`: they rely on M600.

**During the tool change** MQL keeps spraying by default, so you can check the
nozzle still points at the new tool. `#4907 = 1` (MQL tab: **STOP IN TOOL
CHANGE**) makes `m600.ngc` send M9 before it parks and measures, and M8 again
afterwards if it was on (`REVERT: MQL OFF IN TOOL CHANGE`). The program's own M8
after each M600 turns it on anyway. LinuxCNC saves `#4907` in `linuxcnc.var`. (Until
2026-12-31 this was `#5599`, which LinuxCNC sets to 1 at every start, so the switch
turned itself back on after each restart.)

**2 Hz / 3 % was not enough on 2026-12-17.** `OP1 pocket side.ngc`, OP1-2
Outside rough, T3 (1/4" 3-flute flat), S24000: the chips welded to the
endmill. Jon is coming back with better coolant and better endmills; raise the
recipe (or FLOW OVERRIDE) before the next aluminium roughing pass.

### The MQL tab

Probe Basic's **MQL** tab is a front end for the same commands:

| Control | Does |
|---------|------|
| P slider | Pulse rate 0.1–50 Hz in 0.1 Hz steps. Squared mapping, so the slow end gets more of the travel |
| Q slider | Duty 0–100 % in 0.1 % steps. The first half of the slider covers 0–25 %, where MQL actually runs |
| Pulse preview | Draws the valve timing for the first 500 ms to scale. Blue while spraying |
| APPLY | Sends `M201 P… Q…`. Outlined amber when the screen doesn't match the machine |
| LIVE | Sends M201 automatically about 0.3 s after you let go of a slider |
| REVERT | Reloads what the machine is using now |
| M8 SPRAY ON / M9 OFF | Sends the on-screen M201 and then M8, or M9 |
| STOP IN TOOL CHANGE | Lit = M600 turns MQL off while it measures (`#4907 = 1`). Dark = keeps spraying. Only changes while no program runs |
| PRESETS list | Every `[PRESET …]` in `coolant_tools.ini`. No tool numbers: a preset is good for any tool. The one M202 uses is marked `STANDARD (M202)`. **SAVE** writes the sliders under the typed name (same name = update), **LOAD** puts a preset on the sliders, **DELETE** removes it (asks first if M202 is using it) |
| FLOW OVERRIDE | **−** / **+** change it in 10 % steps (hold to repeat), 0–300 %; **100 %** resets. Works **while a program runs** |
| STANDARD RECIPE · EVERY TOOL (M202) | Shows what M202 gives every tool, e.g. `HEAVY (10 HZ · 2 %)`, and any exceptions in the file (`EXCEPT T99 DRY`). **USE SELECTED PRESET** makes the preset selected in the list the standard recipe, **LOAD** puts the standard recipe on the sliders |

The tab edits `coolant_tools.ini` line by line, so your comments stay. These
buttons never send anything to the machine. Only APPLY, LIVE and M8/M9 do.
Presets saved by the old tab in `probe_basic/mql_presets.json` are imported
into the ini the first time the new tab opens, and the JSON is renamed
`mql_presets.json.imported`.

### Flow override

Like feed override, for oil. The standard recipe (or whatever `M201` the
program set) stays as programmed, and the override scales its **duty**: 150 %
turns 1 % duty into 1.5 %. Oil flow is proportional to duty, so 150 % is 1.5×
the oil. The pulse rate is not changed.

- It works during a program, because it doesn't use MDI. `coolant.hal` turns
  duty % into a fraction with one gain, `mult2.16.in1` (`0.01` = 100 %), and
  the tab rewrites that pin with `halcmd setp` (`0.015` = 150 %).
- It stays through tool changes and M201/M202, until you press **100 %**.
- A LinuxCNC restart puts it back to 100 %.
- The duty is clamped to 0–100 % **after** the override (`limit1.5` in
  `coolant.hal`, plus `M201`/`M202` clamp Q to 0–100), so neither a typo nor
  300 % on a high duty can make the pulse longer than the period and hold the
  injector open (issue #75).
- The header pill shows it when it isn't 100 %: `MACHINE: 10 HZ · 1 % × 150 %`.
- By hand: `halcmd setp mult2.16.in1 0.015`. Nothing else may drive that pin.
- Scaling down shortens the pulse; under about 1 ms the injector may not open
  fully (the pulse-length tile on the tab warns for the *programmed* values,
  not the overridden ones).

The APPLY / LIVE / M8 / M9 buttons are disabled while a program runs (put M201/M202 in the G-code
instead) and when the machine is off. The pulse-length readout turns amber
under 1 ms as a hint that the injector may not fully open.

---

## How it works

```
M201 P Q  ──►  analog outputs E4 (Hz), E5 (duty %)
                         │
                   coolant.hal
                   clamp Hz to 0.1–50
                   period_ms = 1000 / Hz
                   pulse_ms  = period_ms × duty / 100   (forced to 0 when off)
                         │
                         ├─► microject.coolant_period.00.float ─► holding register 2
                         └─► microject.coolant_pulse.00.float  ─► holding register 1

M7 / M8  ──►  flood OR mist (or2.5)  ──►  microject.coolant_run.00.bit  ──►  coil 1
```

Analog outputs E0–E3 belong to the laser setter. E6 (pressure) is stored but
not sent anywhere yet.

## The Microject controller

| Setting | Value |
|---------|-------|
| Adapter | FTDI USB-RS485, `/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG02XIBV-if00-port0` |
| Serial | 19200 8E1 (DIP switches can change this) |
| Slave ID | 8 |
| Power | 24 V to the board. The injector here is a GM0521994 12 V coil, which the board drives |
| Default if never configured | 1 ms pulse every 100 ms |
| Watchdog | Turns the injector off 5 s after the last valid Modbus message. mb2hal rewrites the coil twice a second to keep it alive |

Each of the four injector ports N has its own coil and two holding registers:

| Port | Coil | Pulse register | Period register | Local pot/switch |
|------|------|----------------|-----------------|------------------|
| 1 (used here) | 1 | 1 | 2 | yes |
| 2 | 2 | 3 | 4 | yes |
| 3 | 3 | 5 | 6 | no |
| 4 | 4 | 7 | 8 | no |

The numbers above are 1-based, as the Microject docs and `mbpoll` count.
`microject.mb2hal` uses 0-based addresses, so port 1 is coil 0, pulse 0,
period 1. To use port 4, change them to 3 / 6 / 7.

### Slow pulse rates

The board's firmware (github.com/dan-mills/microJect, `firmware/src/main.rs`)
runs a 1 ms tick with a 16-bit counter per channel: the period register is
whole milliseconds, 1–65535, with no clamp. So rates down to about 0.016 Hz
would work; this config stops at **0.1 Hz** (one shot every 10 s). The board
fires a pulse as soon as the coil turns on, so slow rates don't wait a full
period for the first shot.

At slow rates duty turns into a big shot: at 0.2 Hz the period is 5000 ms, so
1 % is a 50 ms pulse. Use small duties (0.1 % = 5 ms there). Pulses under
1 ms are truncated to 0 (no spray). The tab's pulse-train preview widens its
window (up to 20 s) so at least two periods show.

Registers are treated as milliseconds. If yours turn out to be 0.1 ms units,
set `[COOLANT]PULSE_SCALE` and `PERIOD_SCALE` to 10 in the INI.

## Checking it

With LinuxCNC running: `M201 P10 Q1`, then `M8`.

```bash
halcmd getp microject.coolant_run.00.bit       # TRUE
halcmd getp microject.coolant_period.00.float  # ~100
halcmd getp microject.coolant_pulse.00.float   # ~1
```

`M9` sets the run bit FALSE and the pulse to 0. To test the watchdog, unplug
the FTDI adapter while it's spraying: the injector must stop within about 5 s.

Without LinuxCNC (stop it first), see [MODBUS.md](MODBUS.md#bench-testing).

## Files

| File | Role |
|------|------|
| `microject.mb2hal` | Coil + pulse + period transactions |
| `coolant.hal` | Hz/duty → ms, M7/M8 → coil |
| `probe_basic/subroutines/m201.ngc` | The `M201` remap |
| `probe_basic/python/coolant_remap.py`, `coolant_profiles.py` | The `M202` remap, and the preset/tool file reader/writer |
| `probe_basic/python/test_coolant_profiles.py` | Tests: `python3 probe_basic/python/test_coolant_profiles.py` |
| `probe_basic/coolant_tools.ini` | Presets, the all-tools recipe, per-tool exceptions |
| `probe_basic/user_tabs/mql_control/` | MQL tab |

This isn't Probe Basic's programmable coolant nozzle feature
(`program_coolant.ngc`). Leave `#3000 = 0`.
