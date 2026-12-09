"""File upload step of the V0 loader: intent, PUT to the signed URL, completion.

Batches of at most 50 run intent -> PUT -> complete before the next batch, so
no signed URL waits out its ten-minute life. A same-hash file already in the
project is reused only when its upload finished: the server hands back a
pending or failed row with no URL (server defect, phase 3 spec section 5.3),
and the same bytes cannot be uploaded to that project while the row exists, so
the load stops naming the file. Signed URLs are never logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from scripts._v0_load_bundle import AssetEntry
from scripts._v0_load_client import LoadError, Phn

BATCH = 50
PutBytes = Callable[[str, bytes, str], Awaitable[int]]


def intent_item(asset: AssetEntry) -> dict[str, Any]:
    return {
        "asset_kind": asset.asset_kind,
        "original_filename": asset.original_filename,
        "content_type": asset.mime_type,
        "size_bytes": asset.size,
        "content_hash_sha256": asset.sha256,
    }


def _error(item: dict[str, Any]) -> str:
    err = item.get("error") or {}
    return f"{err.get('code', '?')}: {err.get('message', '')}"


async def upload_files(phn: Phn, plan: list[AssetEntry], put: PutBytes) -> tuple[dict[str, str], int]:
    """Upload every planned file. Returns (symbolic id -> asset id, number reused by content hash)."""
    asset_ids: dict[str, str] = {}
    reused = 0
    for start in range(0, len(plan), BATCH):
        batch = plan[start : start + BATCH]
        res = await phn.call(
            "create_asset_upload_intents",
            {"project_id": phn.project_id, "items": [intent_item(a) for a in batch]},
        )
        problems: list[str] = []
        to_complete: list[tuple[AssetEntry, str]] = []
        for item in res["items"]:
            asset = batch[item["index"]]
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
            status = await put(item["upload_url"], asset.path.read_bytes(), asset.mime_type)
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


__all__ = ["BATCH", "PutBytes", "intent_item", "upload_files"]
