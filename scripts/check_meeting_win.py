"""The Windows half of meeting notes on a real Windows machine (GitHub's, with a virtual sound
card): Lyssna's computer-sound capture (lyssna/win/sysaudio.py), the whole meeting recording and
the transcript. Run by .github/workflows/windows-meeting.yml; it needs an output device.

    python scripts/check_meeting_win.py --player DIR
        Plays the WAV files asked for in DIR, one at a time, until DIR\\quit appears. The workflow
        starts it on its own, so it is not in the check's process tree: process loopback leaves
        out Lyssna's own process tree, and the "other people" must be another process.

    python scripts/check_meeting_win.py --work DIR --player-dir DIR [--report FILE] [--summary FILE]
                                        [--skip-transcript]
        The checks:
        1. the test sounds: a tone sequence and spoken sentences in the Windows voice (SAPI);
        2. the computer's sound records the tones played by the other process: found by
           correlation, with the right pitches, at the right moment, silence delivered while
           nothing plays, and closing lets the capture go;
        3. it leaves out sound Lyssna's own process plays (its read-aloud voice);
        4. it goes on when the default output changes mid-recording (a second output exists on
           the virtual sound card; the default is switched as Settings does, through the
           system's IPolicyConfig);
        5. a whole meeting through MeetingCapture with the real microphone (the virtual cable's
           input) and the computer's sound: both tracks written, the speech in the "others" track;
        6. the real transcript (Parakeet and the two speaker models, downloaded into the work
           folder): the spoken words are there, under a speaker other than "Me";
        7. call detection: a copy of Python named Zoom.exe records the microphone, and Lyssna's
           call watch (lyssna/win/calls.py) sees it and the call rules offer to record "Zoom",
           while Lyssna's own microphone recording is left out; once it stops, it is gone.

The report lists every check and its numbers, and the job summary gets the short form. Exit
code 1 when a check that must pass did not."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
RATE = 48000
TONES = [(440.0, 0.6), (880.0, 0.6), (1320.0, 0.6)]  # (Hz, seconds), with GAP of silence after each
GAP = 0.25
SPEECH = ("The quarterly budget review is scheduled for Thursday afternoon. "
          "Please bring the updated sales figures and the marketing plan.")
SPEECH_WORDS = ["quarterly", "budget", "review", "scheduled", "thursday", "afternoon", "please", "bring",
                "updated", "sales", "figures", "marketing", "plan"]


# -- the player, a process of its own ----------------------------------------------------------

def run_player(folder: Path, lifetime: float = 1800.0) -> int:
    """Play each <name>.play request (a WAV path) in `folder`; write <name>.started (the wall
    time just before playing) and <name>.done (ok, or the error)."""
    import winsound

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ready").write_text(str(os.getpid()))
    end = time.monotonic() + lifetime
    while time.monotonic() < end and not (folder / "quit").exists():
        for request in sorted(folder.glob("*.play")):
            name, wav_path = request.stem, request.read_text().strip()
            request.unlink()
            (folder / f"{name}.started").write_text(repr(time.time()))
            try:
                winsound.PlaySound(wav_path, winsound.SND_FILENAME)
                result = "ok"
            except Exception as e:
                result = f"error: {type(e).__name__}: {e}"
            (folder / f"{name}.done").write_text(result)
        time.sleep(0.02)
    return 0


class Player:
    """The check's side of the player: ask for a file, wait until it has played."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.count = 0

    def wait_ready(self, seconds: float = 60.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if (self.folder / "ready").exists():
                return True
            time.sleep(0.1)
        return False

    def play(self, wav: Path, timeout: float = 60.0) -> float:
        """Play `wav` in the player process; returns the wall time it started."""
        self.count += 1
        name = f"{self.count:02d}-{wav.stem}"
        tmp = self.folder / f"{name}.tmp"
        tmp.write_text(str(wav))
        tmp.rename(self.folder / f"{name}.play")
        end = time.monotonic() + timeout
        done = self.folder / f"{name}.done"
        while time.monotonic() < end and not done.exists():
            time.sleep(0.01)
        if not done.exists():
            raise RuntimeError(f"the player did not play {wav.name} within {timeout:.0f} s")
        result = done.read_text()
        if result != "ok":
            raise RuntimeError(f"the player could not play {wav.name}: {result}")
        return float((self.folder / f"{name}.started").read_text())

    def quit(self) -> None:
        (self.folder / "quit").write_text("")


def play_here(wav: Path) -> float:
    """Play `wav` from this process (as Lyssna's own voice would play); returns the start time."""
    import winsound

    started = time.time()
    winsound.PlaySound(str(wav), winsound.SND_FILENAME)
    return started


# -- sounds -------------------------------------------------------------------------------------

def write_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.round(np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        rate, channels, frames = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
    x = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    return (x.reshape(-1, channels).mean(axis=1) if channels > 1 else x), rate


def tone_sequence(rate: int = RATE) -> np.ndarray:
    parts = []
    for freq, seconds in TONES:
        t = np.arange(int(rate * seconds)) / rate
        fade = np.minimum(1.0, np.minimum(t, seconds - t) / 0.01)
        parts += [0.5 * np.sin(2 * np.pi * freq * t) * fade, np.zeros(int(rate * GAP))]
    return np.concatenate(parts).astype(np.float32)


def to16k(samples: np.ndarray, rate: int) -> np.ndarray:
    from lyssna.dictation.recorder import Resampler

    if rate == 16000:
        return np.asarray(samples, dtype=np.float32)
    r = Resampler(rate)
    return np.concatenate((r.push(np.asarray(samples, dtype=np.float32)), r.flush()))


def locate(track: np.ndarray, ref: np.ndarray) -> tuple[int, float]:
    """Where `ref` sits in `track` (both 16 kHz) and how well it matches there: the sample offset
    and the normalised correlation (1.0 is the same waveform)."""
    if len(track) < len(ref) or not len(ref):
        return -1, 0.0
    n = 1 << int(np.ceil(np.log2(len(track) + len(ref))))
    xc = np.fft.irfft(np.fft.rfft(track, n) * np.conj(np.fft.rfft(ref, n)), n)[: len(track) - len(ref) + 1]
    power = np.concatenate(([0.0], np.cumsum(track.astype(np.float64) ** 2)))
    local = np.sqrt(np.maximum(power[len(ref):] - power[: len(track) - len(ref) + 1], 1e-12))
    ncc = xc / (local * np.linalg.norm(ref) + 1e-12)
    at = int(np.argmax(ncc))
    return at, float(ncc[at])


def peak_hz(samples: np.ndarray, rate: int = 16000) -> float:
    window = samples * np.hanning(len(samples))
    spectrum = np.abs(np.fft.rfft(window))
    return float(np.argmax(spectrum) * rate / len(samples))


def db(samples: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)))) if len(samples) else 0.0
    return 20 * np.log10(max(rms, 1e-10))


