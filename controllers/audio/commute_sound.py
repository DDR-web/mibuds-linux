"""Native Windows ambient soundscape synthesizer and player for Immersive Commute.

Generates soothing, seamlessly looping stereo PCM soundscapes (Airplane,
Public transit, Train) using only Python's standard library and plays them
directly through the Windows Multimedia API (``winmm.dll`` ``waveOut`` with
``CALLBACK_EVENT``) with zero third-party packages, routing cleanly to the
active Windows audio output / connected earbuds without browser autoplay limits.
"""

from __future__ import annotations

from array import array
import ctypes
from ctypes import wintypes
import math
import random
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Optional

SAMPLE_RATE = 44100
CHANNELS = 2
SAMPLE_WIDTH = 2  # 16-bit signed little-endian
CHUNK_FRAMES = 4410  # 100 ms per chunk
CHUNK_BYTES = CHUNK_FRAMES * CHANNELS * SAMPLE_WIDTH
NUM_WINMM_BUFFERS = 4
VALID_COMMUTE_MODES = ("off", "airplane", "public_transit", "train")

# Windows Multimedia (winmm.dll) constants
WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
CALLBACK_EVENT = 0x00050000
MMSYSERR_NOERROR = 0
WHDR_DONE = 0x00000001
WHDR_PREPARED = 0x00000002


class _WAVEFORMATEX(ctypes.Structure):
    """Exact 18-byte Win32 WAVEFORMATEX structure (mmreg.h, 1-byte packed)."""

    _pack_ = 1
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


class _WAVEHDR(ctypes.Structure):
    """Win32 WAVEHDR structure (32 bytes on x86, 48 bytes on x64)."""

    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint32),
        ("dwBytesRecorded", ctypes.c_uint32),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint32),
        ("dwLoops", ctypes.c_uint32),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


