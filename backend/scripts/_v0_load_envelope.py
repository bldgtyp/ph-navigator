"""Envelope steps of the V0 loader: project materials, assemblies, frames and glazings, window types.

Assemblies go in as semantic commands with the bundle's own ids. Project frames
and glazings have no direct write: each distinct row is picked once onto one
temporary window type, the server mints its id, and the window types are then
replaced with those ids. The temporary type's two default rows are removed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from features.catalogs.materials.models import MEMBRANE_CATEGORY_ID
from features.project_document.envelope_models import FrameRef, GlazingRef
from scripts._v0_load_bundle import Bundle, IdMaps, remap
from scripts._v0_load_client import LoadError, Phn, body_of

MAX_COMMANDS = 200  # apply_envelope_command batch cap
TEMP_TYPE_NAME = "__v0_load_tmp__"
EVIDENCE_FIELDS = (
    "specification_status",
    "datasheet_status",
    "photo_status",
    "datasheet_not_required",
    "photo_not_required",
)
SEGMENT_PHOTO_FIELDS = ("photo_asset_ids", "photo_status", "photo_not_required")
SEGMENT_PHOTO_DEFAULTS: dict[str, Any] = {"photo_asset_ids": [], "photo_status": "needed", "photo_not_required": False}


def membrane_materials(materials: list[dict[str, Any]]) -> set[str]:
    """Project materials in the membrane category, whose pick snaps a thick layer (the server's own rule)."""
    return {m["id"] for m in materials if str(m.get("category") or "").strip().casefold() == MEMBRANE_CATEGORY_ID}


def assembly_commands(
    assembly: dict[str, Any], membranes: frozenset[str] | set[str] = frozenset()
) -> list[dict[str, Any]]:
    """Commands that rebuild one assembly with its own assembly, layer and segment ids.

    Picking a membrane material snaps its layer's thickness, so such a layer gets its
    bundle thickness back after the pick.
    """
    aid = assembly["id"]
    first_layer = assembly["layers"][0]
    first_segment = first_layer["segments"][0]
    cmds: list[dict[str, Any]] = [
        {
            "kind": "create_assembly",
            "name": assembly["name"],
            "type": assembly["type"],
            "orientation": assembly["orientation"],
            "exterior_condition": assembly["exterior_condition"],
            "thickness_mm": first_layer["thickness_mm"],
            "width_mm": first_segment["width_mm"],
            "assembly_id": aid,
            "layer_id": first_layer["id"],
            "segment_id": first_segment["id"],
        }
    ]
    previous_layer = first_layer["id"]
    for li, layer in enumerate(assembly["layers"]):
        if li > 0:
            cmds.append(
                {
                    "kind": "add_layer",
                    "assembly_id": aid,
                    "target_layer_id": previous_layer,
                    "position": "below",
                    "thickness_mm": layer["thickness_mm"],
                    "layer_id": layer["id"],
                    "segment_id": layer["segments"][0]["id"],
                }
            )
            previous_layer = layer["id"]
        previous_segment = layer["segments"][0]["id"]
        for si, seg in enumerate(layer["segments"]):
            ref = {"assembly_id": aid, "layer_id": layer["id"], "segment_id": seg["id"]}
            if si > 0:
                cmds.append(
                    {
                        "kind": "add_segment",
                        "assembly_id": aid,
                        "layer_id": layer["id"],
                        "target_segment_id": previous_segment,
                        "position": "right",
                        "width_mm": seg["width_mm"],
                        "segment_id": seg["id"],
                    }
                )
                previous_segment = seg["id"]
            cmds.append(
                {
                    "kind": "update_segment",
                    **ref,
                    "width_mm": seg["width_mm"],
                    "is_continuous_insulation": seg["is_continuous_insulation"],
                    "steel_stud_spacing_mm": seg["steel_stud_spacing_mm"],
                }
            )
            if seg.get("project_material_id"):
                cmds.append({"kind": "pick_project_material", **ref, "project_material_id": seg["project_material_id"]})
            if seg.get("use_site_notes"):
                cmds.append({"kind": "update_segment_use_site_notes", **ref, "use_site_notes": seg["use_site_notes"]})
        if any(seg.get("project_material_id") in membranes for seg in layer["segments"]):
            cmds.append(
                {
                    "kind": "update_layer_thickness",
                    "assembly_id": aid,
                    "layer_id": layer["id"],
                    "thickness_mm": layer["thickness_mm"],
                }
            )
    if assembly.get("air_barrier"):
        cmds.append({"kind": "set_assembly_air_barrier", "assembly_id": aid, "air_barrier": assembly["air_barrier"]})
    return cmds


def oversized_assemblies(assemblies: list[dict[str, Any]], membranes: set[str]) -> list[str]:
    """Assemblies needing more commands than one batch holds (checked in preflight)."""
    return [
        f"assembly {a['id']} needs {n} commands, over the {MAX_COMMANDS} cap of one batch"
        for a in assemblies
        if (n := len(assembly_commands(a, membranes))) > MAX_COMMANDS
    ]


def split_membrane_layers(assemblies: list[dict[str, Any]], membranes: set[str]) -> list[str]:
    """Layers with several segments and a membrane material: the server keeps membrane layers single-segment."""
    return [
        f"assembly {a['id']} layer {layer['id']}: a membrane material on a split layer cannot be written"
        for a in assemblies
        for layer in a["layers"]
        if len(layer["segments"]) > 1 and any(seg.get("project_material_id") in membranes for seg in layer["segments"])
    ]


def assembly_batches(assemblies: list[dict[str, Any]], membranes: set[str] | None = None) -> list[list[dict[str, Any]]]:
    """Whole assemblies packed into batches of at most ``MAX_COMMANDS`` commands.

    The spec's "one batch" holds while the commands fit the server's cap; a larger
    envelope goes in several batches, each a whole number of assemblies.
    """
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for assembly in assemblies:
        cmds = assembly_commands(assembly, membranes or set())
        if len(cmds) > MAX_COMMANDS:
            raise LoadError(f"assembly {assembly['id']} needs {len(cmds)} commands, over the {MAX_COMMANDS} cap")
        if len(current) + len(cmds) > MAX_COMMANDS:
            batches.append(current)
            current = []
        current.extend(cmds)
    if current:
        batches.append(current)
    return batches


def segment_photo_rows(assemblies: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Segment photo-evidence rows when any segment differs from the defaults (no command sets them)."""
    rows = [
        {"id": seg["id"], "use_site_notes": seg.get("use_site_notes"), **{k: seg.get(k) for k in SEGMENT_PHOTO_FIELDS}}
        for a in assemblies
        for layer in a["layers"]
        for seg in layer["segments"]
    ]
    if all(r[k] == v for r in rows for k, v in SEGMENT_PHOTO_DEFAULTS.items()):
        return None
    return rows


def pick_ref(row: dict[str, Any], model: type[FrameRef] | type[GlazingRef], maps: IdMaps) -> dict[str, Any]:
    """The pick payload: the row's catalog fields, with the target environment's catalog record id."""
    return remap({k: row[k] for k in model.model_fields if k in row}, maps)


def evidence_commands(
    rows: list[dict[str, Any]], current: dict[str, dict[str, Any]], kind: str, id_key: str, id_map: dict[str, str]
) -> list[dict[str, Any]]:
    """``update_project_frame`` / ``_glazing`` for rows whose evidence fields differ from the picked row."""
    cmds: list[dict[str, Any]] = []
    for row in rows:
        target_id = id_map[row["id"]]
        want = {k: row[k] for k in EVIDENCE_FIELDS if k in row}
        have = current.get(target_id, {})
        if any(have.get(k) != v for k, v in want.items()):
            cmds.append({"kind": kind, id_key: target_id, **want})
    return cmds


async def load_materials(phn: Phn, bundle: Bundle, maps: IdMaps) -> None:
    await phn.replace_table("project_materials", remap(bundle.document["tables"]["project_materials"], maps))


async def load_assemblies(phn: Phn, bundle: Bundle, maps: IdMaps) -> int:
    assemblies = bundle.document["tables"]["assemblies"]
    batches = assembly_batches(assemblies, membrane_materials(bundle.document["tables"]["project_materials"]))
    for batch in batches:
        await phn.envelope(batch)
    if rows := segment_photo_rows(remap(assemblies, maps)):
        await phn.replace_table("assembly_segments", rows)
    return len(batches)


async def load_apertures(phn: Phn, bundle: Bundle, maps: IdMaps, picked: Callable[[], None] | None = None) -> None:
    """Picks through one temporary window type, then window types, cleanup, evidence and filters.

    ``picked`` runs once the frame and glazing maps are complete (the loader persists them there).
    """
    tables = bundle.document["tables"]
    frames, glazings = tables["project_frames"], tables["project_glazings"]
    await phn.aperture({"kind": "createApertureType", "proposed_name": TEMP_TYPE_NAME})
    body = body_of(await phn.document())
    temp = next((a for a in body["tables"]["apertures"] if a["name"].startswith(TEMP_TYPE_NAME)), None)
    if temp is None:
        raise LoadError("the temporary window type was not created")
    element = temp["elements"][0]["id"]
    for frame in frames:
        ref = pick_ref(frame, FrameRef, maps)
        await phn.aperture(
            {"kind": "pickFrame", "aperture_type_id": temp["id"], "element_id": element, "side": "top", "frame": ref}
        )
    for glazing in glazings:
        ref = pick_ref(glazing, GlazingRef, maps)
        await phn.aperture(
            {"kind": "pickGlazing", "aperture_type_id": temp["id"], "element_id": element, "glazing": ref}
        )
    body = body_of(await phn.document())
    maps.frames.update(minted_ids(frames, body["tables"]["project_frames"], maps))
    maps.glazings.update(minted_ids(glazings, body["tables"]["project_glazings"], maps))
    if picked:
        picked()

    await phn.replace_table("apertures", remap(tables["apertures"], maps))
    body = body_of(await phn.document())
    keep_frames, keep_glazings = set(maps.frames.values()), set(maps.glazings.values())
    cleanup = [
        {"kind": "remove_project_frame", "project_frame_id": f["id"]}
        for f in body["tables"]["project_frames"]
        if f["id"] not in keep_frames
    ] + [
        {"kind": "remove_project_glazing", "project_glazing_id": g["id"]}
        for g in body["tables"]["project_glazings"]
        if g["id"] not in keep_glazings
    ]
    cleanup += evidence_commands(
        frames,
        {f["id"]: f for f in body["tables"]["project_frames"]},
        "update_project_frame",
        "project_frame_id",
        maps.frames,
    )
    cleanup += evidence_commands(
        glazings,
        {g["id"]: g for g in body["tables"]["project_glazings"]},
        "update_project_glazing",
        "project_glazing_id",
        maps.glazings,
    )
    if cleanup:
        await phn.envelope(cleanup)
    if tables.get("manufacturer_filters") is not None:  # null keeps the target's initial null
        await phn.aperture({"kind": "setManufacturerFilters", **tables["manufacturer_filters"]})


def minted_ids(rows: list[dict[str, Any]], current: list[dict[str, Any]], maps: IdMaps) -> dict[str, str]:
    """Bundle symbolic id -> the id the pick minted, matched by target catalog record id."""
    by_catalog = {
        record: r["id"] for r in current if (record := (r.get("catalog_origin") or {}).get("catalog_record_id"))
    }
    out: dict[str, str] = {}
    for row in rows:
        catalog_id = maps.catalog.get(row["catalog_origin"]["catalog_record_id"])
        if not catalog_id or catalog_id not in by_catalog:
            raise LoadError(f"pick of {row['name']!r} left no project row")
        out[row["id"]] = by_catalog[catalog_id]
    return out


__all__ = [
    "assembly_batches",
    "assembly_commands",
    "evidence_commands",
    "load_apertures",
    "load_assemblies",
    "load_materials",
    "membrane_materials",
    "minted_ids",
    "oversized_assemblies",
    "pick_ref",
    "segment_photo_rows",
    "split_membrane_layers",
]