# -- the report ---------------------------------------------------------------------------------

@dataclass
class Check:
    name: str
    must_pass: bool = True
    result: str = "SKIP"
    details: list[str] = field(default_factory=list)


class Report:
    def __init__(self, path: Path | None, summary: Path | None):
        self.path, self.summary_path = path, summary
        self.checks: list[Check] = []
        self.facts: dict = {}

    def check(self, name: str, must_pass: bool = True) -> Check:
        c = Check(name, must_pass)
        self.checks.append(c)
        print(f"\n== {name}", flush=True)
        return c

    def done(self, c: Check, ok: bool | None, *details: str) -> None:
        c.result = "INFO" if ok is None else "PASS" if ok else "FAIL"
        c.details += list(details)
        for d in details:
            print(f"   {d}", flush=True)
        print(f"   -> {c.result}", flush=True)
        self.write()

    def failed(self) -> bool:
        return any(c.must_pass and c.result == "FAIL" for c in self.checks)

    def write(self) -> None:
        lines = [f"Lyssna meeting check on Windows, {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
        for c in self.checks:
            lines.append(f"[{c.result}] {c.name}{'' if c.must_pass else ' (information)'}")
            lines += [f"    {d}" for d in c.details]
        lines += ["", "facts:", json.dumps(self.facts, indent=2, default=str)]
        if self.path:
            self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if self.summary_path:
            rows = ["## Lyssna meeting check on Windows", "", "| Result | Check |", "| --- | --- |"]
            rows += [f"| {c.result} | {c.name} |" for c in self.checks]
            self.summary_path.write_text("\n".join(rows) + "\n", encoding="utf-8")


# -- the checks ---------------------------------------------------------------------------------

def capture(play, lead: float = 1.0, tail: float = 0.8) -> dict:
    """Record the computer's sound while `play()` plays; the samples, the rate, when the track
    started and when the sound started (wall times), and how it closed."""
    from lyssna.win import sysaudio

    chunks: list[np.ndarray] = []
    rates: set[float] = set()
    lost = threading.Event()
    inp = sysaudio.EngineInput()
    opened_at = time.time()
    rate = inp.open(lambda c, r: (chunks.append(np.array(c)), rates.add(r)), lost.set)
    opened = time.time()
    time.sleep(lead)
    during_lead = sum(len(c) for c in chunks)
    started = play()
    time.sleep(tail)
    t = time.time()
    inp.close()
    closed_in = time.time() - t
    left = [th.name for th in threading.enumerate() if th.name == "lyssna-sysaudio"]
    samples = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    return {"samples": samples, "rate": rate, "rates": sorted(rates), "opened": opened, "open_took": opened - opened_at,
            "started": started, "lead_samples": during_lead, "lost": lost.is_set(),
            "closed_in": closed_in, "threads_left": left, "wall": time.time() - opened}


def judge_tones(c: Check, got: dict, ref16: np.ndarray, report: Report, key: str) -> bool:
    track = to16k(got["samples"], int(got["rate"]))
    at, corr = locate(track, ref16)
    expected = got["started"] - got["opened"]
    found = at / 16000 if at >= 0 else float("nan")
    pitches, offset = [], at
    for _freq, seconds in TONES:
        piece = track[offset + int(0.1 * 16000): offset + int((seconds - 0.1) * 16000)]
        pitches.append(round(peak_hz(piece), 1) if len(piece) > 1000 else 0.0)
        offset += int((seconds + GAP) * 16000)
    pitch_ok = all(abs(p - f) <= 15 for p, (f, _) in zip(pitches, TONES, strict=True))
    level = db(track[at: at + len(ref16)]) if at >= 0 else -200.0
    wall_ok = abs(len(track) / 16000 - got["wall"]) < 0.5
    timing_ok = at >= 0 and -0.05 <= found - expected <= 0.5
    quiet_ok = got["lead_samples"] >= 0.8 * got["rate"]  # the quiet second before the tones came as buffers
    ok = corr >= 0.8 and pitch_ok and level > -30 and timing_ok and wall_ok and quiet_ok and not got["lost"] and \
        got["closed_in"] < 2.5 and not got["threads_left"]
    report.facts[key] = {"rate": got["rate"], "rates": got["rates"], "open_s": round(got["open_took"], 3),
                         "track_s": round(len(track) / 16000, 3),
                         "wall_s": round(got["wall"], 3), "lead_samples": got["lead_samples"],
                         "correlation": round(corr, 4), "found_at_s": round(found, 3),
                         "expected_at_s": round(expected, 3), "pitches": pitches, "level_db": round(level, 1),
                         "closed_in_s": round(got["closed_in"], 3), "lost": got["lost"]}
    report.done(c, ok,
                f"opened in {got['open_took']:.2f} s at {got['rate']:.0f} Hz; {got['lead_samples']} samples in the "
                f"quiet second before the tones (silence must come as buffers: at least 80 %)",
                f"track {len(track) / 16000:.2f} s for {got['wall']:.2f} s of wall time (must be within 0.5 s)",
                f"tones found by correlation {corr:.3f} (needs 0.8) at {found:.3f} s; they started playing at "
                f"{expected:.3f} s (found must be 0 to 0.5 s later)",
                f"pitches {pitches} Hz for {[f for f, _ in TONES]} (each within 15 Hz); level {level:.1f} dBFS (needs > -30)",
                f"close() returned in {got['closed_in']:.2f} s; worker threads left: {got['threads_left'] or 'none'}; "
                f"lost: {got['lost']}")
    return ok


def probe_endpoints(play) -> list[str]:
    """Each output's endpoint loopback and the default input's own capture, opened directly
    with WASAPI while `play()` plays the tones: how many buffers came, how many were flagged
    silent, and the peak. Tells whether this machine's devices stream at all."""
    import ctypes

    from lyssna.win import sysaudio as s

    lines: list[str] = []
    stop = threading.Event()
    results: dict[str, dict] = {}

    def open_client(device: int, loopback: bool):
        client = s._out_ptr(device, s._DEVICE_ACTIVATE, "IMMDevice::Activate",
                            (ctypes.POINTER(s._GUID), ctypes.c_uint32, ctypes.c_void_p),
                            ctypes.byref(s._guid(s._IID_IAUDIOCLIENT)), s._CLSCTX_ALL, None)
        mix = s._out_ptr(client, s._CLIENT_GET_MIX_FORMAT, "GetMixFormat")
        w = s._WAVEFORMATEX.from_address(mix)
        block = w.nBlockAlign
        s._initialize(client, s._LOOPBACK if loopback else 0, mix)
        s._dll("ole32").CoTaskMemFree(mix)
        capture = s._out_ptr(client, s._CLIENT_GET_SERVICE, "GetService", (ctypes.POINTER(s._GUID),),
                             ctypes.byref(s._guid(s._IID_IAUDIOCAPTURECLIENT)))
        s._ok(s._vcall(client, s._CLIENT_START), "Start")
        return client, capture, block

    def run() -> None:
        owed = s._com_enter()
        enumerator = s._enumerator()
        opened = []
        try:
            for flow, loopback in ((s._RENDER, True), (s._CAPTURE, False)):
                devices = s._out_ptr(enumerator, 3, "EnumAudioEndpoints", (ctypes.c_int, ctypes.c_uint32), flow, 1)
                count = ctypes.c_uint32()
                s._vcall(devices, 3, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(count))
                for i in range(count.value):
                    device = s._out_ptr(devices, 4, "Item", (ctypes.c_uint32,), i)
                    key = f"{'loopback of output' if loopback else 'input'} {s._device_id(device)[-12:]}"
                    try:
                        opened.append((key, *open_client(device, loopback)))
                        results[key] = {"buffers": 0, "silent": 0, "peak": 0.0}
                    except Exception as e:
                        results[key] = {"error": f"{type(e).__name__}: {e}"}
                    s._release(device)
                s._release(devices)
            ready.set()
            size, data, frames, flags = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_uint32(), ctypes.c_uint32()
            pos, qpc = ctypes.c_uint64(), ctypes.c_uint64()
            args = (ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
                    ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64))
            while not stop.is_set():
                for key, _client, capture, block in opened:
                    r = results[key]
                    while True:
                        if s._vcall(capture, 5, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(size)) < 0 or not size.value:
                            break
                        if s._vcall(capture, 3, args, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags),
                                    ctypes.byref(pos), ctypes.byref(qpc)) != 0:
                            break
                        r["buffers"] += 1
                        if flags.value & 2:
                            r["silent"] += 1
                        elif data.value and frames.value:
                            x = np.frombuffer(ctypes.string_at(data.value, frames.value * block), dtype="<f4")
                            r["peak"] = max(r["peak"], float(np.max(np.abs(x))) if x.size else 0.0)
                        s._vcall(capture, 4, (ctypes.c_uint32,), frames.value)
                time.sleep(0.01)
        except Exception as e:
            results["failure"] = {"error": f"{type(e).__name__}: {e}"}
            ready.set()
        finally:
            for _key, client, capture, _block in opened:
                s._vcall(client, s._CLIENT_STOP)
                s._release(capture)
                s._release(client)
            s._release(enumerator)
            if owed:
                s._dll("ole32").CoUninitialize()

    ready = threading.Event()
    t = threading.Thread(target=run)
    t.start()
    ready.wait(10)
    time.sleep(0.5)
    try:
        play()
    except Exception as e:
        lines.append(f"playing failed: {type(e).__name__}: {e}")
    time.sleep(0.5)
    stop.set()
    t.join(10)
    lines += [f"{key}: {value}" for key, value in results.items()]
    return lines


