#!/usr/bin/env bash
# the whole LinuxCNC of the mill (task, interpreter, motion, HAL, the mill's own launcher and config) with stand-in drives, in a
# private view of files, processes and network. Called by ../run.sh full, which builds the trees.
set -euo pipefail
H=$(cd "$(dirname "$0")" && pwd); W=${WORK:?call ../run.sh full}; F=$W/full
[[ $(id -u) == 0 ]] || { echo "skipped: needs root for a private view of the files"; exit 0; }
[[ -d $W/config ]] || { git clone -q "${CONFIG_REPO:-https://github.com/jayem1427/lemontart_lcnc_config}" "$W/config"; git -C "$W/config" checkout -q --detach ${CONFIG_COMMIT:-4876020}; }
mkdir -p "$F" "$W/bin"; cp -r "$H"/. "$F/"; chmod +x "$F"/stubs/bin/* "$F"/hostbin/*; grep -rl '@W@' "$F" --exclude-dir=runs --exclude-dir='layer_*' --exclude=run.sh | xargs -r sed -i "s#@W@#$W#g"; ln -sfn "$(command -v "${PYTHON:-python3}")" "$W/bin/python3"
for t in jerk old fixed; do [[ -e $F/layer_$t/MILL_READY ]] || bash "$F/build_layer.sh" $t > "$F/layer_$t.log" 2>&1 || { tail -20 "$F/layer_$t.log"; exit 1; }; done
if [[ ! -d $W/config-fixed ]]; then cp -r "$W/config" "$W/config-fixed"; patch -d "$W/config-fixed" -p1 -s < "$H/../patches/config-corner-tolerance-after-stop.patch"; fi
echo "1. A fault of the spindle drive is there while LinuxCNC starts; it is cleared, E-stop reset, then a corner is run at F3000"
for c in "jerk config" "old config" "jerk config-fixed"; do set -- $c; CFGSRC=$W/$2 SIM_VFDFAULT=1 bash "$F/sim.sh" vfd_$1_$2 $1 "$F/t_vfd.py" | grep corner | sed "s/^/  $1, $2: /"; done
echo "2. World jog, key released, MDI asked for a moment later"
for t in jerk old fixed; do bash "$F/sim.sh" mdi_$t $t "$F/t_mdi.py" > /dev/null; (cd "$F"; python3 ana_mdi.py mdi_$t); done
