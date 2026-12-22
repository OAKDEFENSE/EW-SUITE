"""Direction finding from multichannel samples.

Takes an antenna array geometry and an ``(n_elements, n_snapshots)`` complex snapshot
matrix and returns a bearing. Nothing else in the pipeline makes a bearing: the simulated
receiver synthesises array samples and calls :func:`estimate_aoa`, and a hardware adapter
with a multichannel front end does the same with real samples.

Model: narrowband, far field, plane wave, coplanar array, no mutual coupling, no
calibration error. The front/back mirror of a linear array and the grating lobes of a
sparse array are reported through ``DfPeak.ambiguous``, never hidden.

Bartlett and MUSIC after Van Trees, *Optimum Array Processing* (2002) ch. 2 and 9;
Schmidt, IEEE T-AP 34(3), 1986; interferometer ambiguity after Lipsky, *Microwave Passive
Direction Finding* (2004) ch. 4.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

C0 = 299_792_458.0
AMBIGUITY_DB = 3.0
"""A second spectrum peak within this many dB of the strongest makes the answer ambiguous."""
DEFAULT_GRID_DEG = 0.5
DfMethod = Literal["music", "bartlett", "interferometer"]
METHODS: tuple[DfMethod, ...] = ("music", "bartlett", "interferometer")


# ---------------------------------------------------------------------------- geometry
@dataclass(frozen=True)
class ArrayGeometry:
    """Element positions in metres in the horizontal plane: x east, y north."""

    x_m: tuple[float, ...]
    y_m: tuple[float, ...]
    name: str = "array"

    def __post_init__(self) -> None:
        if len(self.x_m) != len(self.y_m) or len(self.x_m) < 2:
            raise ValueError("an array needs at least two elements with x and y for each")

    @property
    def n(self) -> int:
        return len(self.x_m)

    def positions(self) -> np.ndarray:
        return np.column_stack([np.asarray(self.x_m, float), np.asarray(self.y_m, float)])

    def is_linear(self, tol: float = 1e-9) -> bool:
        p = self.positions() - self.positions().mean(0)
        return bool(np.linalg.matrix_rank(p, tol=tol) < 2)


def ula(n: int, spacing_m: float, axis_deg: float = 90.0, name: str | None = None) -> ArrayGeometry:
    """Uniform linear array of ``n`` elements along bearing ``axis_deg`` (90 = east-west)."""
    k = np.arange(n) - (n - 1) / 2.0
    th = math.radians(axis_deg)
    return ArrayGeometry(
        tuple(float(v) for v in k * spacing_m * math.sin(th)),
        tuple(float(v) for v in k * spacing_m * math.cos(th)),
        name or f"ula{n}",
    )


def uca(n: int, radius_m: float, name: str | None = None) -> ArrayGeometry:
    """Uniform circular array of ``n`` elements, the first at north."""
    az = np.radians(360.0 * np.arange(n) / n)
    return ArrayGeometry(
        tuple(float(v) for v in radius_m * np.sin(az)),
        tuple(float(v) for v in radius_m * np.cos(az)),
        name or f"uca{n}",
    )


def spacing_for(freq_hz: float, fraction: float = 0.5) -> float:
    """Element spacing of ``fraction`` wavelengths at ``freq_hz``."""
    return fraction * C0 / freq_hz


def parse_geometry(spec: str, freq_hz: float | None = None) -> ArrayGeometry:
    """``ula:N:D`` or ``uca:N:R`` with D, R in metres, or ``...:half`` for a half-wavelength
    spacing (ULA) or chord (UCA) at ``freq_hz``."""
    parts = spec.split(":")
    if len(parts) != 3:
        raise ValueError("geometry must be kind:N:size, e.g. uca:5:half or ula:4:0.016")
    kind, n_s, size = parts
    n = int(n_s)
    if size == "half":
        if not freq_hz:
            raise ValueError("'half' spacing needs the design frequency")
        d = spacing_for(freq_hz)
        size_m = d if kind == "ula" else d / (2 * math.sin(math.pi / n))
    else:
        size_m = float(size)
    if kind == "ula":
        return ula(n, size_m)
    if kind == "uca":
        return uca(n, size_m)
    raise ValueError("geometry must start with ula: or uca:")


def steering(geom: ArrayGeometry, freq_hz: float, az_deg: float | np.ndarray) -> np.ndarray:
    """Steering vectors ``(n_elements, n_angles)`` for a plane wave from bearing ``az_deg``
    (true degrees, 0 north, clockwise): phase ``2 pi / lambda * (x sin az + y cos az)``."""
    az = np.radians(np.atleast_1d(np.asarray(az_deg, float)))
    u = np.stack([np.sin(az), np.cos(az)])
    phase = 2.0 * math.pi * freq_hz / C0 * (geom.positions() @ u)
    return np.exp(1j * phase)


# -------------------------------------------------------------------------- simulation
def synth_snapshots(
    geom: ArrayGeometry,
    freq_hz: float,
    az_deg: float | list[float],
    snr_db: float | list[float],
    n_snap: int,
    rng: np.random.Generator,
    phase_err_deg: float = 0.0,
    gain_err_db: float = 0.0,
) -> np.ndarray:
    """SIMULATION ONLY: the samples an array would see for sources at known bearings with
    per-element, per-snapshot SNR ``snr_db`` over unit-power circular Gaussian noise."""
    az = np.atleast_1d(np.asarray(az_deg, float))
    snr = np.broadcast_to(np.asarray(snr_db, float), az.shape)
    a = steering(geom, freq_hz, az)
    if phase_err_deg or gain_err_db:
        g = 10 ** (rng.normal(0.0, gain_err_db, geom.n) / 20.0)
        ph = np.radians(rng.normal(0.0, phase_err_deg, geom.n))
        a = a * (g * np.exp(1j * ph))[:, None]
    amp = 10 ** (snr / 20.0)
    src = rng.normal(size=(az.size, n_snap)) + 1j * rng.normal(size=(az.size, n_snap))
    noise = rng.normal(size=(geom.n, n_snap)) + 1j * rng.normal(size=(geom.n, n_snap))
    return (a @ (amp[:, None] * src) + noise) / math.sqrt(2)


# -------------------------------------------------------------------------- estimators
def _check(x: np.ndarray, geom: ArrayGeometry) -> np.ndarray:
    x = np.asarray(x)
    if x.ndim != 2 or x.shape[0] != geom.n:
        raise ValueError(f"snapshots must be (n_elements={geom.n}, n_snapshots); got {x.shape}")
    if not np.iscomplexobj(x):
        raise ValueError("snapshots must be complex I/Q samples, one row per element")
    if not np.isfinite(x).all():
        raise ValueError("snapshots contain non-finite samples")
    return x.astype(np.complex128, copy=False)


def covariance(x: np.ndarray) -> np.ndarray:
    return x @ x.conj().T / x.shape[1]


def grid(step_deg: float = DEFAULT_GRID_DEG) -> np.ndarray:
    return np.arange(0.0, 360.0, step_deg)


def bartlett(
    x: np.ndarray, geom: ArrayGeometry, freq_hz: float, az_grid: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """Conventional beamformer power over the grid, in dB."""
    x = _check(x, geom)
    az = grid() if az_grid is None else np.asarray(az_grid, float)
    a = steering(geom, freq_hz, az)
    p = np.real(np.einsum("ik,ij,jk->k", a.conj(), covariance(x), a)) / geom.n**2
    return az, 10 * np.log10(np.maximum(p, 1e-30))


def music(
    x: np.ndarray,
    geom: ArrayGeometry,
    freq_hz: float,
    az_grid: np.ndarray | None = None,
    n_sources: int = 1,
) -> tuple[np.ndarray, np.ndarray]:
    """MUSIC pseudo-spectrum from the noise subspace, normalised to a 0 dB peak."""
    x = _check(x, geom)
    az_g = grid() if az_grid is None else np.asarray(az_grid, float)
    _, p = music_batch(x[None, :, :], geom, freq_hz, az_g, n_sources)
    return az_g, p[0]


def music_batch(
    x: np.ndarray,
    geom: ArrayGeometry,
    freq_hz: float,
    az_grid: np.ndarray | None = None,
    n_sources: int = 1,
) -> tuple[np.ndarray, np.ndarray]:
    """MUSIC over a stack ``(m, n_elements, n_snap)``: one spectrum per row, so many signals
    in one frame cost a single vectorised call."""
    x = np.asarray(x, np.complex128)
    if x.ndim != 3 or x.shape[1] != geom.n:
        raise ValueError(f"expected (m, n_elements={geom.n}, n_snap); got {x.shape}")
    if not 1 <= n_sources < geom.n:
        raise ValueError("n_sources must be between 1 and n_elements - 1")
    az = grid() if az_grid is None else np.asarray(az_grid, float)
    r = x @ np.conj(np.transpose(x, (0, 2, 1))) / x.shape[2]
    _, v = np.linalg.eigh(r)
    noise_sub = v[:, :, : geom.n - n_sources]
    a = steering(geom, freq_hz, az)
    proj = np.conj(np.transpose(noise_sub, (0, 2, 1))) @ a
    denom = np.maximum(np.sum(np.abs(proj) ** 2, axis=1), 1e-12)
    p = 10 * np.log10(1.0 / denom)
    return az, p - p.max(axis=1, keepdims=True)


@dataclass
class DfPeak:
    az_deg: float
    score_db: float
    """Level relative to the strongest peak of the same spectrum."""
    ambiguous: bool
    """Another bearing explains the samples within ``AMBIGUITY_DB``: do not trust alone."""
    method: str
    aliases: tuple[float, ...] = field(default_factory=tuple)


def peaks(
    az: np.ndarray, p: np.ndarray, n_peaks: int, min_sep_deg: float = 5.0
) -> list[tuple[float, float]]:
    """Local maxima of a periodic spectrum, strongest first, with parabolic refinement."""
    n = p.size
    if n == 0:
        return []
    prev, nxt = np.roll(p, 1), np.roll(p, -1)
    idx = np.flatnonzero((p >= prev) & (p > nxt))
    if idx.size == 0:
        return []
    y0, y1, y2 = prev[idx], p[idx], nxt[idx]
    den = y0 - 2 * y1 + y2
    frac = np.where(den < 0, 0.5 * (y0 - y2) / np.where(den < 0, den, 1.0), 0.0)
    step = az[1] - az[0] if n > 1 else 0.0
    cand_az = (az[idx] + frac * step) % 360.0
    cand_val = y1 - 0.25 * (y0 - y2) * frac
    order = np.argsort(-cand_val)
    kept: list[tuple[float, float]] = []
    for i in order:
        a, v = float(cand_az[i]), float(cand_val[i])
        if all(abs((a - b + 180) % 360 - 180) >= min_sep_deg for b, _ in kept):
            kept.append((a, v))
        if len(kept) >= n_peaks:
            break
    return kept


def peaks_to_df(pk: list[tuple[float, float]], method: str, want: int) -> list[DfPeak]:
    if not pk:
        return []
    top = pk[0][1]
    out = []
    for i, (a, s) in enumerate(pk[:want]):
        others = tuple(float(b) for j, (b, t) in enumerate(pk) if j != i and t >= s - AMBIGUITY_DB)
        out.append(DfPeak(float(a), float(s - top), bool(others), method, others))
    return out


def estimate_aoa(
    x: np.ndarray,
    geom: ArrayGeometry,
    freq_hz: float,
    method: DfMethod = "music",
    n_sources: int = 1,
    step_deg: float = DEFAULT_GRID_DEG,
) -> list[DfPeak]:
    """Bearings from a snapshot matrix, strongest first. The first entry is the answer and
    its ``ambiguous`` flag says whether another bearing fits about as well."""
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}")
    if method == "interferometer":
        return interferometer(x, geom, freq_hz)
    az_grid = grid(step_deg)
    if method == "music":
        az, p = music(x, geom, freq_hz, az_grid, n_sources)
    else:
        az, p = bartlett(x, geom, freq_hz, az_grid)
    want = max(n_sources, 2)
    return peaks_to_df(peaks(az, p, want + 1), method, want)


def interferometer(x: np.ndarray, geom: ArrayGeometry, freq_hz: float) -> list[DfPeak]:
    """Two-element phase interferometer on the first two elements: every bearing consistent
    with the wrapped phase difference is returned, all flagged ambiguous when more than one."""
    x = _check(x, geom)
    p = geom.positions()
    d = p[1] - p[0]
    length = float(np.hypot(*d))
    if length <= 0:
        raise ValueError("the first two elements coincide")
    axis = math.degrees(math.atan2(d[0], d[1])) % 360.0
    lam = C0 / freq_hz
    dphi = float(np.angle(np.vdot(x[0], x[1])))
    rho = lam / (2 * math.pi * length)
    kmax = int(math.ceil(length / lam)) + 1
    sols: set[float] = set()
    for k in range(-kmax, kmax + 1):
        s = rho * (dphi + 2 * math.pi * k)
        if -1.0 <= s <= 1.0:
            half = math.degrees(math.acos(max(-1.0, min(1.0, s))))
            sols.add(round((axis + half) % 360.0, 3))
            sols.add(round((axis - half) % 360.0, 3))
    ordered = sorted(sols)
    return [
        DfPeak(a, 0.0, len(ordered) > 1, "interferometer", tuple(b for b in ordered if b != a))
        for a in ordered
    ]


def estimate_batch(
    x: np.ndarray,
    geom: ArrayGeometry,
    freq_hz: float,
    method: DfMethod = "music",
    step_deg: float = DEFAULT_GRID_DEG,
) -> tuple[np.ndarray, np.ndarray]:
    """Strongest bearing and ambiguity flag for each matrix of a stack ``(m, n, n_snap)``."""
    m = x.shape[0]
    est = np.full(m, np.nan)
    amb = np.ones(m, bool)
    if m == 0:
        return est, amb
    if method == "music":
        az, p = music_batch(x, geom, freq_hz, grid(step_deg))
        for i in range(m):
            pk = peaks(az, p[i], 3)
            if pk:
                est[i] = pk[0][0]
                amb[i] = len(pk) > 1 and pk[1][1] >= pk[0][1] - AMBIGUITY_DB
        return est, amb
    for i in range(m):
        pk = estimate_aoa(x[i], geom, freq_hz, method, step_deg=step_deg)
        if pk:
            est[i], amb[i] = pk[0].az_deg, pk[0].ambiguous
    return est, amb