def _in_mta(fn, timeout: float = 20.0):
    """Run fn() on a thread of its own in COM's multithreaded apartment; its result or error."""
    from lyssna.win import sysaudio as s

    out: dict = {}

    def run() -> None:
        owed = s._com_enter()
        try:
            out["value"] = fn()
        except Exception as e:
            out["error"] = e
        finally:
            if owed:
                s._dll("ole32").CoUninitialize()

    t = threading.Thread(target=run)
    t.start()
    t.join(timeout)
    if "error" in out:
        raise out["error"]
    return out.get("value")


def outputs() -> tuple[list[str], str]:
    """The ids of the active outputs, and the default one's."""
    import ctypes

    from lyssna.win import sysaudio as s

    def read():
        enumerator = s._enumerator()
        try:
            devices = s._out_ptr(enumerator, 3, "EnumAudioEndpoints", (ctypes.c_int, ctypes.c_uint32), s._RENDER, 1)
            count = ctypes.c_uint32()
            s._vcall(devices, 3, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(count))
            ids = []
            for i in range(count.value):
                device = s._out_ptr(devices, 4, "Item", (ctypes.c_uint32,), i)
                ids.append(s._device_id(device))
                s._release(device)
            s._release(devices)
            default = s._default_device(enumerator)
            default_id = s._device_id(default) if default else ""
            s._release(default)
            return ids, default_id
        finally:
            s._release(enumerator)

    return _in_mta(read)


