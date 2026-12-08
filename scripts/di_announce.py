#!/usr/bin/env python3
"""Speak every raw EtherCAT DI edge ("Slave 2, input 2, low.") for wiring checks.

  source ~/src/linuxcnc-tpnext/scripts/rip-environment
  python3 scripts/di_announce.py          # VOICE=am_michael to change voice

Unlike switch_announce.py (named HAL signals), this watches every
lcec.0.N.di-1..5 pin, so it finds a sensor on any drive. Kokoro voice:
all 41 phrases are rendered once into ~/.cache/di_announce, then played
with paplay, so there is no synthesis lag at runtime.
"""
import os, re, time, subprocess, hal
import soundfile as sf
from kokoro_onnx import Kokoro

PINS = [(s, d, f"lcec.0.{s}.di-{d}") for s in range(4) for d in range(1, 6)]
HOLD = 0.08  # ignore blips shorter than this
KOKORO = os.path.expanduser("~/src/kokoro")
CLIPS = os.path.expanduser("~/.cache/di_announce")
VOICE = os.environ.get("VOICE", "af_heart")
os.makedirs(CLIPS, exist_ok=True)
_k = None


def clip(text):
    global _k
    f = os.path.join(CLIPS, VOICE + "_" + re.sub(r"\W+", "_", text) + ".wav")
    if not os.path.exists(f):
        if _k is None:
            _k = Kokoro(f"{KOKORO}/kokoro-v1.0.onnx", f"{KOKORO}/voices-v1.0.bin")
        audio, sr = _k.create(text, voice=VOICE, speed=1.15, lang="en-us")
        sf.write(f, audio, sr)
    return f


def phrase(s, d, v):
    return f"Slave {s}, input {d}, {'high' if v else 'low'}."


def speak(text):
    print(time.strftime("%H:%M:%S"), text, flush=True)
    subprocess.Popen(["paplay", clip(text)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    print("rendering clips...", flush=True)
    for s, d, _ in PINS:
        for v in (0, 1):
            clip(phrase(s, d, v))
    clip("Inputs ready.")
    h = hal.component(f"di-announce-{os.getpid()}")
    h.ready()
    state = {p: bool(hal.get_value(p)) for _, _, p in PINS}
    for _, _, p in PINS:
        print(f"  {p}: {state[p]}")
    cand = {}
    speak("Inputs ready.")
    while True:
        now = time.time()
        for s, d, p in PINS:
            v = bool(hal.get_value(p))
            if v != state[p]:
                if p not in cand or cand[p][0] != v:
                    cand[p] = (v, now)
                elif now - cand[p][1] >= HOLD:
                    state[p] = v
                    del cand[p]
                    speak(phrase(s, d, v))
            else:
                cand.pop(p, None)
        time.sleep(0.01)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
