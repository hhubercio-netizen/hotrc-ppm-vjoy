"""
HotRC HT-10A / CT-10A DSC PPM -> vJoy Bridge
Reads raw PPM audio directly from Wejscie liniowe (Line-In),
decodes falling-edge intervals (handles HotRC's split 3.3ms+3.3ms sync gap),
and feeds all 8 proportional channels directly into vJoy device 1.
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import c_bool, c_int, c_long, c_ubyte, c_uint, c_void_p
from pathlib import Path

import numpy as np
import sounddevice as sd

# --- Configuration ---
VJOY_ID = 1
VJOY_DLL_PATH = Path(r"C:\Program Files\vJoy\x64\vJoyInterface.dll")
PREFERRED_DEVICE_KEYWORDS = ("wejście liniowe", "wejscie liniowe", "line input", "line in")
PREFERRED_HOSTAPIS = ("Windows WASAPI", "Windows DirectSound", "MME")

SAMPLE_RATE = 44100
BLOCK_SIZE = 256  # ~5.8 ms per block for low latency

# PPM timing bounds (in milliseconds)
MIN_PULSE_MS = 0.70
MAX_PULSE_MS = 2.40
SYNC_MIN_MS = 2.60

# Channel center/range in microseconds for vJoy mapping
CH_MIN_US = 1000.0
CH_MAX_US = 2000.0

# vJoy HID axis usages (matching Windows/SmartPropoPlus order)
HID_AXES = [
    ("CH1", "X", 0x30),
    ("CH2", "Y", 0x31),
    ("CH3", "Z", 0x32),
    ("CH4", "Rx", 0x33),
    ("CH5", "Ry", 0x34),
    ("CH6", "Rz", 0x35),
    ("CH7", "SL0", 0x36),
    ("CH8", "SL1", 0x37),
]

# vJoy status enum
VJD_STAT_OWN = 0   # Owned by this feeder
VJD_STAT_FREE = 1  # Available
VJD_STAT_BUSY = 2  # Owned by another feeder (e.g. SmartPropoPlus)
VJD_STAT_MISS = 3  # Not installed/enabled
VJD_STAT_UNKN = 4  # Unknown


class VJoyFeeder:
    """Thin ctypes wrapper around the installed 64-bit vJoyInterface.dll."""

    def __init__(self, device_id: int = 1, dll_path: Path = VJOY_DLL_PATH) -> None:
        if not dll_path.exists():
            raise FileNotFoundError(f"Nie znaleziono sterownika vJoy: {dll_path}")
        self.device_id = device_id
        self.dll = ctypes.WinDLL(str(dll_path))

        self.dll.vJoyEnabled.restype = c_bool
        self.dll.GetVJDStatus.argtypes = [c_uint]
        self.dll.GetVJDStatus.restype = c_int
        self.dll.AcquireVJD.argtypes = [c_uint]
        self.dll.AcquireVJD.restype = c_bool
        self.dll.RelinquishVJD.argtypes = [c_uint]
        self.dll.RelinquishVJD.restype = c_void_p
        self.dll.ResetVJD.argtypes = [c_uint]
        self.dll.ResetVJD.restype = c_bool
        self.dll.SetAxis.argtypes = [c_long, c_uint, c_uint]
        self.dll.SetAxis.restype = c_bool
        self.dll.SetBtn.argtypes = [c_bool, c_uint, c_ubyte]
        self.dll.SetBtn.restype = c_bool
        self.dll.GetVJDButtonNumber.argtypes = [c_uint]
        self.dll.GetVJDButtonNumber.restype = c_int
        self.dll.GetVJDAxisExist.argtypes = [c_uint, c_uint]
        self.dll.GetVJDAxisExist.restype = c_bool

        self.enabled_axes: list[tuple[int, str, int]] = []
        self.num_buttons = 0
        self.acquired = False

    def connect(self) -> None:
        if not self.dll.vJoyEnabled():
            raise RuntimeError("Sterownik vJoy nie jest włączony.")

        status = self.dll.GetVJDStatus(self.device_id)
        if status == VJD_STAT_BUSY:
            raise RuntimeError(
                f"vJoy Device {self.device_id} jest ZAJĘTY przez inny program!\n"
                "Zamknij SmartPropoPlus przyciskiem EXIT i uruchom ten skrypt ponownie."
            )
        if status == VJD_STAT_MISS:
            raise RuntimeError(f"vJoy Device {self.device_id} nie istnieje w systemie.")
        if status not in (VJD_STAT_FREE, VJD_STAT_OWN):
            raise RuntimeError(f"Nieznany status vJoy Device {self.device_id}: {status}")

        if not self.dll.AcquireVJD(self.device_id):
            raise RuntimeError(f"Nie udało się przejąć vJoy Device {self.device_id}.")

        self.acquired = True
        self.dll.ResetVJD(self.device_id)
        self.num_buttons = self.dll.GetVJDButtonNumber(self.device_id)
        for idx, (_ch_name, axis_name, usage) in enumerate(HID_AXES):
            if self.dll.GetVJDAxisExist(self.device_id, usage):
                self.enabled_axes.append((idx, axis_name, usage))

    def send_channels(self, channels_us: list[float]) -> None:
        if not self.acquired:
            return
        for idx, _axis_name, usage in self.enabled_axes:
            if idx < len(channels_us):
                val = int(round((channels_us[idx] - CH_MIN_US) / (CH_MAX_US - CH_MIN_US) * 32767.0)) + 1
                val = max(1, min(32768, val))
                self.dll.SetAxis(val, self.device_id, usage)

        # Optionally mirror aux channels CH5..CH8 as virtual buttons 1..4 if available
        for btn_i in range(min(4, self.num_buttons)):
            ch_idx = 4 + btn_i
            if ch_idx < len(channels_us):
                pressed = channels_us[ch_idx] > 1600.0
                self.dll.SetBtn(pressed, self.device_id, btn_i + 1)

    def close(self) -> None:
        if self.acquired:
            self.dll.RelinquishVJD(self.device_id)
            self.acquired = False


class PPMDecoder:
    """Sub-sample falling-edge PPM decoder with hysteresis and sync gap detection."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self.sample_counter = 0
        self.last_fall_sample: float | None = None
        self.state_high = False
        self.sig_min = -0.3
        self.sig_max = 0.3
        self.current_frame: list[float] = []
        self.last_good_frame: list[float] = [1500.0] * 8
        self.frame_count = 0
        self.last_frame_time = 0.0
        self.channel_idx = 1  # default Right (auto-updated)
        self._channel_locked = False
        self._seen_sync = False

    def process_block(self, block: np.ndarray) -> list[float] | None:
        """Processes a stereo float32 audio block. Returns decoded frame (us) if a new frame completed."""
        if block.ndim == 2 and block.shape[1] >= 2:
            if not self._channel_locked:
                ptp0 = float(np.ptp(block[:, 0]))
                ptp1 = float(np.ptp(block[:, 1]))
                if max(ptp0, ptp1) > 0.05:
                    self.channel_idx = 1 if ptp1 >= ptp0 else 0
                    self._channel_locked = True
            sig = block[:, self.channel_idx]
        else:
            sig = block.reshape(-1)

        # Smoothly track signal min/max to stay immune to volume changes & DC drift
        b_min = float(sig.min())
        b_max = float(sig.max())
        self.sig_min = 0.90 * self.sig_min + 0.10 * min(b_min, self.sig_min + 0.02)
        self.sig_max = 0.90 * self.sig_max + 0.10 * max(b_max, self.sig_max - 0.02)
        span = self.sig_max - self.sig_min
        if span < 0.04:
            self.sample_counter += len(sig)
            return None

        mid = 0.5 * (self.sig_min + self.sig_max)
        hyst = 0.12 * span
        high_thr = mid + hyst
        low_thr = mid - hyst

        completed_frame: list[float] | None = None
        sr_ms = self.sample_rate / 1000.0
        prev_sample = float(sig[0])

        for i in range(len(sig)):
            val = float(sig[i])
            if not self.state_high:
                if val > high_thr:
                    self.state_high = True
            else:
                if val < low_thr:
                    self.state_high = False
                    # Linear interpolation for sub-sample falling-edge accuracy
                    denom = prev_sample - val
                    frac = (prev_sample - low_thr) / denom if denom > 1e-6 else 0.0
                    frac = max(0.0, min(1.0, frac))
                    edge_pos = self.sample_counter + (i - 1) + frac

                    if self.last_fall_sample is not None:
                        dt_ms = (edge_pos - self.last_fall_sample) / sr_ms
                        if dt_ms >= SYNC_MIN_MS:
                            # End of frame! Discard the partial startup frame before the first sync gap.
                            if self._seen_sync and 4 <= len(self.current_frame) <= 12:
                                self.last_good_frame = list(self.current_frame)
                                self.frame_count += 1
                                self.last_frame_time = time.monotonic()
                                completed_frame = self.last_good_frame
                            self._seen_sync = True
                            self.current_frame = []
                        elif self._seen_sync and MIN_PULSE_MS <= dt_ms <= MAX_PULSE_MS:
                            self.current_frame.append(dt_ms * 1000.0)
                    self.last_fall_sample = edge_pos
            prev_sample = val

        self.sample_counter += len(sig)
        return completed_frame