def set_default_output(device_id: str) -> None:
    """Make `device_id` the default output for every role, as Settings does: the system's
    IPolicyConfig (undocumented, used by every sound switcher), on its Windows 7 and later layout."""
    import ctypes

    from lyssna.win import sysaudio as s

    def switch():
        out = ctypes.c_void_p()
        s._ok(s._dll("ole32").CoCreateInstance(ctypes.byref(s._guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")), None,
                                               s._CLSCTX_ALL, ctypes.byref(s._guid("F8679F50-850A-41CF-9C72-430F290290C8")),
                                               ctypes.byref(out)), "CoCreateInstance(PolicyConfig)")
        try:
            for role in (0, 1, 2):
                s._ok(s._vcall(out.value, 13, (ctypes.c_wchar_p, ctypes.c_int), device_id, role), "SetDefaultEndpoint")
        finally:
            s._release(out.value)

    _in_mta(switch)


class Meters:
    """Each output's peak meter (IAudioMeterInformation), read every 20 ms on a thread of its own:
    the loudest peak each output showed since the last mark, to tell which one played."""

    def __init__(self, ids: list[str]):
        self.ids = ids
        self.peaks: dict[str, float] = {i: 0.0 for i in ids}
        self.phases: list[dict[str, float]] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        import ctypes

        from lyssna.win import sysaudio as s

        owed = s._com_enter()
        enumerator = s._enumerator()
        meters = {}
        try:
            for i in self.ids:
                device = ctypes.c_void_p()
                s._ok(s._vcall(enumerator, 5, (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)), i,
                               ctypes.byref(device)), "GetDevice")
                meters[i] = s._out_ptr(device.value, s._DEVICE_ACTIVATE, "Activate(IAudioMeterInformation)",
                                       (ctypes.POINTER(s._GUID), ctypes.c_uint32, ctypes.c_void_p),
                                       ctypes.byref(s._guid("C02216F6-8C67-4B5B-9D00-D008E73E0064")), s._CLSCTX_ALL, None)
                s._release(device.value)
            peak = ctypes.c_float()
            while not self._stop.is_set():
                for i, meter in meters.items():
                    if s._vcall(meter, 3, (ctypes.POINTER(ctypes.c_float),), ctypes.byref(peak)) == 0:
                        with self._lock:
                            self.peaks[i] = max(self.peaks[i], float(peak.value))
                time.sleep(0.02)
        finally:
            for meter in meters.values():
                s._release(meter)
            s._release(enumerator)
            if owed:
                s._dll("ole32").CoUninitialize()

    def start(self) -> None:
        self._thread.start()

    def mark(self) -> None:
        """Close a phase: keep its peaks, start the next from zero."""
        with self._lock:
            self.phases.append(dict(self.peaks))
            self.peaks = {i: 0.0 for i in self.ids}

    def stop(self) -> None:
        self.mark()
        self._stop.set()
        self._thread.join(5)


