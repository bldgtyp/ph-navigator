"""Row rules shared by the three catalog imports (#181).

Each case previews a file and, where the consequence only shows later, commits
it: a problem must be reported in the preview, not discovered by the commit.
Bodies are sent as ASCII JSON so escapes such as a lone surrogate reach the server.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient

from features.catalogs.frame_types.import_export import file_format as frame_format
from features.catalogs.frame_types.import_export import tokens as frame_tokens
from features.catalogs.glazing_types.import_export import file_format as glazing_format
from features.catalogs.glazing_types.import_export import tokens as glazing_tokens
from features.catalogs.materials.import_export import file_format as material_format
from features.catalogs.materials.import_export import tokens as material_tokens
from tests.test_mcp import ORIGIN, clean_mcp_tables, signed_in_client
from tests.test_mcp_catalog_import import clean_catalogs

__all__ = ["clean_catalogs", "clean_mcp_tables"]

FORMATS = {"frame-types": frame_format, "glazing-types": glazing_format, "materials": material_format}
STORES = [frame_tokens, glazing_tokens, material_tokens]
GOOD_ROWS: dict[str, dict[str, Any]] = {
    "frame-types": {"manufacturer": "Synthetic Co", "brand": "S1", "location": "Head", "u_value_w_m2k": 1.1},
    "glazing-types": {"manufacturer": "Synthetic Co", "brand": "G1", "u_value_w_m2k": 0.6},
    "materials": {"name": "Synthetic Board", "category": "insulation", "conductivity_w_mk": 0.04},
}
EVERY_CATALOG = pytest.mark.parametrize("catalog", list(GOOD_ROWS))
OPTION_CATALOGS = pytest.mark.parametrize("catalog", ["frame-types", "glazing-types"])


@pytest.fixture()
def client(clean_catalogs: None) -> Iterator[TestClient]:
    yield signed_in_client()


def _row(catalog: str, **overrides: Any) -> dict[str, Any]:
    return {**GOOD_ROWS[catalog], **overrides}


def _preview(client: TestClient, catalog: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    file_format = FORMATS[catalog]
    body = {"kind": file_format.FILE_KIND, "schema_version": file_format.CURRENT_SCHEMA_VERSION, "rows": rows}
    response = client.post(
        f"/api/v1/catalogs/{catalog}/import/preview", headers={"Origin": ORIGIN}, content=json.dumps(body)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _commit(client: TestClient, catalog: str, preview: dict[str, Any]) -> list[dict[str, Any]]:
    """Commit a preview; return every active row, in the order the file listed them."""
    response = client.post(
        f"/api/v1/catalogs/{catalog}/import/commit", headers={"Origin": ORIGIN}, json={"token": preview["token"]}
    )
    assert response.status_code == 200, response.text
    items = {item["id"]: item for item in client.get(f"/api/v1/catalogs/{catalog}").json()["items"]}
    return [items[record_id] for record_id in response.json()["inserted_ids"]]


def _reasons(entries: list[dict[str, Any]]) -> dict[str, list[int]]:
    return {entry["reason"]: entry["row_indices"] for entry in entries if not entry["reason"].startswith("new_option:")}


def _options(client: TestClient, catalog: str, field_key: str) -> list[str]:
    body = client.get(f"/api/v1/catalogs/{catalog}/options").json()
    return [option["label"] for option in body["fields"][field_key]]


@EVERY_CATALOG
def test_number_in_a_text_field_is_kept_as_text_with_a_warning(client: TestClient, catalog: str) -> None:
    preview = _preview(client, catalog, [_row(catalog, comments=78), _row(catalog, comments=7.5)])

    assert _reasons(preview["warnings"]) == {"number_as_text:comments": [0, 1]}
    assert [row["comments"] for row in _commit(client, catalog, preview)] == ["78", "7.5"]


def test_number_in_a_name_part_reaches_the_name(client: TestClient) -> None:
    frame = _commit(client, "frame-types", _preview(client, "frame-types", [_row("frame-types", suffix=78)]))
    material = _commit(client, "materials", _preview(client, "materials", [_row("materials", name=475)]))

    assert frame[0]["name"] == "Synthetic Co | S1 | Head | 78"
    assert material[0]["name"] == "475"


@EVERY_CATALOG
@pytest.mark.parametrize("value", [True, ["a"], {"a": 1}, float("nan"), "a\x00b", "\ud800"])
def test_unusable_text_is_blanked_with_a_warning(client: TestClient, catalog: str, value: object) -> None:
    preview = _preview(client, catalog, [_row(catalog, comments=value)])

    assert _reasons(preview["warnings"]) == {"bad_text:comments": [0]}
    assert _commit(client, catalog, preview)[0]["comments"] is None


def test_unusable_material_name_errors_the_row(client: TestClient) -> None:
    preview = _preview(client, "materials", [_row("materials", name="a\x00b"), _row("materials")])

    assert _reasons(preview["errors"]) == {"missing_name": [0]}
    assert _reasons(preview["warnings"]) == {"bad_text:name": [0]}
    assert len(_commit(client, "materials", preview)) == 1


@EVERY_CATALOG
def test_unknown_field_name_that_is_not_valid_text_is_reported_escaped(client: TestClient, catalog: str) -> None:
    preview = _preview(client, catalog, [{**_row(catalog), "\ud800": 1}])

    assert _reasons(preview["warnings"]) == {"unknown_field:\\ud800": [0]}


@pytest.mark.parametrize(
    ("catalog", "field_key"),
    [("frame-types", "width_mm"), ("glazing-types", "u_value_w_m2k"), ("materials", "density_kg_m3")],
)
def test_integer_too_large_for_a_float_only_blanks_its_field(client: TestClient, catalog: str, field_key: str) -> None:
    preview = _preview(client, catalog, [_row(catalog, **{field_key: 10**400}), _row(catalog)])

    assert _reasons(preview["warnings"]) == {"bad_number": [0]}
    assert _commit(client, catalog, preview)[0][field_key] is None


def test_number_with_surrounding_separators_still_parses(client: TestClient) -> None:
    preview = _preview(client, "materials", [_row("materials", density_kg_m3=" 32.5\x1f")])

    assert preview["warnings"] == []
    assert _commit(client, "materials", preview)[0]["density_kg_m3"] == 32.5


@OPTION_CATALOGS
def test_option_in_another_case_takes_the_option_spelling(client: TestClient, catalog: str) -> None:
    _commit(client, catalog, _preview(client, catalog, [_row(catalog)]))
    before = _options(client, catalog, "manufacturer")

    preview = _preview(client, catalog, [_row(catalog, manufacturer="SYNTHETIC co")])
    (stored,) = _commit(client, catalog, preview)

    assert preview["counts"]["warnings"] == 0
    assert stored["manufacturer"] == "Synthetic Co"
    assert stored["name"].startswith("Synthetic Co | ")
    assert preview["rows_preview"][0]["name"] == stored["name"]
    assert _options(client, catalog, "manufacturer") == before
    # The stored value is one the editor accepts.
    edited = client.patch(
        f"/api/v1/catalogs/{catalog}/{stored['id']}",
        headers={"Origin": ORIGIN},
        json={"manufacturer": stored["manufacturer"], "comments": "edited"},
    )
    assert edited.status_code == 200, edited.text


@OPTION_CATALOGS
def test_option_match_uses_the_option_editors_rule(client: TestClient, catalog: str) -> None:
    """The editor treats these as one label, so importing both would block later option edits."""
    preview = _preview(client, catalog, [_row(catalog, manufacturer=name) for name in ("Stra\u00dfe", "STRASSE")])

    assert [row["manufacturer"] for row in _commit(client, catalog, preview)] == ["Stra\u00dfe"] * 2


@OPTION_CATALOGS
def test_two_spellings_of_one_new_option_share_the_first_accepted_one(client: TestClient, catalog: str) -> None:
    rows = [
        # Rejected, so its spelling must not win.
        _row(catalog, id="not-an-id", manufacturer="NEW CO"),
        _row(catalog, manufacturer="New Co"),
        _row(catalog, manufacturer="new co"),
    ]
    preview = _preview(client, catalog, rows)
    stored = _commit(client, catalog, preview)

    flagged = {entry["reason"]: entry["row_indices"] for entry in preview["warnings"]}
    assert flagged["new_option:manufacturer"] == [1, 2]
    assert [row["manufacturer"] for row in stored] == ["New Co", "New Co"]
    options = _options(client, catalog, "manufacturer")
    assert [label for label in options if label.lower() == "new co"] == ["New Co"]


@pytest.mark.parametrize(
    ("catalog", "field_key"),
    [("frame-types", "manufacturer"), ("frame-types", "brand"), ("glazing-types", "manufacturer")],
)
def test_value_too_long_for_an_option_does_not_lose_the_batch(client: TestClient, catalog: str, field_key: str) -> None:
    longest, too_long = "x" * 120, "y" * 121
    preview = _preview(client, catalog, [_row(catalog, **{field_key: value}) for value in (longest, too_long)])
    stored = _commit(client, catalog, preview)

    assert _reasons(preview["warnings"]) == {f"field_too_long:{field_key}": [1]}
    assert [row[field_key] for row in stored] == [longest, None]
    assert longest in _options(client, catalog, field_key)


def test_glazing_brand_is_free_text_and_keeps_its_longer_limit(client: TestClient) -> None:
    preview = _preview(client, "glazing-types", [_row("glazing-types", brand="x" * 200)])

    assert _commit(client, "glazing-types", preview)[0]["brand"] == "x" * 200


@EVERY_CATALOG
def test_repeated_new_id_keeps_the_first_row_and_errors_the_rest(client: TestClient, catalog: str) -> None:
    record_id = "recSyntheticDup01"
    rows = [_row(catalog, id=record_id, comments="first"), _row(catalog, id=record_id, comments="second")]
    preview = _preview(client, catalog, rows)
    stored = _commit(client, catalog, preview)

    assert (preview["counts"]["new"], preview["counts"]["errored"]) == (1, 1)
    assert _reasons(preview["errors"]) == {"duplicate_id": [1]}
    assert [row["comments"] for row in stored] == ["first"]


@pytest.mark.parametrize("tokens", STORES, ids=lambda module: module.__name__.split(".")[2])
def test_expired_previews_are_removed_when_the_next_one_is_made(clean_catalogs: None, tokens: ModuleType) -> None:
    write_set = tokens.WriteSet(rows_to_insert=[])
    tokens.mint_token(write_set, user_id="u", now=0.0)
    live = tokens.mint_token(write_set, user_id="u", now=1.0)

    newest = tokens.mint_token(write_set, user_id="u", now=tokens.TOKEN_TTL_SECONDS)

    assert set(tokens._store) == {live, newest}
