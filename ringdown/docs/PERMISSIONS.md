# Permissions for real hardware

The simulator (`sim://…`) needs nothing. Talking to real drives needs two
things from the operating system: a raw socket on the EtherCAT network port,
and (for good timing) real-time scheduling. Ringdown does not need to run as
root and should not.

## Before anything else: one master at a time

Ringdown is its own EtherCAT master. It cannot share the port with LinuxCNC.

1. Close LinuxCNC.
2. Stop the IgH master: `sudo systemctl stop ethercat` (or `sudo ethercatctl stop`).
3. If the IgH master uses a **native** driver (this mill does: `ec_e1000e`),
   the port is not a normal network interface while that driver is loaded, and
   Ringdown will not see it. Stopping the service unloads it. If the port is
   still missing afterwards, load the stock driver for the session:

   ```sh
   sudo modprobe e1000e
   ```

   Going back: `sudo rmmod e1000e`, then `sudo systemctl start ethercat`. Use
   stop → rmmod → start, not `restart` (see the repo's `docs/SETUP.md`).
4. Tell NetworkManager to leave the port alone, or it will send DHCP and IPv6
   frames onto the EtherCAT wire:
   `nmcli device set <ifname> managed no`

These commands need `sudo` and are yours to run; Ringdown never tries.

Ringdown checks this itself. Scanning or connecting while the IgH master is
loaded is refused with a message that names what it found and the command
above. To ask without connecting:

```sh
~/.local/lib/ringdown/venv/bin/python3 -m ringdown.bus.rt conflict <ifname>
```

The first time on a machine, follow `FIRST_RUN.md`: it goes from this check
through a bus check that cannot enable a drive, before anything moves.

## Linux: what the core asks for

| Need | Why | Without it |
|---|---|---|
| `CAP_NET_RAW` | Open a raw packet socket on the EtherCAT port | Connect fails with a message that points here |
| `CAP_SYS_NICE` or an `rtprio` limit | `SCHED_FIFO` for the cyclic thread | Runs with normal scheduling; jitter is worse and the status shows "not real-time" |
| `CAP_IPC_LOCK` or a `memlock` limit | `mlockall`, no page faults in the cyclic thread | Runs unlocked; the status says so |
| Write access to `/dev/cpu_dma_latency` | Keep the CPU out of deep sleep states while connected | Skipped silently; on this PC the `performance` governor already helps |

Only the first one is required. A PREEMPT_RT kernel (the mill PC has one)
plus the next two is what makes the timing good.

### Recommended: group limits for timing, a capability for the socket

Real-time priority and memory locking can be granted to a group with no
capabilities at all. Create `/etc/security/limits.d/99-ringdown.conf`:

```
@realtime  -  rtprio   90
@realtime  -  memlock  unlimited
```

```sh
sudo groupadd -f realtime
sudo usermod -aG realtime $USER      # log out and in again
```

The raw socket does need a capability. File capabilities go on a binary, and
the binary here is the Python interpreter, so give it to a **private copy**
inside the project's virtual environment, never to `/usr/bin/python3`:

```sh
python3 -m venv --copies ~/ringdown-venv        # --copies: a real file, not a symlink
~/ringdown-venv/bin/pip install -e ringdown
sudo setcap cap_net_raw+ep ~/ringdown-venv/bin/python3
getcap ~/ringdown-venv/bin/python3              # check
```

If you skip the limits file, add the other two to the same command:
`sudo setcap cap_net_raw,cap_sys_nice,cap_ipc_lock+ep ~/ringdown-venv/bin/python3`.

Trade-offs you should know about:

- **Anything run with that interpreter gets the capability**, not just
  Ringdown. `CAP_NET_RAW` lets a program sniff and forge packets on every
  interface. Keep the venv owned by you, don't use it for other projects, and
  don't make it world-writable.
- A binary with file capabilities runs in "secure execution" mode: the loader
  **ignores `LD_LIBRARY_PATH` and `LD_PRELOAD`**. Ringdown loads its library by
  full path, so it is not affected, but the AddressSanitizer test run (which
  uses `LD_PRELOAD`) has to use a different interpreter.
- `setcap` is lost when the file is replaced: re-run it after recreating the
  venv or upgrading Python inside it.
- It does not work on filesystems mounted `nosuid`, and not through a symlink
  (hence `--copies`).

### Alternatives

| Approach | Good | Bad |
|---|---|---|
| `sudo ringdown` | Nothing to set up | The web server, the browser-facing code and every dependency run as root. Not recommended |
| `systemd` unit with `AmbientCapabilities=CAP_NET_RAW CAP_SYS_NICE CAP_IPC_LOCK`, `User=you`, `LimitRTPRIO=90`, `LimitMEMLOCK=infinity` | No capability on any file; easy to switch on and off; clean logs | Needs a unit file; started with `systemctl`, not from a terminal |
| One-off: `sudo capsh --caps='cap_net_raw,cap_sys_nice,cap_ipc_lock+eip cap_setpcap,cap_setuid,cap_setgid+ep' --keep=1 --user=$USER --addamb=cap_net_raw,cap_sys_nice,cap_ipc_lock -- -c 'ringdown'` | No permanent change | Long command, needs `sudo` each time |
| A small separate helper binary that holds the capability | The capability is on a tiny program, not on Python | Not built: the core is a library loaded into the Python process today |

If Ringdown is later packaged for other people, the systemd unit is the one to
ship.

### Checking

After connecting, the status panel (and `RtBus.snapshot_extra()`) shows
`rt_scheduled`, `memory_locked`, a note that names what was refused, and the
jitter figures. With everything granted on the PREEMPT_RT kernel, expect
jitter in the tens of microseconds. Hundreds of microseconds or overruns means
the thread is not real-time: fix that before tuning.

Useful commands:

```sh
ulimit -r ; ulimit -l                   # rtprio and memlock limits of this shell
getcap ~/ringdown-venv/bin/python3
ip -br link                             # interface names
```

## Windows

Best effort. CI builds the core and runs the simulator tests on Windows; real
drives have not been tried there. The simulator works without Npcap.

- Install **Npcap** (https://npcap.com), with "WinPcap API-compatible mode"
  ticked. SOEM uses it to send and receive raw frames. Npcap's free licence is
  for personal use on a limited number of machines; check it before
  redistributing.
- Run Ringdown from a normal account. Npcap can be installed so that only
  administrators may capture; if so, either run elevated or reinstall without
  that restriction.
- Interfaces are listed by their Npcap device name (`\Device\NPF_{…}`).
- Windows is not a real-time system. The core raises its thread priority and
  uses a high-resolution timer, but expect jitter in the hundreds of
  microseconds, and more under load. Disable power saving on the network
  adapter ("Energy Efficient Ethernet", "Green Ethernet") and use the High
  Performance power plan. It is fine for looking at drives and for gentle
  moves; do the real tuning from the Linux machine.
