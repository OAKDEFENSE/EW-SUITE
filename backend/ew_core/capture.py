"""Capture receiver: run a recorded multichannel I/Q capture through the pipeline.

Implements the same ``acquire(receiver, time)`` contract as the simulation, so detector,
tracker, classifier and API see a receiver, not a file. Each tick consumes the samples the
tick covers, forms the power spectrum from channel 0, and for every detected signal builds a
snapshot matrix (one FFT bin per channel over several sub-blocks) and runs
:func:`ew_core.df.estimate_aoa` on it. Bearings therefore come from the recorded samples.

What this is not: a calibrated receiver. Spectrum levels are dBFS plus a stated offset,
there is no pulse-descriptor measurement (``pulse`` is None), and the platform is static at
a stated position, so bearings-only geolocation will not converge. Frames are labelled
``source="capture"``: recorded samples processed live, which is neither simulation nor a
live receiver, and the console says so.

Capture format: a ``.npy`` holding an ``(n_channels, n_samples)`` complex array (channels-
last layouts are transposed when obvious) with the sample rate and centre frequency given
beside it. ``make_demo`` writes a synthetic capture for trying the path; its output is
labelled synthetic in the file name and in the capture info.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import df as dfmod
from .models import (
    BlueNetwork,
    CaptureInfo,
    DfSetup,
    Ownship,
    Position,
    ReceiverConfig,
    SpectrumFrame,
)
from .simulation import PulseDescriptor


class CaptureError(ValueError):
    pass


def load_capture(path: str | Path, min_channels: int = 2) -> np.ndarray:
    """``(n_ch, N)`` complex128 from a .npy; refuses 1-D, real or non-finite data."""
    p = Path(path)
    try:
        z = np.load(p, allow_pickle=False, mmap_mode="r")
    except (OSError, ValueError) as exc:
        raise CaptureError(f"{p}: {exc}") from exc
    if z.ndim != 2:
        raise CaptureError(f"{p.name}: expected a 2-D (n_channels, N) array, got shape {z.shape}")
    if not np.iscomplexobj(z):
        raise CaptureError(f"{p.name}: expected complex I/Q samples, got {z.dtype}")
    arr = np.asarray(z)
    if arr.shape[0] > arr.shape[1] and arr.shape[1] >= min_channels:
        arr = arr.T
    if arr.shape[0] < min_channels:
        raise CaptureError(
            f"{p.name}: {arr.shape[0]} channel(s); direction finding needs {min_channels}"
        )
    if not np.isfinite(arr).all():
        raise CaptureError(f"{p.name}: non-finite samples")
    return np.ascontiguousarray(arr.astype(np.complex128))


@dataclass
class _Static:
    """Stands in for ``Scenario`` so the engine can read a title and blue network."""

    title: str
    blue_network: BlueNetwork
    emitters: list = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.emitters = []


class CaptureReceiver:
    """Receiver adapter over a multichannel capture file."""

    def __init__(
        self,
        path: str | Path,
        *,
        fs: float,
        centre_hz: float,
        geometry: str = "uca:5:half",
        position: Position | None = None,
        heading_deg: float = 0.0,
        loop: bool = True,
        calibration_offset_db: float = 0.0,
        df_method: str = "music",
        snapshots: int = 32,
        synthetic: bool = False,
    ) -> None:
        if fs <= 0 or centre_hz <= 0:
            raise CaptureError("sample rate and centre frequency must be positive")
        self.path = Path(path)
        self.samples = load_capture(self.path)
        self.fs = float(fs)
        self.centre_hz = float(centre_hz)
        self.n_ch, self.n_samples = self.samples.shape
        self.geom = dfmod.parse_geometry(geometry, centre_hz)
        if self.geom.n != self.n_ch:
            raise CaptureError(
                f"geometry {geometry} has {self.geom.n} elements but the capture has "
                f"{self.n_ch} channels"
            )
        self.position = position or Position(lat=0.0, lon=0.0, alt_m=0.0)
        self.heading_deg = heading_deg
        self.loop = loop
        self.calibration_offset_db = calibration_offset_db
        self.synthetic = synthetic
        kind = geometry.split(":")[0]
        self.df_setup = DfSetup(
            array=f"{kind}{self.n_ch}",
            n_elements=self.n_ch,
            method=df_method,  # type: ignore[arg-type]
            snapshots=snapshots,
            design_freq_hz=centre_hz,
        )
        self.scenario = _Static(title=f"Capture {self.path.name}", blue_network=BlueNetwork())
        self.t = 0.0
        self.cursor = 0
        self.ended = False

    # ----------------------------------------------------------------- contract
    @property
    def band(self) -> tuple[float, float]:
        return self.centre_hz - self.fs / 2, self.centre_hz + self.fs / 2

    @property
    def duration_s(self) -> float:
        return self.n_samples / self.fs

    def step(self, dt: float) -> None:
        self.t += dt

    def ownship(self) -> Ownship:
        return Ownship(position=self.position, heading_deg=self.heading_deg, speed_mps=0.0)

    def info(self) -> CaptureInfo:
        return CaptureInfo(
            name=self.path.name,
            fs=self.fs,
            centre_hz=self.centre_hz,
            n_channels=self.n_ch,
            duration_s=self.duration_s,
            position_s=self.cursor / self.fs,
            looping=self.loop,
            ended=self.ended,
            geometry=self.geom.name,
            calibration_offset_db=self.calibration_offset_db,
            synthetic=self.synthetic,
        )

    def _block(self, n: int) -> np.ndarray | None:
        """Next ``n`` samples per channel, wrapping when looping; None when finished."""
        if n <= 0:
            return None
        if self.cursor + n <= self.n_samples:
            out = self.samples[:, self.cursor : self.cursor + n]
            self.cursor += n
            return out
        if not self.loop:
            self.ended = True
            return None
        parts = [self.samples[:, self.cursor :]]
        need = n - (self.n_samples - self.cursor)
        self.cursor = 0
        while need >= self.n_samples:
            parts.append(self.samples)
            need -= self.n_samples
        parts.append(self.samples[:, :need])
        self.cursor = need
        return np.concatenate(parts, axis=1)

    def acquire(
        self, rx: ReceiverConfig, wall_time: float, dt: float = 0.2
    ) -> tuple[SpectrumFrame, list[PulseDescriptor]]:
        n_bins = rx.n_bins
        want = max(n_bins * 4, int(self.fs * dt))
        block = self._block(min(want, self.n_samples))
        start, stop = self.band
        if block is None:
            return SpectrumFrame(
                time=wall_time, start_hz=start, stop_hz=stop, power_dbm=[], noise_floor_dbm=-100.0
            ), []
        # Sub-blocks of n_bins samples: averaged for the spectrum, kept per channel for DF.
        k = block.shape[1] // n_bins
        sub = block[:, : k * n_bins].reshape(self.n_ch, k, n_bins)
        win = np.hanning(n_bins)
        spec = np.fft.fftshift(np.fft.fft(sub * win, axis=2), axes=2)  # (n_ch, k, n_bins)
        psd = np.mean(np.abs(spec[0]) ** 2, axis=0) / (win.sum() ** 2)
        power_db = 10 * np.log10(np.maximum(psd, 1e-30)) + self.calibration_offset_db
        frame = SpectrumFrame(
            time=wall_time,
            start_hz=start,
            stop_hz=stop,
            power_dbm=[round(float(v), 1) for v in power_db],
            noise_floor_dbm=float(np.median(power_db)),
        )
        descriptors = self._direction_find(frame, spec, rx)
        return frame, descriptors

    def _direction_find(
        self, frame: SpectrumFrame, spec: np.ndarray, rx: ReceiverConfig
    ) -> list[PulseDescriptor]:
        from .detector import detect

        out: list[PulseDescriptor] = []
        bin_w = frame.bin_width_hz
        for det in detect(frame, rx.detection_threshold_db):
            b = int(round((det.freq_hz - frame.start_hz) / bin_w - 0.5))
            b = min(max(b, 0), spec.shape[2] - 1)
            # Snapshot matrix: this bin on every channel across the sub-blocks, and the
            # neighbouring bins when the signal is wider than one bin.
            half = max(0, int(det.bandwidth_hz / bin_w / 2))
            lo, hi = max(0, b - half), min(spec.shape[2], b + half + 1)
            x = spec[:, :, lo:hi].reshape(self.n_ch, -1)
            if x.shape[1] < 2:
                continue
            peaks = dfmod.estimate_aoa(x, self.geom, det.freq_hz, self.df_setup.method)
            if not peaks or not math.isfinite(peaks[0].az_deg):
                continue
            out.append(
                PulseDescriptor(
                    freq_hz=det.freq_hz,
                    bearing_deg=peaks[0].az_deg,
                    power_dbm=det.power_dbm,
                    pulse=None,
                    bearing_ambiguous=peaks[0].ambiguous,
                )
            )
        return out


# -------------------------------------------------------------------------- demo capture
def make_demo(
    path: str | Path,
    *,
    fs: float = 2e6,
    centre_hz: float = 2.44e9,
    seconds: float = 2.0,
    geometry: str = "uca:5:half",
    sources: list[tuple[float, float, float]] | None = None,
    noise_dbfs: float = -60.0,
    seed: int = 1,
) -> Path:
    """Write a SYNTHETIC multichannel capture: tones at (offset_hz, bearing_deg, level_dbfs)
    arriving at the array from their bearings, over white noise. For trying the capture path
    when no real recording is to hand; never present it as real data."""
    rng = np.random.default_rng(seed)
    geom = dfmod.parse_geometry(geometry, centre_hz)
    n = int(fs * seconds)
    t = np.arange(n) / fs
    sources = sources or [(-300e3, 70.0, -20.0), (450e3, 215.0, -30.0)]
    x = (rng.normal(size=(geom.n, n)) + 1j * rng.normal(size=(geom.n, n))) * (
        10 ** (noise_dbfs / 20) / math.sqrt(2)
    )
    for offset_hz, az, level_dbfs in sources:
        a = dfmod.steering(geom, centre_hz, az)[:, 0]
        tone = np.exp(2j * math.pi * offset_hz * t) * 10 ** (level_dbfs / 20)
        x += a[:, None] * tone[None, :]
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.save(out, x.astype(np.complex64))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write a synthetic multichannel demo capture")
    ap.add_argument("out", help="output .npy (name it synthetic)")
    ap.add_argument("--fs", type=float, default=2e6)
    ap.add_argument("--centre", type=float, default=2.44e9)
    ap.add_argument("--seconds", type=float, default=2.0)
    ap.add_argument("--geom", default="uca:5:half")
    args = ap.parse_args(argv)
    p = make_demo(
        args.out, fs=args.fs, centre_hz=args.centre, seconds=args.seconds, geometry=args.geom
    )
    print(
        f"wrote SYNTHETIC capture {p}: {args.geom} at {args.fs:g} S/s, centre {args.centre:g} Hz",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
