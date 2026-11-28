"""Manual check of the computer's sound on the Mac (lyssna/mac/sysaudio.py): record five seconds
of what the Mac is playing through its EngineInput, save it as a WAV file in the temp folder,
and print the rate, the chunk count, the peak level and whether it was silence.

Run it with something playing (a video, music): `uv run --no-sync python
scripts/check_sysaudio.py [seconds] [file.wav]`. macOS asks for "System Audio Recording" on
behalf of the app that started the script, and only if that app's Info.plist has
NSAudioCaptureUsageDescription. Terminal and iTerm2 do not, so from a terminal macOS refuses
without asking and no sound arrives (seen on macOS 26). To check from a terminal, run it from
a terminal app that has the key, or allow that terminal app by hand under System Settings >
Privacy & Security > Screen & System Audio Recording > System Audio Recording Only. Inside the
built Lyssna app macOS asks with Lyssna's own text. A refusal is never an error: the result is
silence or nothing.
While it records, the Mac's recording indicator should show in the menu bar, and go off within
a moment of "closed"."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

from lyssna.dictation.recorder import RecorderError
from lyssna.mac import sysaudio


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.gettempdir()) / "lyssna-sysaudio-check.wav"
    print(f"process taps on this macOS: {'yes' if sysaudio.AVAILABLE else 'no'}")
    print(f"permission before: {sysaudio.status()}")
    chunks: list[np.ndarray] = []
    rates: set[float] = set()
    lost = threading.Event()

    def on_chunk(samples, rate):
        chunks.append(samples.copy())
        rates.add(rate)

    source = sysaudio.EngineInput()
    try:
        rate = source.open(on_chunk, lost.set)
    except RecorderError as e:
        print(f"could not start: {e}")
        return 1
    print(f"recording {seconds:g} s at {rate:.0f} Hz")
    lost.wait(seconds)
    source.close()
    print("closed" + (" (the capture was lost before the end)" if lost.is_set() else ""))
    time.sleep(0.2)

    audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes((np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    print(f"chunks: {len(chunks)}, samples: {audio.size} ({audio.size / rate:.2f} s), rates seen: {sorted(rates)}")
    print(f"peak level: {peak:.4f} ({20 * np.log10(peak):.1f} dBFS)" if peak > 0 else "peak level: 0 (digital silence)")
    if not chunks:
        print("result: no sound arrived at all. System Audio Recording is probably not allowed for this app")
    elif peak <= sysaudio.SILENCE_PEAK:
        print("result: silence. Either nothing was playing, or System Audio Recording is not allowed for this app")
    else:
        print("result: sound was recorded")
    print(f"permission after: {sysaudio.status()}")
    print(f"saved: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