def find_line_in_device() -> tuple[int, dict]:
    """Find Wejscie liniowe (Realtek) preferring WASAPI for lowest latency."""
    devices = sd.query_devices()
    candidates: list[tuple[int, int, dict]] = []
    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] <= 0:
            continue
        name_l = dev["name"].lower()
        api_name = sd.query_hostapis(dev["hostapi"])["name"]
        if any(kw in name_l for kw in PREFERRED_DEVICE_KEYWORDS):
            try:
                api_rank = PREFERRED_HOSTAPIS.index(api_name)
            except ValueError:
                api_rank = len(PREFERRED_HOSTAPIS)
            # Prefer Realtek over generic virtual entries
            rt_rank = 0 if "realtek" in name_l else 1
            candidates.append((api_rank, rt_rank, {"idx": idx, "name": dev["name"], "api": api_name, "sr": int(dev["default_samplerate"]), "ch": min(2, dev["max_input_channels"])}))
    if not candidates:
        raise RuntimeError("Nie znaleziono urządzenia 'Wejście liniowe' (Line-In).")
    candidates.sort(key=lambda x: (x[0], x[1]))
    chosen = candidates[0][2]
    return chosen["idx"], chosen


def format_bar(us: float, width: int = 16) -> str:
    norm = (us - CH_MIN_US) / (CH_MAX_US - CH_MIN_US)
    norm = max(0.0, min(1.0, norm))
    pos = int(round(norm * (width - 1)))
    chars = ["-"] * width
    chars[pos] = "#"
    return "[" + "".join(chars) + "]"