def _load_winmm() -> tuple[Any, Any]:
    """Load winmm.dll and kernel32.dll with explicit 64-bit-safe ctypes prototypes."""
    if not hasattr(ctypes, "WinDLL"):
        raise OSError("Windows Multimedia API (winmm.dll) is only available on Windows")

    winmm = ctypes.WinDLL("winmm", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    hwavout = wintypes.HANDLE
    lphwavout = ctypes.POINTER(hwavout)
    lpwavehdr = ctypes.POINTER(_WAVEHDR)

    winmm.waveOutOpen.argtypes = [
        lphwavout,
        wintypes.UINT,
        ctypes.POINTER(_WAVEFORMATEX),
        ctypes.c_size_t,  # DWORD_PTR dwCallback (EVENT handle)
        ctypes.c_size_t,  # DWORD_PTR dwInstance
        wintypes.DWORD,
    ]
    winmm.waveOutOpen.restype = wintypes.UINT

    winmm.waveOutPrepareHeader.argtypes = [hwavout, lpwavehdr, wintypes.UINT]
    winmm.waveOutPrepareHeader.restype = wintypes.UINT

    winmm.waveOutWrite.argtypes = [hwavout, lpwavehdr, wintypes.UINT]
    winmm.waveOutWrite.restype = wintypes.UINT

    winmm.waveOutUnprepareHeader.argtypes = [hwavout, lpwavehdr, wintypes.UINT]
    winmm.waveOutUnprepareHeader.restype = wintypes.UINT

    winmm.waveOutReset.argtypes = [hwavout]
    winmm.waveOutReset.restype = wintypes.UINT

    winmm.waveOutClose.argtypes = [hwavout]
    winmm.waveOutClose.restype = wintypes.UINT

    kernel32.CreateEventW.argtypes = [
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateEventW.restype = wintypes.HANDLE

    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    return winmm, kernel32


def _scale_pcm_chunk(chunk: bytes, gain: float) -> bytes:
    """Scale interleaved 16-bit little-endian PCM samples by gain in [0.0, 1.0]."""
    g = max(0.0, min(1.0, float(gain)))
    if g >= 0.995:
        return chunk
    if g <= 0.001:
        return bytes(len(chunk))
    samples = array("h")
    samples.frombytes(chunk)
    if sys.byteorder == "big":
        samples.byteswap()
    for idx in range(len(samples)):
        samples[idx] = int(samples[idx] * g)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def _slice_loop(pcm: bytes, offset: int, size: int) -> tuple[bytes, int]:
    """Read a wrap-around chunk from the seamless PCM loop buffer."""
    pcm_len = len(pcm)
    end = offset + size
    if end <= pcm_len:
        chunk = pcm[offset:end]
        next_offset = 0 if end == pcm_len else end
    else:
        rem = end - pcm_len
        chunk = pcm[offset:] + pcm[:rem]
        next_offset = rem
    return chunk, next_offset


def _synthesize_loop_pcm(mode: str) -> bytes:
    """Synthesize a seamless 4.5-second stereo 16-bit PCM ambient loop for the given mode."""
    duration_s = 4.5  # Exact multiple of 1.5s train cadence for seamless looping
    total_frames = int(SAMPLE_RATE * duration_s)
    xfade_frames = int(SAMPLE_RATE * 0.45)
    gen_frames = total_frames + xfade_frames

    rng = random.Random({"airplane": 101, "public_transit": 202, "train": 303}.get(mode, 7))
    raw_l = [0.0] * gen_frames
    raw_r = [0.0] * gen_frames

    # Filter states per channel (decorrelated stereo for wide, calming ambience)
    lp1_l = lp1_r = 0.0
    lp2_l = lp2_r = 0.0
    air_l = air_r = 0.0
    p0_l = p1_l = p2_l = 0.0
    p0_r = p1_r = p2_r = 0.0

    two_pi = 2.0 * math.pi

    if mode == "airplane":
        # Warm deep cabin rumble + soft high-altitude air vent hiss
        a_deep = 0.032
        a_air = 0.22
        for i in range(gen_frames):
            w_common = rng.uniform(-1.0, 1.0)
            wl = 0.65 * w_common + 0.35 * rng.uniform(-1.0, 1.0)
            wr = 0.65 * w_common + 0.35 * rng.uniform(-1.0, 1.0)

            lp1_l += a_deep * (wl - lp1_l)
            lp2_l += a_deep * (lp1_l - lp2_l)
            air_l += a_air * (wl - air_l)
            vent_l = (air_l - lp1_l) * 0.24

            lp1_r += a_deep * (wr - lp1_r)
            lp2_r += a_deep * (lp1_r - lp2_r)
            air_r += a_air * (wr - air_r)
            vent_r = (air_r - lp1_r) * 0.24

            # Very gentle engine hum (112 Hz + 168 Hz)
            t = i / SAMPLE_RATE
            hum = 0.028 * math.sin(two_pi * 112.0 * t) + 0.014 * math.sin(two_pi * 168.0 * t)

            # Soft gentle cabin air drift
            drift = 0.94 + 0.06 * math.sin(two_pi * (t / duration_s))
            raw_l[i] = (lp2_l * 3.1 + vent_l + hum) * drift
            raw_r[i] = (lp2_r * 3.1 + vent_r + hum) * drift

    elif mode == "public_transit":
        # Smooth broadband pink-brown noise masking voices & urban transit clatter
        a_smooth = 0.12
        a_low = 0.028
        for i in range(gen_frames):
            w_common = rng.uniform(-1.0, 1.0)
            wl = 0.55 * w_common + 0.45 * rng.uniform(-1.0, 1.0)
            wr = 0.55 * w_common + 0.45 * rng.uniform(-1.0, 1.0)

            p0_l = 0.997 * p0_l + wl * 0.099
            p1_l = 0.963 * p1_l + wl * 0.296
            p2_l = 0.570 * p2_l + wl * 0.600
            pink_l = (p0_l + p1_l + p2_l) * 0.22
            lp1_l += a_smooth * (pink_l - lp1_l)
            lp2_l += a_low * (wl - lp2_l)

            p0_r = 0.997 * p0_r + wr * 0.099
            p1_r = 0.963 * p1_r + wr * 0.296
            p2_r = 0.570 * p2_r + wr * 0.600
            pink_r = (p0_r + p1_r + p2_r) * 0.22
            lp1_r += a_smooth * (pink_r - lp1_r)
            lp2_r += a_low * (wr - lp2_r)

            t = i / SAMPLE_RATE
            swell = 0.93 + 0.07 * math.sin(two_pi * (t / duration_s))
            raw_l[i] = (lp1_l * 1.45 + lp2_l * 1.95) * swell
            raw_r[i] = (lp1_r * 1.45 + lp2_r * 1.95) * swell

    else:  # "train"
        # Cozy train cabin noise with soothing rhythmic double-pulse rail cadence (every 1.5s)
        a_cabin = 0.055
        a_rail = 0.16
        cycle_s = 1.5
        for i in range(gen_frames):
            w_common = rng.uniform(-1.0, 1.0)
            wl = 0.62 * w_common + 0.38 * rng.uniform(-1.0, 1.0)
            wr = 0.62 * w_common + 0.38 * rng.uniform(-1.0, 1.0)

            lp1_l += a_cabin * (wl - lp1_l)
            lp2_l += a_cabin * (lp1_l - lp2_l)
            air_l += a_rail * (wl - air_l)

            lp1_r += a_cabin * (wr - lp1_r)
            lp2_r += a_cabin * (lp1_r - lp2_r)
            air_r += a_rail * (wr - air_r)

            # Soft double-pulse rail joint envelope at t=0.25s and t=0.47s in each 1.5s bar
            phase = (i / SAMPLE_RATE) % cycle_s
            p1 = math.exp(-((phase - 0.25) / 0.055) ** 2)
            p2 = math.exp(-((phase - 0.47) / 0.065) ** 2) * 0.78
            rail_env = 1.0 + 0.42 * (p1 + p2)
            thump = 0.065 * (p1 + p2) * math.sin(two_pi * 64.0 * phase)

            raw_l[i] = lp2_l * 2.55 * rail_env + (air_l - lp1_l) * 0.22 + thump
            raw_r[i] = lp2_r * 2.55 * rail_env + (air_r - lp1_r) * 0.22 + thump

    # Seamless equal-power crossfade over xfade_frames so loop boundary is completely silent
    for i in range(xfade_frames):
        frac = i / xfade_frames
        fade_in = math.sin(frac * math.pi * 0.5)
        fade_out = math.cos(frac * math.pi * 0.5)
        tail_idx = total_frames + i
        raw_l[i] = raw_l[i] * fade_in + raw_l[tail_idx] * fade_out
        raw_r[i] = raw_r[i] * fade_in + raw_r[tail_idx] * fade_out

    # Normalize safely to comfortable RMS (~ -15 dBFS) without clipping
    peak = max(
        max((abs(v) for v in raw_l[:total_frames]), default=1.0),
        max((abs(v) for v in raw_r[:total_frames]), default=1.0),
        1e-6,
    )
    scale = (0.48 / peak) * 32767.0

    pcm = array("h", [0] * (total_frames * CHANNELS))
    for i in range(total_frames):
        sl = int(max(-32767, min(32767, raw_l[i] * scale)))
        sr = int(max(-32767, min(32767, raw_r[i] * scale)))
        pcm[i * 2] = sl
        pcm[i * 2 + 1] = sr
    if sys.byteorder == "big":
        pcm.byteswap()
    return pcm.tobytes()


class CommuteAudioPlayer:
    """Thread-safe Windows desktop ambient sound player (native winmm.dll waveOut)."""

    def __init__(self, volume: float = 0.65) -> None:
        self._lock = threading.RLock()
        self._volume = max(0.0, min(1.0, float(volume)))
        self._mode = "off"
        self._cache: dict[str, bytes] = {}
        self._stop_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen[bytes]] = None

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def volume(self) -> float:
        with self._lock:
            return self._volume

    def set_volume(self, volume: float) -> float:
        """Update playback volume smoothly (0.0..1.0)."""
        clamped = max(0.0, min(1.0, float(volume)))
        with self._lock:
            self._volume = clamped
            return self._volume

    def play(self, mode: str) -> None:
        """Start playing soothing ambient soundscape for mode, or stop when mode == 'off'."""
        if mode not in VALID_COMMUTE_MODES:
            raise ValueError(f"Unsupported commute sound mode: {mode}")
        if mode == "off":
            self.stop()
            return

        with self._lock:
            if self._mode == mode and self._worker is not None and self._worker.is_alive():
                return

        self.stop()
        pcm = self._get_loop_pcm(mode)

        with self._lock:
            self._mode = mode
            self._stop_event = threading.Event()
            stop_ev = self._stop_event
            target = self._run_winmm if sys.platform == "win32" else self._run_posix_fallback
            self._worker = threading.Thread(
                target=target,
                args=(pcm, stop_ev),
                daemon=True,
                name=f"commute-audio-{mode}",
            )
            self._worker.start()

    def stop(self) -> None:
        """Immediately stop any active ambient sound playback and release the audio sink."""
        with self._lock:
            self._mode = "off"
            self._stop_event.set()
            proc, self._proc = self._proc, None
            worker, self._worker = self._worker, None

        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=0.8)

    def _get_loop_pcm(self, mode: str) -> bytes:
        with self._lock:
            cached = self._cache.get(mode)
        if cached is not None:
            return cached
        pcm = _synthesize_loop_pcm(mode)
        with self._lock:
            self._cache[mode] = pcm
        return pcm

    def _run_winmm(self, pcm: bytes, stop_ev: threading.Event) -> None:
        """Stream looping stereo PCM via Win32 winmm.dll waveOut with CALLBACK_EVENT."""
        winmm = None
        kernel32 = None
        h_event = None
        h_wave_out = wintypes.HANDLE()
        opened = False
        slots: list[tuple[Any, _WAVEHDR]] = []

        try:
            winmm, kernel32 = _load_winmm()
            h_event = kernel32.CreateEventW(None, False, False, None)
            if not h_event:
                return

            wfx = _WAVEFORMATEX()
            wfx.wFormatTag = WAVE_FORMAT_PCM
            wfx.nChannels = CHANNELS
            wfx.nSamplesPerSec = SAMPLE_RATE
            wfx.wBitsPerSample = SAMPLE_WIDTH * 8
            wfx.nBlockAlign = CHANNELS * SAMPLE_WIDTH
            wfx.nAvgBytesPerSec = SAMPLE_RATE * wfx.nBlockAlign
            wfx.cbSize = 0

            event_val = h_event.value if hasattr(h_event, "value") else h_event
            res = winmm.waveOutOpen(
                ctypes.byref(h_wave_out),
                WAVE_MAPPER,
                ctypes.byref(wfx),
                int(event_val),
                0,
                CALLBACK_EVENT,
            )
            if res != MMSYSERR_NOERROR:
                return
            opened = True

            offset = 0
            fade_steps = 4
            step = 0
            hdr_size = ctypes.sizeof(_WAVEHDR)

            def prepare_and_write(slot_idx: int) -> bool:
                nonlocal offset, step
                raw_chunk, offset = _slice_loop(pcm, offset, CHUNK_BYTES)
                with self._lock:
                    target_vol = self._volume
                if step < fade_steps:
                    step += 1
                    gain = target_vol * (step / fade_steps)
                else:
                    gain = target_vol
                scaled = _scale_pcm_chunk(raw_chunk, gain)

                buf = ctypes.create_string_buffer(scaled, len(scaled))
                hdr = _WAVEHDR()
                hdr.lpData = ctypes.addressof(buf)
                hdr.dwBufferLength = len(scaled)
                hdr.dwBytesRecorded = 0
                hdr.dwUser = slot_idx
                hdr.dwFlags = 0
                hdr.dwLoops = 0
                hdr.lpNext = None
                hdr.reserved = 0

                if winmm.waveOutPrepareHeader(h_wave_out, ctypes.byref(hdr), hdr_size) != MMSYSERR_NOERROR:
                    return False
                if winmm.waveOutWrite(h_wave_out, ctypes.byref(hdr), hdr_size) != MMSYSERR_NOERROR:
                    winmm.waveOutUnprepareHeader(h_wave_out, ctypes.byref(hdr), hdr_size)
                    return False

                if slot_idx < len(slots):
                    slots[slot_idx] = (buf, hdr)
                else:
                    slots.append((buf, hdr))
                return True

            # Prime ring buffer for gapless playback
            for idx in range(NUM_WINMM_BUFFERS):
                if stop_ev.is_set() or not prepare_and_write(idx):
                    return

            # Refill completed buffers as Windows signals CALLBACK_EVENT
            while not stop_ev.is_set():
                kernel32.WaitForSingleObject(h_event, 50)
                if stop_ev.is_set():
                    break
                for idx in range(len(slots)):
                    if stop_ev.is_set():
                        break
                    _buf, hdr = slots[idx]
                    if hdr.dwFlags & WHDR_DONE:
                        winmm.waveOutUnprepareHeader(h_wave_out, ctypes.byref(hdr), hdr_size)
                        if not prepare_and_write(idx):
                            return
        except Exception:
            pass
        finally:
            if opened and winmm is not None:
                try:
                    winmm.waveOutReset(h_wave_out)
                except Exception:
                    pass
                hdr_size = ctypes.sizeof(_WAVEHDR)
                for _buf, hdr in slots:
                    try:
                        if hdr.dwFlags & WHDR_PREPARED:
                            winmm.waveOutUnprepareHeader(h_wave_out, ctypes.byref(hdr), hdr_size)
                    except Exception:
                        pass
                try:
                    winmm.waveOutClose(h_wave_out)
                except Exception:
                    pass
            if h_event and kernel32 is not None:
                try:
                    kernel32.CloseHandle(h_event)
                except Exception:
                    pass

    def _run_posix_fallback(self, pcm: bytes, stop_ev: threading.Event) -> None:
        """Optional fallback when running tests or dev sessions on Linux."""
        cmd: Optional[list[str]] = None
        if shutil.which("paplay"):
            cmd = [
                "paplay",
                "--raw",
                f"--rate={SAMPLE_RATE}",
                f"--channels={CHANNELS}",
                "--format=s16le",
                "--client-name=MiBuds Windows",
                "--stream-name=Immersive commute",
                "-",
            ]
        elif shutil.which("aplay"):
            cmd = [
                "aplay",
                "-q",
                "-f",
                "S16_LE",
                "-r",
                str(SAMPLE_RATE),
                "-c",
                str(CHANNELS),
                "-t",
                "raw",
                "-",
            ]
        if cmd is None:
            return

        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self._lock:
                if stop_ev.is_set():
                    proc.terminate()
                    return
                self._proc = proc

            offset = 0
            while not stop_ev.is_set() and proc.poll() is None and proc.stdin is not None:
                chunk, offset = _slice_loop(pcm, offset, CHUNK_BYTES)
                with self._lock:
                    vol = self._volume
                proc.stdin.write(_scale_pcm_chunk(chunk, vol))
                proc.stdin.flush()
                time.sleep(0.02)
        except Exception:
            pass
        finally:
            if proc is not None:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                    proc.terminate()
                except Exception:
                    pass
            with self._lock:
                if self._proc is proc:
                    self._proc = None
