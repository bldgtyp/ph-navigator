"""Field and option rules shared by the three catalog import pipelines.

The importer is forgiving: it converts what it can, blanks what it cannot, and
reports both in the preview. Anything the commit would refuse has to be caught
here, because the commit uses up the preview token.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping
from typing import Final

from starlette import status

from features.project_document.custom_fields import normalize_display_name
from features.shared.errors import api_error

# Reason codes shown in the preview report.
WARN_UNKNOWN_FIELD: Final[str] = "unknown_field"
WARN_BAD_NUMBER: Final[str] = "bad_number"
WARN_NUMBER_AS_TEXT: Final[str] = "number_as_text"
WARN_BAD_TEXT: Final[str] = "bad_text"
WARN_FIELD_TOO_LONG: Final[str] = "field_too_long"
ERR_DUPLICATE_ID: Final[str] = "duplicate_id"

# `SingleSelectOption.label`'s limit. A single-select value becomes an option on
# commit, so a longer one would abort the whole batch.
OPTION_LABEL_MAX_LENGTH: Final[int] = 120

# Enough to show what changed without repeating a whole file back.
_MAX_STALE_VALUES_REPORTED: Final[int] = 20


def unknown_field_warning(key: str) -> str:
    """Name an unknown key, escaping characters the JSON response cannot carry."""
    return f"{WARN_UNKNOWN_FIELD}:{key.encode('utf-8', 'backslashreplace').decode('utf-8')}"


def coerce_number(
    value: object,
    warnings: list[str],
    *,
    allow_negative: bool,
    minimum: float | None = None,
) -> float | None:
    if value is None:
        return None
    # bool is a subclass of int; without this True/False would sneak in as 1.0/0.0.
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        warnings.append(WARN_BAD_NUMBER)
        return None
    if isinstance(value, str):
        value = value.strip()  # float() refuses some characters that strip() removes.
        if not value:
            return None
    try:
        numeric = float(value)
    except (ValueError, OverflowError):
        warnings.append(WARN_BAD_NUMBER)
        return None
    if (
        not math.isfinite(numeric)
        or (not allow_negative and numeric < 0)
        or (minimum is not None and numeric < minimum)
    ):
        warnings.append(WARN_BAD_NUMBER)
        return None
    return numeric


def coerce_text(value: object, warnings: list[str], *, field_name: str, max_length: int) -> str | None:
    """Trimmed text, or None if empty or unusable. A number is kept as text, with a warning."""
    if value is None:
        return None
    text = _as_storable_text(value)
    if text is None:
        warnings.append(f"{WARN_BAD_TEXT}:{field_name}")
        return None
    stripped = text.strip()
    if not stripped:
        return None
    if len(stripped) > max_length:
        warnings.append(f"{WARN_FIELD_TOO_LONG}:{field_name}")
        return None
    if not isinstance(value, str):
        warnings.append(f"{WARN_NUMBER_AS_TEXT}:{field_name}")
    return stripped


def _as_storable_text(value: object) -> str | None:
    """The value as text PostgreSQL can store: no NUL, no lone surrogate."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        text = str(value)  # Python refuses integers of thousands of digits.
        text.encode("utf-8")
    except ValueError:
        return None
    return None if "\x00" in text else text


class OptionSpellings:
    """The spelling each single-select value takes while one file is previewed.

    The option store treats labels that differ only in case as one option, so a
    row must carry the option's own spelling or no later edit will accept it.
    """

    def __init__(self, known_options: Mapping[str, Iterable[str]]) -> None:
        self._known = {
            field_key: {normalize_display_name(label): label for label in labels}
            for field_key, labels in known_options.items()
        }
        self._new: dict[str, dict[str, str]] = {}

    def adopt(self, row: dict[str, object], field_keys: Iterable[str]) -> list[str]:
        """Give an accepted row the option spellings; return its fields that hold a new option.

        A value new to the store takes the first spelling the file used for it.
        """
        new_fields: list[str] = []
        for field_key in field_keys:
            value = row.get(field_key)
            if not isinstance(value, str) or not value:
                continue
            key = normalize_display_name(value)
            known = self._known.get(field_key, {}).get(key)
            if known is None:
                known = self._new.setdefault(field_key, {}).setdefault(key, value)
                new_fields.append(field_key)
            row[field_key] = known
        return new_fields

    @property
    def new_options(self) -> dict[str, list[str]]:
        """field_key -> labels this file introduces, for the commit to add."""
        return {field_key: list(labels.values()) for field_key, labels in self._new.items()}


def require_current_options(
    rows: Iterable[Mapping[str, object]],
    current_options: Mapping[str, Collection[str]],
    field_keys: Collection[str],
) -> None:
    """Refuse a commit whose rows hold a label that is no longer exactly an option.

    Call under the option-edit lock, after the file's own new options are added.
    A label can drift after the preview: renamed, removed, or added by someone
    else with other capitals. The rows are not adjusted here, because the user
    approved what the preview showed.
    """
    stale = {
        (field_key, value): None  # A dict keeps first-seen order.
        for row in rows
        for field_key in field_keys
        if isinstance(value := row.get(field_key), str) and value and value not in current_options.get(field_key, ())
    }
    if not stale:
        return
    raise api_error(
        status.HTTP_410_GONE,
        "catalog_import_preview_stale",
        "An option this import uses changed after the preview; please preview the import again.",
        {
            "stale": [
                {"field": field_key, "value": value} for field_key, value in list(stale)[:_MAX_STALE_VALUES_REPORTED]
            ]
        },
    )
