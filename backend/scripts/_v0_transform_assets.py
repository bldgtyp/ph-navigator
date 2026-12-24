"""Asset manifest for the migration bundle.

Assets have no real id until the loader uploads them (upload-intent mints
``asset_*`` and dedupes per project by sha256). The document therefore carries
``asset_sym_<sha12>`` placeholders in its ``*_asset_ids`` slots, and this
manifest lists one entry per distinct file with every source link, so the
loader can upload once and substitute everywhere.

Slot fitness (content type, size, count) is read from the target's own
attachment registry, not restated here.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from features.assets.registry import ATTACHMENT_FIELDS, AttachmentFieldConfig
from scripts._v0_transform_ids import symbolic_asset_id
from scripts._v0_transform_snapshot import SnapshotFile

_MB = 1024 * 1024


class AssetLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    source_table: str
    source_row: str
    source_field: str
    target_table: str | None = None
    target_row: str | None = None
    target_field: str | None = None
    outcome: str


class AssetEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbolic_id: str
    sha256: str
    size: int
    mime_type: str | None
    original_filename: str
    snapshot_path: str
    asset_kind: str
    other_copies: list[str] = Field(default_factory=list)
    links: list[AssetLink] = Field(default_factory=list)


def slot_config(asset_table_key: str, field_key: str) -> AttachmentFieldConfig | None:
    return next(
        (f for f in ATTACHMENT_FIELDS if f.table_key == asset_table_key and f.field_key == field_key),
        None,
    )


def slot_refusal(config: AttachmentFieldConfig, file: SnapshotFile, current_count: int) -> str | None:
    """Why the target would refuse this file in this slot, or ``None`` if it fits."""
    extension = "." + file.original_filename.rsplit(".", 1)[-1].lower() if "." in file.original_filename else ""
    if file.mime_type not in config.allowed_content_types and extension not in config.allowed_extensions:
        return f"content type {file.mime_type} not allowed in {config.key}"
    if file.size > config.max_file_size_mb * _MB:
        return f"{file.size} bytes exceeds the {config.max_file_size_mb} MB slot limit"
    if current_count >= config.max_count:
        return f"slot already holds its maximum of {config.max_count}"
    return None


class AssetCollector:
    """Dedupes files by sha256 and records every source → target link."""

    def __init__(self) -> None:
        self.entries: dict[str, AssetEntry] = {}

    def register(self, file: SnapshotFile, link: AssetLink, asset_kind: str) -> str:
        entry = self.entries.get(file.sha256)
        if entry is None:
            entry = AssetEntry(
                symbolic_id=symbolic_asset_id(file.sha256),
                sha256=file.sha256,
                size=file.size,
                mime_type=file.mime_type,
                original_filename=file.original_filename,
                snapshot_path=file.path,
                asset_kind=asset_kind,
            )
            self.entries[file.sha256] = entry
        elif file.path != entry.snapshot_path and file.path not in entry.other_copies:
            entry.other_copies.append(file.path)
        if entry.asset_kind == "other" and asset_kind != "other":
            entry.asset_kind = asset_kind
        entry.links.append(link)
        return entry.symbolic_id

    def attach(
        self,
        file: SnapshotFile,
        link: AssetLink,
        *,
        asset_table_key: str,
        field_key: str,
        slot: list[str],
    ) -> str | None:
        """Register the file and append its symbolic id to ``slot`` when the target slot accepts it.

        Returns the refusal reason, or ``None`` when attached (or already in the slot).
        """
        config = slot_config(asset_table_key, field_key)
        if config is None:
            self.register(file, link.model_copy(update={"outcome": "no slot: not an attachment slot"}), "other")
            return "not an attachment slot in the target"
        kind = sorted(config.asset_kinds)[0]
        if symbolic_asset_id(file.sha256) in slot:
            self.register(file, link.model_copy(update={"outcome": "attached (same file already in slot)"}), kind)
            return None
        refusal = slot_refusal(config, file, len(slot))
        if refusal is not None:
            self.register(file, link.model_copy(update={"outcome": f"no slot: {refusal}"}), "other")
            return refusal
        slot.append(self.register(file, link.model_copy(update={"outcome": "attached"}), kind))
        return None

    def manifest(self) -> list[AssetEntry]:
        out = sorted(self.entries.values(), key=lambda e: e.sha256)
        for entry in out:
            entry.links.sort(key=lambda link: (link.source_table, link.source_row, link.source_field, link.outcome))
            entry.other_copies.sort()
        return out
