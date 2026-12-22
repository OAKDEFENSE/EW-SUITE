"""Scenario files: JSON order-of-battle documents the engine can load.

A scenario document describes the ownship route, the emitters (red and neutral), the blue
network and the receiver noise floor. It is the same information `simulation.build_scenarios`
builds in Python, so the built-in scenarios export to this format and anything in this
format loads beside them. Documents are validated here; the simulation never sees raw JSON.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from .models import BlueNetwork, EmitterClass
from .simulation import KT, Route, Scenario, SimEmitter

FORMAT = "ew-scenario"
VERSION = 1


class ScenarioError(ValueError):
    pass


class RouteDoc(BaseModel):
    waypoints: list[tuple[float, float]] = Field(min_length=2, description="[lat, lon] pairs")
    speed_kt: float = Field(gt=0)
    alt_m: float = Field(ge=0, description="Ownship altitude, MSL")

    @model_validator(mode="after")
    def _check(self) -> RouteDoc:
        for lat, lon in self.waypoints:
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError(f"waypoint out of range: {lat}, {lon}")
        return self


class EmitterDoc(BaseModel):
    id: str = Field(min_length=1)
    name: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    freq_hz: float = Field(gt=0)
    bandwidth_hz: float = Field(gt=0)
    eirp_dbm: float
    pulsed: bool = False
    pri_us: float = Field(default=0.0, ge=0)
    pw_us: float = Field(default=0.0, ge=0)
    scan_period_s: float = Field(default=0.0, ge=0, description="0 = no scan")
    beamwidth_deg: float = Field(default=2.0, gt=0, le=360)
    sidelobe_db: float = Field(default=-25.0, le=0)
    duty_cycle: float = Field(default=1.0, gt=0, le=1)
    burst_period_s: float = Field(default=10.0, gt=0)
    speed_mps: float = Field(default=0.0, ge=0)
    heading_deg: float = Field(default=0.0, ge=0, lt=360)
    alt_m: float = Field(default=10.0, ge=0, description="Antenna height above ground")
    start_time_s: float = Field(default=0.0, ge=0, description="Silent until this time")
    truth_class: EmitterClass | None = Field(
        default=None, description="Expected classification, used only by evaluation"
    )

    @model_validator(mode="after")
    def _check(self) -> EmitterDoc:
        if self.pulsed and (self.pri_us <= 0 or self.pw_us <= 0):
            raise ValueError(f"emitter {self.id}: pulsed emitters need pri_us and pw_us > 0")
        if self.pulsed and self.pw_us >= self.pri_us:
            raise ValueError(f"emitter {self.id}: pulse width must be shorter than the PRI")
        return self


class ScenarioDoc(BaseModel):
    format: Literal["ew-scenario"] = FORMAT
    version: Literal[1] = VERSION
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", description="Catalogue key")
    title: str
    description: str = ""
    noise_floor_dbm: float = -100.0
    route: RouteDoc
    emitters: list[EmitterDoc] = Field(default_factory=list)
    blue_network: BlueNetwork = Field(default_factory=BlueNetwork)

    @model_validator(mode="after")
    def _check(self) -> ScenarioDoc:
        ids = [e.id for e in self.emitters]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate emitter ids")
        return self


def parse_scenario(data: Any) -> ScenarioDoc:
    try:
        return ScenarioDoc.model_validate(data)
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"]) or "document"
            lines.append(f"{loc}: {err['msg']}")
        raise ScenarioError("; ".join(lines)) from exc


def load_scenario_file(path: str | Path) -> ScenarioDoc:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScenarioError(f"{p}: {exc}") from exc
    return parse_scenario(data)


def load_scenario_dir(directory: str | Path) -> list[ScenarioDoc]:
    d = Path(directory)
    if not d.is_dir():
        return []
    return [load_scenario_file(p) for p in sorted(d.glob("*.json"))]


def scenario_from_doc(doc: ScenarioDoc) -> Scenario:
    """A fresh simulation scenario (route and emitters at their starting state)."""
    emitters = [
        SimEmitter(**e.model_dump(exclude={"truth_class"}), truth_class=e.truth_class)
        for e in doc.emitters
    ]
    return Scenario(
        name=doc.name,
        title=doc.title,
        description=doc.description,
        route=Route(
            waypoints=[(float(a), float(b)) for a, b in doc.route.waypoints],
            speed_mps=doc.route.speed_kt * KT,
            alt_m=doc.route.alt_m,
        ),
        emitters=emitters,
        noise_floor_dbm=doc.noise_floor_dbm,
        blue_network=doc.blue_network.model_copy(deep=True),
    )


def scenario_to_doc(sc: Scenario) -> ScenarioDoc:
    return ScenarioDoc(
        name=sc.name,
        title=sc.title,
        description=sc.description,
        noise_floor_dbm=sc.noise_floor_dbm,
        route=RouteDoc(
            waypoints=[(lat, lon) for lat, lon in sc.route.waypoints],
            speed_kt=sc.route.speed_mps / KT,
            alt_m=sc.route.alt_m,
        ),
        emitters=[
            EmitterDoc(
                id=e.id,
                name=e.name,
                lat=e.lat,
                lon=e.lon,
                freq_hz=e.freq_hz,
                bandwidth_hz=e.bandwidth_hz,
                eirp_dbm=e.eirp_dbm,
                pulsed=e.pulsed,
                pri_us=e.pri_us,
                pw_us=e.pw_us,
                scan_period_s=e.scan_period_s,
                beamwidth_deg=e.beamwidth_deg,
                sidelobe_db=e.sidelobe_db,
                duty_cycle=e.duty_cycle,
                burst_period_s=e.burst_period_s,
                speed_mps=e.speed_mps,
                heading_deg=e.heading_deg,
                alt_m=e.alt_m,
                start_time_s=e.start_time_s,
                truth_class=e.truth_class,
            )
            for e in sc.emitters
        ],
        blue_network=sc.blue_network.model_copy(deep=True),
    )


def dump_scenario(doc: ScenarioDoc) -> str:
    return json.dumps(doc.model_dump(mode="json"), indent=2) + "\n"


def scenario_schema() -> dict[str, Any]:
    schema = ScenarioDoc.model_json_schema()
    schema["title"] = "EW Suite scenario"
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return schema
