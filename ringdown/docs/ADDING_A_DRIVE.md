# Adding a drive

![Drive parameters screen](screenshots/06-params-1920.png)

*A drive profile is what fills this screen: the parameter list, units, limits and groups.*

Ringdown talks to every drive through a **drive profile**: one Python file in
`ringdown/ringdown/drives/`. The registry picks up any module there that
defines `PROFILE` (or a list `PROFILES`), so adding a drive is one new file
and no other code changes.

Without a profile a CiA402 drive still works with the generic profile
(`generic_cia402.py`): you can scan it, arm it, jog it, watch its inputs and
run test moves. Tuning says "no gain map for this drive", because the loop
gain objects are different on every vendor's drive.

Use `a6ec.py` (StepperOnline A6-EC) as the worked example.

## What you need from the drive's manual

1. **Identity**: vendor ID and product code (`ringdown scan IFACE` prints them).
2. **PDO mapping**: which objects can be mapped, and their bit lengths.
3. **The gain objects**: index, subindex, size, unit and scaling of
   - speed (velocity) loop gain
   - position loop gain
   - speed loop integral time
   - torque filter cutoff (optional)
   - one manual notch filter: frequency, width, depth (optional)
   - torque feed-forward gain and its on/off source (optional)
   - the switch that turns the drive's own auto-tuning off (optional)
4. **Whether writes are stored** in non-volatile memory automatically.
5. **Whether gains can be written while the drive is enabled.**
6. **Where the raw digital inputs are** (object and bit layout).

## The file

```python
# ringdown/ringdown/drives/acme_s7.py
from ..contracts import PdoEntry
from .base import DiInput, DriveProfile, ParamDef, TuningMap, standard_cia402_params


class AcmeS7(DriveProfile):
    id = "acme-s7"                  # stored in setups and backups: never change it
    name = "ACME S7 servo"

    vendor_id = 0x00000ABC
    product_codes = (0x00001234, 0x00001235)   # empty tuple = any product of the vendor

    # What the real-time core maps. The roles tell the core what each entry is.
    rx_pdos = (                                  # master -> drive (0x1600)
        PdoEntry(0x6040, 0, 16, "controlword"),
        PdoEntry(0x607A, 0, 32, "target_position"),
        PdoEntry(0x6060, 0, 8, "modes_of_operation"),
    )
    tx_pdos = (                                  # drive -> master (0x1A00)
        PdoEntry(0x6041, 0, 16, "statusword"),
        PdoEntry(0x6061, 0, 8, "modes_display"),
        PdoEntry(0x6064, 0, 32, "position_actual"),
        PdoEntry(0x606C, 0, 32, "velocity_actual"),
        PdoEntry(0x6077, 0, 16, "torque_actual"),
        PdoEntry(0x60F4, 0, 32, "following_error"),
        PdoEntry(0x60FD, 0, 32, "digital_inputs"),
    )

    # Written in PREOP on every connect. NEVER put loop gains here.
    startup_sdos = ()

    params = (
        ParamDef("vel_kp", "P2.01 velocity loop gain", 0x2002, 0x02, size=2,
                 scale=0.1, unit="Hz", group="Gains", min=1.0, max=2000.0,
                 default=40.0, decimals=1, requires_disable=False,
                 help="Higher = stiffer, until the axis rings."),
        ParamDef("pos_kp", "P2.00 position loop gain", 0x2002, 0x01, size=2,
                 scale=0.1, unit="rad/s", group="Gains", min=1.0, max=2000.0,
                 default=40.0, decimals=1),
        ParamDef("vel_ti", "P2.02 velocity integral time", 0x2002, 0x03, size=2,
                 scale=0.01, unit="ms", group="Gains", min=0.15, max=512.0,
                 default=20.0, decimals=2),
        *standard_cia402_params(),               # 0x6065, 0x6066, 0x6072
    )

    tuning = TuningMap(
        speed_gain_hz="vel_kp",
        pos_gain_rad_s="pos_kp",
        integral_ms="vel_ti",
    )

    di_inputs = (DiInput(16, "DI1"), DiInput(17, "DI2"), DiInput(18, "DI3"))
    stores_writes_in_eeprom = False


PROFILE = AcmeS7()
```

