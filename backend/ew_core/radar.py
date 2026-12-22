"""Radar detectability: can a located radar see a target of a given cross-section here?

Two-way link budget on top of the terrain-aware one-way loss the coverage map uses:

    echo_dbm = EIRP + G_rx + 10 log10(sigma * 4 pi / lambda^2) - 2 * L_oneway
    noise_dbm = -174 + 10 log10(B) + NF
    snr_db = echo_dbm - noise_dbm + 10 log10(n_pulses)

``L_oneway`` is free-space loss plus knife-edge diffraction from the radar to the target
point, so terrain masking enters twice as it should. Everything about the radar's receiver
(antenna gain, noise figure, bandwidth, pulses integrated, required SNR) is an assumption
carried in :class:`RadarAssumptions`, echoed in the result and shown on the console, because
the ESM picture only knows the radar's EIRP, frequency and pulse width. The result is an
estimate of detectability under stated assumptions, not a measurement.
"""

from __future__ import annotations

import math

import numpy as np
from numpy.typing import NDArray

from .models import DetectabilityGrid, GridBounds, Position, RadarAssumptions
from .propagation import PropagationModel

C0 = 299_792_458.0
BOLTZMANN_DBM_HZ = -174.0


def noise_dbm(bandwidth_hz: float, noise_figure_db: float) -> float:
    return BOLTZMANN_DBM_HZ + 10 * math.log10(bandwidth_hz) + noise_figure_db


def rcs_gain_db(rcs_m2: float, freq_hz: float) -> float:
    """10 log10(sigma 4 pi / lambda^2): the target's re-radiation term of the radar equation."""
    lam = C0 / freq_hz
    return 10 * math.log10(rcs_m2 * 4 * math.pi / lam**2)


def echo_snr_db(
    propagation: PropagationModel,
    tx_lat: float,
    tx_lon: float,
    tx_alt_msl: float,
    eirp_dbm: float,
    freq_hz: float,
    lats: NDArray[np.float64],
    lons: NDArray[np.float64],
    target_alt_msl: NDArray[np.float64] | float,
    rcs_m2: float,
    a: RadarAssumptions,
) -> NDArray[np.float64]:
    """Single-pulse-integrated echo SNR (dB) at the radar for a target at each point."""
    # received_power_grid gives EIRP - L_oneway at the target; the echo pays L_oneway again.
    one_way = propagation.received_power_grid(
        tx_lat, tx_lon, tx_alt_msl, eirp_dbm, freq_hz, lats, lons, target_alt_msl
    )
    loss = eirp_dbm - one_way
    echo = eirp_dbm + a.rx_gain_dbi + rcs_gain_db(rcs_m2, freq_hz) - 2.0 * loss
    return echo - noise_dbm(a.bandwidth_hz, a.noise_figure_db) + 10 * math.log10(a.n_pulses)


def detectability_grid(
    propagation: PropagationModel,
    *,
    lat: float,
    lon: float,
    tx_alt_msl: float,
    eirp_dbm: float,
    freq_hz: float,
    rcs_m2: float,
    target_alt_m: float,
    target_alt_ref: str,
    radius_km: float,
    n: int,
    assumptions: RadarAssumptions,
    track_id: str | None = None,
) -> DetectabilityGrid:
    dlat = radius_km / 111.2
    dlon = radius_km / (111.2 * math.cos(math.radians(lat)))
    bounds = GridBounds(south=lat - dlat, west=lon - dlon, north=lat + dlat, east=lon + dlon)
    glats = np.linspace(bounds.north, bounds.south, n)
    glons = np.linspace(bounds.west, bounds.east, n)
    grid_lat, grid_lon = np.meshgrid(glats, glons, indexing="ij")
    flat_lat, flat_lon = grid_lat.ravel(), grid_lon.ravel()
    if target_alt_ref == "agl":
        alt = propagation.terrain.elevation(flat_lat, flat_lon) + target_alt_m
    else:
        alt = np.full(flat_lat.shape, target_alt_m)
    snr = echo_snr_db(
        propagation,
        lat,
        lon,
        tx_alt_msl,
        eirp_dbm,
        freq_hz,
        flat_lat,
        flat_lon,
        alt,
        rcs_m2,
        assumptions,
    ).reshape(n, n)
    margin = snr - assumptions.required_snr_db
    return DetectabilityGrid(
        track_id=track_id,
        bounds=bounds,
        n=n,
        margin_db=np.round(margin, 1).tolist(),
        detectable_fraction=float((margin >= 0).mean()),
        radar=Position(lat=lat, lon=lon, alt_m=tx_alt_msl),
        eirp_dbm=eirp_dbm,
        freq_hz=freq_hz,
        rcs_m2=rcs_m2,
        target_alt_m=target_alt_m,
        target_alt_ref=target_alt_ref,  # type: ignore[arg-type]
        assumptions=assumptions,
    )