def check_device_change(report: Report, player: Player, tones_wav: Path, ref16: np.ndarray) -> None:
    c = report.check("the computer's sound goes on when the default output changes mid-recording")
    try:
        ids, default = outputs()
    except Exception as e:
        report.done(c, False, f"the outputs could not be listed: {type(e).__name__}: {e}")
        return
    others = [i for i in ids if i != default]
    if not others:
        c.must_pass = False
        report.done(c, None, f"only one output ({len(ids)}): nothing to switch to")
        return
    new = others[0]
    notes: list[str] = []
    switched_at: list[float] = []
    meters = Meters([default, new])
    meters.start()

    def play() -> float:
        started = player.play(tones_wav)
        set_default_output(new)
        switched_at.append(time.time())
        meters.mark()
        time.sleep(0.5)
        _, now = outputs()
        notes.append(f"default output after the switch: {'the new one' if now == new else 'unchanged'}")
        try:
            player.play(tones_wav)
        except RuntimeError as e:
            notes.append(f"the player could not play on the new default output: {e}")
        finally:
            set_default_output(default)
        return started

    try:
        got = capture(play)
    except Exception as e:
        meters.stop()
        report.done(c, False, f"{type(e).__name__}: {e}")
        return
    meters.stop()
    track = to16k(got["samples"], int(got["rate"]))
    cut = int((switched_at[0] - got["opened"]) * 16000) if switched_at else len(track) // 2
    first, corr1 = locate(track[:cut], ref16)
    second, corr2 = locate(track[cut:], ref16)
    before, after = meters.phases[0], meters.phases[1]
    moved = before[default] > 0.1 and after[new] > 0.1  # the meters say the second play went to the new output
    ok = corr1 >= 0.8 and corr2 >= 0.8 and moved and not got["lost"] and abs(len(track) / 16000 - got["wall"]) < 0.5
    report.facts["device_change"] = {"first": round(corr1, 4), "second": round(corr2, 4), "lost": got["lost"],
                                     "meters_before": before, "meters_after": after,
                                     "track_s": round(len(track) / 16000, 2), "wall_s": round(got["wall"], 2)}
    report.done(c, ok, *notes,
                f"output peak meters before the switch: old {before[default]:.2f}, new {before[new]:.2f}; after: "
                f"old {after[default]:.2f}, new {after[new]:.2f} (the second play must show on the new output)",
                f"tones before the switch: correlation {corr1:.3f} at {first / 16000:.2f} s",
                f"tones after the switch: correlation {corr2:.3f} at {(cut + second) / 16000:.2f} s (both need 0.8)",
                f"track {len(track) / 16000:.2f} s for {got['wall']:.2f} s of wall time; lost: {got['lost']}")


FAKE_CALLER = r"""
import ctypes, sys, time
from lyssna.win import sysaudio as s
s._com_enter()
device = s._default_device(s._enumerator(), s._CAPTURE)
client = s._out_ptr(device, s._DEVICE_ACTIVATE, "Activate", (ctypes.POINTER(s._GUID), ctypes.c_uint32, ctypes.c_void_p),
                    ctypes.byref(s._guid(s._IID_IAUDIOCLIENT)), s._CLSCTX_ALL, None)
mix = s._out_ptr(client, s._CLIENT_GET_MIX_FORMAT, "GetMixFormat")
s._initialize(client, 0, mix)
s._out_ptr(client, s._CLIENT_GET_SERVICE, "GetService", (ctypes.POINTER(s._GUID),),
           ctypes.byref(s._guid(s._IID_IAUDIOCAPTURECLIENT)))
s._ok(s._vcall(client, s._CLIENT_START), "Start")
print("recording", flush=True)
time.sleep(float(sys.argv[1]))
s._vcall(client, s._CLIENT_STOP)
print("stopped", flush=True)
"""