## Reference

### `ParamDef`

| field | meaning |
|---|---|
| `key` | stable name used in the API, backups and exports |
| `label` | what the UI shows (the panel parameter number helps the user) |
| `index`, `sub`, `size`, `signed` | the object: size in **bytes** (1, 2 or 4) |
| `scale` | display value = raw x scale. `AXIS_UNIT` (from `base`) means the raw value is encoder counts and is shown in mm / deg using the axis' counts per unit (this is how `0x6065` works) |
| `unit`, `group`, `decimals`, `help` | presentation |
| `min`, `max` | display units. Writes are refused outside this range by the service and clamped by the profile |
| `default` | factory default, used by the Python simulator only. Never written to a drive |
| `writable` | `False` for read-only objects (they are shown, never written) |
| `requires_disable` | `True` if the drive only accepts the write while disabled. Ringdown then disables the axis, writes, re-enables, and waits for it to settle before moving |

### `TuningMap`

Maps the engine's roles to your parameter keys. The engine's ladder uses
rules of thumb in fixed units, so **convert with `scale` if your drive uses
other units**:

| role | unit the engine expects | note |
|---|---|---|
| `speed_gain_hz` | Hz | required |
| `pos_gain_rad_s` | rad/s (= 1/s) | required. The ladder aims for about 2 x the speed gain in Hz |
| `integral_ms` | ms, **lower = stronger** | required. If your drive has an integral *gain* (higher = stronger), there is no linear scale that fits: leave tuning off until the engine supports it |
| `torque_filter_hz` | Hz | optional. Caps the speed gain at a quarter of it |
| `manual_mode`, `manual_mode_value` | - | optional. Written once so the drive's own auto-tuner does not fight the engine |
| `notch_freq_hz`, `notch_width_pct`, `notch_depth_pct` | Hz, %, % (lower = deeper) | optional. `notch_disabled_hz` is the frequency value that means "off" |
| `torque_ff_pct`, `torque_ff_source` | %, nonzero = on | optional. The engine only adjusts the amount when the source is already on |

Roles you leave out are simply not tuned. A profile with `tuning = None` is
monitor-and-jog only.

### Other attributes

| attribute | default | meaning |
|---|---|---|
| `ferr_window_key` | `"following_error"` | parameter key of the following-error window (0x6065). The engine widens it for a run and restores it afterwards |
| `torque_limit` | `SdoRef(0x6072, 0, 2)` | read once per run: the torque guard is 80 % of it |
| `torque_pct_per_raw` | `0.1` | 0x6077 / 0x6072 scaling (CiA402: 0.1 % of rated torque per count) |
| `di_inputs` | `()` | which bits of the `digital_inputs` PDO word are physical inputs, and their names. A limit input in the axis setup is a bit number in that same word |
| `stores_writes_in_eeprom` | `False` | shown to the user: on such a drive every write is permanent and undo means "restore a backup" |

Override `match(vendor_id, product_code, revision)` only if identity needs
more than vendor + product (return 0 for "not mine", a higher score wins).

## Rules

* **No loop gains in `startup_sdos`.** They would overwrite the user's tune
  on every connect. Keep the list empty unless the drive cannot run CSP
  without a setting, and remember that on some drives every SDO write is
  stored permanently.
* **Read before you trust.** A parameter that fails to read is never
  written: the engine only touches what it read at the start of a run.
* **Check the scaling on a real drive** before tuning: read the parameters in
  the app and compare with the drive's panel or vendor software.

## Testing a new profile

1. Add a round-trip test like `tests/engine/test_drives.py` does for the
   A6-EC (display -> raw -> display for every parameter).
2. `ringdown scan IFACE` must show your profile id next to the drive.
3. In the app: open Parameters, compare every value with the drive's own
   display. Change one harmless value by one step, read it back, restore the
   backup.
4. Run a **dry run** first (`ringdown tune --axis X --dry-run`): it measures
   the baseline and writes nothing.
5. Then tune with the `conservative` profile and a short stroke.