def main() -> int:
    print("=" * 60)
    print("  HotRC HT-10A / CT-10A  PPM -> vJoy  (bez SmartPropoPlus)")
    print("=" * 60)

    try:
        dev_idx, dev_info = find_line_in_device()
    except Exception as exc:
        print(f"[BLAD AUDIO] {exc}")
        return 1

    print(f"Wejscie audio : [{dev_idx}] {dev_info['name']} ({dev_info['api']})")
    print(f"Parametry     : {dev_info['sr']} Hz, {dev_info['ch']} ch")

    feeder = VJoyFeeder(device_id=VJOY_ID)
    try:
        feeder.connect()
    except Exception as exc:
        print(f"\n[BLAD vJoy] {exc}")
        return 1

    axes_str = ", ".join(a[1] for a in feeder.enabled_axes)
    print(f"vJoy Device   : #{VJOY_ID} polaczony! Osie: {axes_str} | Przyciski: {feeder.num_buttons}")
    print("\nPoruszaj drazkami! Aby zamknac program, wcisnij Ctrl+C.\n")

    decoder = PPMDecoder(sample_rate=dev_info["sr"])
    last_print = 0.0
    last_count = 0
    hz = 0.0

    def audio_callback(indata, frames, time_info, status):
        nonlocal last_print, last_count, hz
        frame = decoder.process_block(indata)
        if frame is not None:
            feeder.send_channels(frame)

        now = time.monotonic()
        if now - last_print >= 0.12:
            dt = now - last_print
            if dt > 0:
                hz = (decoder.frame_count - last_count) / dt
            last_count = decoder.frame_count
            last_print = now

            if now - decoder.last_frame_time > 0.5:
                sys.stdout.write(f"\rOczekiwanie na sygnal PPM z radia... (kanal={'R' if decoder.channel_idx==1 else 'L'})      ")
                sys.stdout.flush()
            else:
                ch_vals = decoder.last_good_frame
                line = f"\rOK {hz:4.0f} Hz | {len(ch_vals)}CH | " + " ".join(
                    f"C{i+1}:{int(round(v)):4d}" for i, v in enumerate(ch_vals[:8])
                )
                sys.stdout.write(line + "   ")
                sys.stdout.flush()

    try:
        with sd.InputStream(
            device=dev_idx,
            channels=dev_info["ch"],
            samplerate=dev_info["sr"],
            blocksize=BLOCK_SIZE,
            dtype="float32",
            callback=audio_callback,
        ):
            while True:
                time.sleep(0.1)
    except KeyboardInterrupt:
        print("\n\nZamykanie...")
    except Exception as exc:
        print(f"\n[BLAD STRUMIENIA] {exc}")
        return 1
    finally:
        feeder.close()
        print("vJoy zwolniony. Do zobaczenia!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
