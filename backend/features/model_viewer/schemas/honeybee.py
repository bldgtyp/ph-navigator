"""Pydantic mirrors of honeybee Face / Aperture / Shade objects."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from features.model_viewer.schemas.honeybee_energy import (
    ApertureEnergyPropertiesSchema,
    FaceEnergyPropertiesSchema,
)
from features.model_viewer.schemas.ladybug_geometry import Face3DSchema


class BoundaryConditionSchema(BaseModel):
    """honeybee.boundarycondition — Outdoors | Ground | Adiabatic | Surface."""

    type: str


class FacePropertiesSchema(BaseModel):
    """`face.properties` extension bag (energy only on this wire)."""

    energy: FaceEnergyPropertiesSchema


class AperturePhPropertiesSchema(BaseModel):
    """Nullable PH shading inputs copied from the source HBJSON."""

    summer_shading_factor: float | None = None
    winter_shading_factor: float | None = None


class AperturePropertiesSchema(BaseModel):
    """Model Viewer subset of the Aperture extension bag."""

    energy: ApertureEnergyPropertiesSchema
    ph: AperturePhPropertiesSchema | None = None


class ApertureSchema(BaseModel):
    """honeybee.aperture.Aperture, with mesh/area patched by extraction."""

    identifier: str
    display_name: str
    geometry: Face3DSchema
    face_type: str = "Aperture"
    boundary_condition: BoundaryConditionSchema
    properties: AperturePropertiesSchema


class FaceSchema(BaseModel):
    """honeybee.face.Face with punched, triangulated mesh + construction."""

    type: str
    identifier: str
    face_type: str
    display_name: str
    geometry: Face3DSchema
    boundary_condition: BoundaryConditionSchema
    apertures: list[ApertureSchema] = []
    properties: FacePropertiesSchema


class ShadeSchema(BaseModel):
    """honeybee.shade.Shade; after merging, `geometry.mesh` holds the
    group's single joined Mesh3D (US-VIEW-7 crit. 5)."""

    type: str
    identifier: str
    user_data: dict[Any, Any] | None = None
    display_name: str
    # Honeybee's Shade.to_dict() omits the key when false (overhangs, fins,
    # reveals) and from_dict() reads a missing key as false; match it (#143).
    is_detached: bool = False
    geometry: Face3DSchema


class ShadeGroupSchema(BaseModel):
    """One display_name group of shades, merged server-side to one mesh."""

    shades: list[ShadeSchema] = []
