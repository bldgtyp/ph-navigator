"""File upload step of the V0 loader: intent, PUT to the signed URL, completion.

Each file's intent is requested right before its PUT, so a signed URL is
never minted ahead of a slow upload; completion runs per batch of at most
50 files and ``BATCH_BYTES``.
The bytes sent are the bytes hashed: each file is read once and checked
against the manifest right before its PUT. A same-hash file already in the
project is reused only when its upload finished: the server hands back a
pending or failed row with no URL (server defect, phase 3 spec section 5.3),
and the same bytes cannot be uploaded to that project while the row exists, so
the load stops naming the file. Signed URLs are never logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from scripts._v0_load_bundle import AssetEntry, file_matches
from scripts._v0_load_client import LoadError, Phn, redact

BATCH = 50
BATCH_BYTES = 100 * 1024 * 1024  # a batch's PUTs should finish well inside the URLs' ten minutes
PutBytes = Callable[[str, bytes, str], Awaitable[int]]


def intent_item(asset: AssetEntry) -> dict[str, Any]:
    return {
        "asset_kind": asset.asset_kind,
        "original_filename": asset.original_filename,
        "content_type": asset.mime_type,
        "size_bytes": asset.size,
        "content_hash_sha256": asset.sha256,
    }


def batches(plan: list[AssetEntry]) -> list[list[AssetEntry]]:
    """Consecutive batches of at most ``BATCH`` files and ``BATCH_BYTES`` (a larger file goes alone)."""
    out: list[list[AssetEntry]] = []
    current: list[AssetEntry] = []
    size = 0
    for asset in plan:
        if current and (len(current) == BATCH or size + asset.size > BATCH_BYTES):
            out.append(current)
            current, size = [], 0
        current.append(asset)
        size += asset.size
    if current:
        out.append(current)
    return out


def _error(item: dict[str, Any]) -> str:
    err = item.get("error") or {}
    return redact(f"{err.get('code', '?')}: {err.get('message', '')}")


async def upload_files(phn: Phn, plan: list[AssetEntry], put: PutBytes) -> tuple[dict[str, str], int]:
    """Upload every planned file. Returns (symbolic id -> asset id, number reused by content hash)."""
    asset_ids: dict[str, str] = {}
    reused = 0
    for batch in batches(plan):
        problems: list[str] = []
        to_complete: list[tuple[AssetEntry, str]] = []
        for asset in batch:
            res = await phn.call(
                "create_asset_upload_intents", {"project_id": phn.project_id, "items": [intent_item(asset)]}
            )
            item = res["items"][0]
            if not item["ok"]:
                problems.append(f"{asset.symbolic_id} intent refused: {_error(item)}")
                continue
            row = item["asset"]
            if item.get("duplicate_of"):
                if row.get("upload_status") == "uploaded":
                    asset_ids[asset.symbolic_id] = row["id"]
                    reused += 1
                else:
                    problems.append(
                        f"{asset.symbolic_id} ({asset.original_filename}) matches asset {row['id']} whose upload is "
                        f"{row.get('upload_status')!r}; the server cannot take these bytes again in this project "
                        "(known defect). Remove that asset row or load into a new project."
                    )
                continue
            data = asset.path.read_bytes()
            if not file_matches(asset, data):
                problems.append(f"{asset.symbolic_id} changed on disk after preflight; not uploaded")
                continue
            status = await put(item["upload_url"], data, asset.mime_type)
            if status not in (200, 204):
                problems.append(f"{asset.symbolic_id} upload PUT returned HTTP {status}")
                continue
            to_complete.append((asset, row["id"]))
        if to_complete:
            done = await phn.call(
                "complete_asset_uploads",
                {"project_id": phn.project_id, "asset_ids": [aid for _, aid in to_complete]},
            )
            for item in done["items"]:
                asset, aid = to_complete[item["index"]]
                if item["ok"]:
                    asset_ids[asset.symbolic_id] = aid
                else:
                    problems.append(f"{asset.symbolic_id} completion refused: {_error(item)}")
        if problems:
            raise LoadError("file upload failed:\n  " + "\n  ".join(problems))
    return asset_ids, reused


__all__ = ["BATCH", "BATCH_BYTES", "PutBytes", "batches", "intent_item", "upload_files"]
