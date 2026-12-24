"""Deterministic target ids for the V0 migration transform.

Every id is a pure function of a source id, so a rerun over the same snapshot
produces byte-identical bundles. Nothing here is random or time based.

Two id kinds cannot be final at transform time because the server mints them:
project frames/glazings (minted inside aperture picks) and assets (minted by
upload-intent). Those get ``*_sym_*`` symbolic ids that the loader remaps.
"""

from __future__ import annotations

import hashlib
import re

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_SAFE = re.compile(r"[^A-Za-z0-9_-]")


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()


def safe_token(source_id: str) -> str:
    """Restrict a source id to the target id alphabet ``[A-Za-z0-9_-]``."""
    return _SAFE.sub("-", source_id)


def row_id(prefix: str, source_id: str) -> str:
    """``<prefix>_<source id>``, the readable form used for every free-form row id."""
    return f"{prefix}_{safe_token(source_id)}"


def ulid_suffix(source_id: str) -> str:
    """26 Crockford base-32 characters derived from a hash of the source id.

    Heat-pump row ids must match ``<prefix>_[0-9A-HJKMNP-TV-Z]{26}``; a hash
    keeps them deterministic while satisfying the ULID shape.
    """
    value = int.from_bytes(_digest(f"ulid:{source_id}")[:17], "big")
    chars: list[str] = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def ulid_row_id(prefix: str, source_id: str) -> str:
    return f"{prefix}_{ulid_suffix(source_id)}"


def custom_field_key(airtable_field_id: str) -> str:
    return f"cf_{safe_token(airtable_field_id)}"


def option_id(source_choice_id: str) -> str:
    return f"opt_{safe_token(source_choice_id)}"


def symbolic_asset_id(sha256: str) -> str:
    """Placeholder asset id; the loader swaps it for the server ``asset_*`` id."""
    return f"asset_sym_{sha256[:12]}"


def symbolic_frame_id(v0_frame_type_id: str) -> str:
    return f"pfrm_sym_{safe_token(v0_frame_type_id)}"


def symbolic_glazing_id(v0_glazing_type_id: str) -> str:
    return f"pglz_sym_{safe_token(v0_glazing_type_id)}"