def check_calls(report: Report, work: Path) -> None:
    import shutil
    import subprocess

    from lyssna import host
    from lyssna.meeting.calls import CallRules
    from lyssna.win import calls

    c = report.check("call detection: Zoom.exe recording the microphone is seen, Lyssna's own recording is not")
    base = Path(getattr(sys, "_base_executable", sys.executable))
    zoom = base.with_name("Zoom.exe")
    try:
        shutil.copyfile(base, zoom)
    except OSError as e:
        report.done(c, False, f"could not make {zoom}: {e}")
        return
    site = next((p for p in sys.path if p.endswith("site-packages")), "")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), site])}
    own = host.require("mic").EngineInput()
    own_rate = 0.0
    try:
        own_rate = own.open(lambda chunk, rate: None, lambda: None)
    except Exception as e:
        print(f"   Lyssna's own microphone did not open: {e}", flush=True)
    proc = subprocess.Popen([str(zoom), "-c", FAKE_CALLER, "9"], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    first = proc.stdout.readline().strip()
    rules, events, seen = CallRules(), [], []
    start = time.monotonic()
    while time.monotonic() - start < 8.0:
        callers = calls.current()
        seen.append(callers)
        event = rules.update(time.monotonic(), callers)
        if event is not None:
            events.append((event.kind, event.app))
        time.sleep(1.0)
    _out, err = proc.communicate(timeout=30)
    time.sleep(1.5)
    after = calls.current()
    own.close()
    zoom_seen = any(any(x.bundle_id == "zoom.exe" and x.pid == proc.pid for x in callers) for callers in seen)
    lyssna_seen = any(any(x.pid == os.getpid() for x in callers) for callers in seen)
    gone = not any(x.pid == proc.pid for x in after)
    ok = first == "recording" and zoom_seen and not lyssna_seen and ("offer", "Zoom") in events and gone
    names = sorted({f"{x.name} ({x.pid})" for callers in seen for x in callers})
    report.facts["calls"] = {"events": events, "seen": names, "after": [x.name for x in after]}
    report.done(c, ok, f"Zoom.exe (pid {proc.pid}) said {first!r}; {('stderr: ' + err.strip()[-300:]) if err.strip() else ''}",
                f"Lyssna's own microphone: {f'recording at {own_rate:.0f} Hz' if own_rate else 'not open'} (pid {os.getpid()})",
                f"apps seen using the microphone: {names or 'none'}",
                f"Zoom.exe seen: {zoom_seen}; Lyssna seen: {lyssna_seen}; call rules said: {events or 'nothing'}",
                f"after Zoom.exe stopped: {[x.name for x in after] or 'nobody'}")
    try:
        zoom.unlink()
    except OSError:
        pass


def check_own_sound(report: Report, tones_wav: Path) -> None:
    c = report.check("the computer's sound leaves out sound played by Lyssna's own process (its read-aloud voice)")
    try:
        got = capture(lambda: play_here(tones_wav))
    except Exception as e:
        report.done(c, False, f"{type(e).__name__}: {e}")
        return
    track = to16k(got["samples"], int(got["rate"]))
    level = db(track)
    peak = float(np.max(np.abs(track))) if len(track) else 0.0
    heard = peak > 0.01
    report.facts["own_sound"] = {"level_db": round(level, 1), "peak": round(peak, 5)}
    report.done(c, not heard and not got["lost"], f"track {len(track) / 16000:.2f} s, level {level:.1f} dBFS, "
                f"peak {peak:.4f} ({'heard' if heard else 'silent'}; must be silent)")


class SilentMicrophone:
    """A microphone that hears nothing, for a runner whose microphone cannot open."""

    def open(self, on_chunk, on_lost) -> float:
        return 16000.0

    def close(self) -> None:
        pass


def check_meeting(report: Report, work: Path, player: Player, speech_wav: Path, tones_wav: Path) -> Path | None:
    from lyssna import host
    from lyssna.meeting.capture import FILES, ME, OTHERS, CaptureError, MeetingCapture
    from lyssna.meeting.wavfile import WavReader
    from lyssna.win import sysaudio

    c = report.check("a whole meeting: the microphone and the computer's sound, both tracks written")
    folder = work / "meeting"
    lost: list[str] = []
    microphone = "the default input (the virtual cable)"
    try:
        cap = MeetingCapture(folder, host.require("mic").EngineInput(), sysaudio.EngineInput(), on_lost=lost.append)
        cap.start()
    except CaptureError as e:
        microphone = f"none: the microphone did not open ({e}), so a silent one stands in"
        folder = work / "meeting-no-mic"
        cap = MeetingCapture(folder, SilentMicrophone(), sysaudio.EngineInput(), on_lost=lost.append)
        cap.start()
    began = time.time()
    try:
        time.sleep(1.0)
        speech_at = player.play(speech_wav) - began
        time.sleep(0.5)
        player.play(tones_wav)
        time.sleep(1.0)
    finally:
        seconds = cap.stop()
    others, me = folder / FILES[OTHERS], folder / FILES[ME]
    if not others.is_file():
        report.done(c, False, f"no {others.name} in {folder}")
        return None
    track = WavReader(others).read(0, WavReader(others).length)
    mine = WavReader(me).read(0, WavReader(me).length) if me.is_file() else np.zeros(0, dtype=np.float32)
    speech, speech_rate = read_wav(speech_wav)
    at, corr = locate(track, to16k(speech, speech_rate))
    ok = corr >= 0.8 and not lost and abs(len(track) / 16000 - seconds) < 1.0 and db(track) > -40
    report.facts["meeting"] = {"seconds": round(seconds, 2), "others_s": round(len(track) / 16000, 2),
                               "me_s": round(len(mine) / 16000, 2), "speech_correlation": round(corr, 4),
                               "speech_found_at_s": round(at / 16000, 3), "speech_started_at_s": round(speech_at, 3),
                               "others_db": round(db(track), 1), "me_db": round(db(mine), 1), "lost": lost,
                               "microphone": microphone}
    report.done(c, ok, f"recorded {seconds:.1f} s; microphone: {microphone}",
                f"{others.name}: {len(track) / 16000:.1f} s, {db(track):.1f} dBFS; the speech found by correlation "
                f"{corr:.3f} at {at / 16000:.2f} s (it started at {speech_at:.2f} s)",
                f"{me.name}: {len(mine) / 16000:.1f} s, {db(mine):.1f} dBFS", f"tracks lost: {lost or 'none'}")
    return folder


def check_transcript(report: Report, folder: Path) -> None:
    from lyssna.dictation import models
    from lyssna.meeting import process

    c = report.check("the real transcript: the spoken words under a speaker other than Me")
    for model in (models.PARAKEET_V2, models.SPEAKER_SEGMENTATION, models.SPEAKER_EMBEDDING):
        t = time.monotonic()
        error = models.ensure(model)
        if error:
            report.done(c, False, f"{model.name} did not download: {error}")
            return
        print(f"   {model.name}: ready ({time.monotonic() - t:.1f} s)", flush=True)
    t = time.monotonic()
    try:
        turns = process.process(folder, model=models.PARAKEET_V2)
    except Exception as e:
        report.done(c, False, f"processing failed: {type(e).__name__}: {e}")
        return
    took = time.monotonic() - t

    def words(text: str) -> set[str]:
        return set(re.findall(r"[a-z]+", text.lower()))

    theirs = set().union(*[words(t["text"]) for t in turns if t["speaker"] != "me"]) if turns else set()
    mine = set().union(*[words(t["text"]) for t in turns if t["speaker"] == "me"]) if turns else set()
    found = [w for w in SPEECH_WORDS if w in theirs]
    ok = len(found) >= 0.8 * len(SPEECH_WORDS)
    report.facts["transcript"] = {"seconds": round(took, 1), "turns": turns, "found": found}
    report.done(c, ok, f"processed in {took:.1f} s: {len(turns)} turns, speakers {sorted({t['speaker'] for t in turns})}",
                *[f"{t['speaker']} {t['start']:.1f}-{t['end']:.1f}: {t['text']}" for t in turns],
                f"spoken words under another speaker: {len(found)} of {len(SPEECH_WORDS)} (needs 80 %): {found}",
                f"spoken words also under Me (the cable's input hears the same sound; echo rejection's job): "
                f"{sorted(set(SPEECH_WORDS) & mine) or 'none'}")


def describe_devices() -> list[str]:
    """Every active output and input with its mix format, and the default for each role, read
    through the WASAPI helpers the app uses (on a thread of its own, in COM's MTA)."""
    import ctypes

    from lyssna.win import sysaudio as s

    lines: list[str] = []

    def name_of(device: int) -> str:
        store = s._out_ptr(device, 4, "IMMDevice::OpenPropertyStore", (ctypes.c_uint32,), 0)
        try:
            key = (ctypes.c_ubyte * 20).from_buffer_copy(
                bytes(s._guid("A45C254E-DF1C-4EFD-8020-67D146A850E0")) + (14).to_bytes(4, "little"))
            value = (ctypes.c_ubyte * 24)()
            s._ok(s._vcall(store, 5, (ctypes.c_void_p, ctypes.c_void_p), ctypes.addressof(key), ctypes.addressof(value)),
                  "IPropertyStore::GetValue")
            vt, text = ctypes.c_ushort.from_buffer(value, 0).value, ctypes.c_void_p.from_buffer(value, 8).value
            name = ctypes.wstring_at(text) if vt == 31 and text else f"(vt {vt})"
            ctypes.WinDLL("ole32").PropVariantClear(ctypes.c_void_p(ctypes.addressof(value)))
            return name
        finally:
            s._release(store)

    def mix_of(device: int) -> str:
        client = s._out_ptr(device, s._DEVICE_ACTIVATE, "IMMDevice::Activate",
                            (ctypes.POINTER(s._GUID), ctypes.c_uint32, ctypes.c_void_p),
                            ctypes.byref(s._guid(s._IID_IAUDIOCLIENT)), s._CLSCTX_ALL, None)
        try:
            mix = s._out_ptr(client, s._CLIENT_GET_MIX_FORMAT, "GetMixFormat")
            w = s._WAVEFORMATEX.from_address(mix)
            text = f"{w.nSamplesPerSec} Hz, {w.nChannels} ch, tag {w.wFormatTag:#x}, {w.wBitsPerSample} bits"
            s._dll("ole32").CoTaskMemFree(mix)
            return text
        finally:
            s._release(client)

    def run() -> None:
        owed = s._com_enter()
        enumerator = s._enumerator()
        try:
            for flow, label in ((s._RENDER, "output"), (s._CAPTURE, "input")):
                devices = s._out_ptr(enumerator, 3, "EnumAudioEndpoints", (ctypes.c_int, ctypes.c_uint32), flow, 1)
                count = ctypes.c_uint32()
                s._ok(s._vcall(devices, 3, (ctypes.POINTER(ctypes.c_uint32),), ctypes.byref(count)), "GetCount")
                for i in range(count.value):
                    device = s._out_ptr(devices, 4, "Item", (ctypes.c_uint32,), i)
                    try:
                        lines.append(f"{label}: {name_of(device)}: {mix_of(device)}; id {s._device_id(device)}")
                    except Exception as e:
                        lines.append(f"{label} {i}: {type(e).__name__}: {e}")
                    finally:
                        s._release(device)
                s._release(devices)
                for role, role_name in ((0, "console"), (1, "multimedia"), (2, "communications")):
                    try:
                        device = s._out_ptr(enumerator, s._ENUM_DEFAULT_ENDPOINT, "GetDefaultAudioEndpoint",
                                            (ctypes.c_int, ctypes.c_int), flow, role)
                        lines.append(f"default {label} for {role_name}: {name_of(device)}")
                        s._release(device)
                    except Exception as e:
                        lines.append(f"default {label} for {role_name}: none ({e})")
        except Exception as e:
            lines.append(f"listing failed: {type(e).__name__}: {e}")
        finally:
            s._release(enumerator)
            if owed:
                s._dll("ole32").CoUninitialize()

    t = threading.Thread(target=run)
    t.start()
    t.join(20)
    try:
        from lyssna.win import audio

        def qt_input() -> str:
            from PySide6.QtMultimedia import QMediaDevices

            d = QMediaDevices.defaultAudioInput()
            f = d.preferredFormat()
            return (f"Qt's default input: {d.description() or '(none)'}, preferred {f.sampleRate()} Hz, "
                    f"{f.channelCount()} ch, {f.sampleFormat().name}")

        lines.append(str(audio.run_on_audio_thread(qt_input, 10)))
    except Exception as e:
        lines.append(f"Qt's default input: {type(e).__name__}: {e}")
    return lines


def run_checks(args) -> int:
    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    report = Report(Path(args.report) if args.report else None, Path(args.summary) if args.summary else None)
    logging.basicConfig(level=logging.INFO, format="   log %(name)s: %(message)s", stream=sys.stdout)
    for noisy in ("httpx", "comtypes"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    c = report.check("the machine", must_pass=False)
    v = sys.getwindowsversion()
    report.facts["windows"] = f"{v.major}.{v.minor} build {v.build}"
    report.done(c, None, f"Windows {v.major}.{v.minor} build {v.build}, Python {sys.version.split()[0]}",
                *describe_devices())

    c = report.check("the test sounds: a tone sequence, and two sentences in the Windows voice")
    tones = tone_sequence()
    tones_wav, speech_wav = work / "tones.wav", work / "speech.wav"
    write_wav(tones_wav, tones, RATE)
    try:
        from lyssna.providers.windows import WindowsVoiceProvider, installed_voices

        audio = WindowsVoiceProvider({}).synthesize(SPEECH)
        speech_wav.write_bytes(audio.data)
        speech, speech_rate = read_wav(speech_wav)
        report.done(c, len(speech) > speech_rate, f"voices: {installed_voices()}",
                    f"speech: {len(speech) / speech_rate:.1f} s at {speech_rate} Hz; tones: {len(tones) / RATE:.1f} s")
    except Exception as e:
        report.done(c, False, f"the Windows voice could not speak: {type(e).__name__}: {e}")
        speech_wav = None
    ref16 = to16k(tones, RATE)

    player = Player(Path(args.player_dir))
    c = report.check("the player process is running")
    report.done(c, player.wait_ready(), f"{player.folder}")
    if report.failed():
        return 1

    c = report.check("every device opened directly while the tones play (assumes 32-bit float mix formats)",
                     must_pass=False)
    report.done(c, None, *probe_endpoints(lambda: player.play(tones_wav)))

    c = report.check("the computer's sound records the tones another process plays")
    try:
        judge_tones(c, capture(lambda: player.play(tones_wav)), ref16, report, "tones")
    except Exception as e:
        report.done(c, False, f"{type(e).__name__}: {e}")

    check_own_sound(report, tones_wav)
    check_device_change(report, player, tones_wav, ref16)

    folder = check_meeting(report, work, player, speech_wav, tones_wav) if speech_wav else None
    if folder is not None and not args.skip_transcript:
        check_transcript(report, folder)
    check_calls(report, work)
    player.quit()
    report.write()
    print("\n" + ("SOME CHECKS FAILED" if report.failed() else "EVERY CHECK PASSED"), flush=True)
    return 1 if report.failed() else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Check Lyssna's meeting recording on a Windows machine with a sound card.")
    p.add_argument("--player", help="run as the player, serving requests in this folder")
    p.add_argument("--work", help="the work folder (sounds, the meeting, the models)")
    p.add_argument("--player-dir", help="the folder the player serves")
    p.add_argument("--report", help="the report file")
    p.add_argument("--summary", help="the job summary file (Markdown)")
    p.add_argument("--skip-transcript", action="store_true", help="record only; no models, no transcript")
    args = p.parse_args(argv)
    if args.player:
        return run_player(Path(args.player))
    if not (args.work and args.player_dir):
        p.error("--work and --player-dir are needed")
    # The app's folders (models, meetings) go into the work folder, never the account's own.
    local = Path(args.work).resolve() / "Local"
    os.environ["LOCALAPPDATA"] = str(local)
    os.environ["APPDATA"] = str(Path(args.work).resolve() / "Roaming")
    sys.path.insert(0, str(ROOT))
    return run_checks(args)


if __name__ == "__main__":
    sys.exit(main())
