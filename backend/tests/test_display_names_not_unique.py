"""Display Names are labels, not identity: two rows with the same one must always save.

Real projects hold duplicate names, and `row.id` is the only unique key. The app warns about a
duplicate with a chip in the grid. If this test fails because a table now rejects duplicates, remove
the constraint; changing the rule is a product decision, not a fix.
"""

from __future__ import annotations

import pytest

from tests.project_document_helpers import draft_table_url, replace_draft_table_rows
from tests.test_project_document import ORIGIN, create_project, save_url, signed_in_client

# table -> row id prefix and the name of its row list in the payload. Not covered: heat pumps, whose
# rows need linked equipment, and install types, whose seeded default cannot be replaced.
NAMED_TABLES = {
    "appliances": ("appl", "appliances"),
    "electric_heaters": ("heatr", "electric_heaters"),
    "fans": ("fan", "fans"),
    "hot_water_heaters": ("hwh", "hot_water_heaters"),
    "hot_water_tanks": ("hwt", "hot_water_tanks"),
    "pumps": ("pmp", "pumps"),
    "space_types": ("st", "space_types"),
    "thermal_bridges": ("tb", "thermal_bridges"),
    "ventilators": ("vent", "ventilators"),
}


@pytest.mark.parametrize("table_name", NAMED_TABLES)
def test_two_rows_may_share_a_display_name(clean_document_tables: None, table_name: str) -> None:
    prefix, rows_attr = NAMED_TABLES[table_name]
    client = signed_in_client()
    project = create_project(client)

    project_id, version_id = project["id"], project["active_version_id"]
    draft = replace_draft_table_rows(
        client,
        project_id,
        version_id,
        table_name=table_name,
        rows_attr=rows_attr,
        rows=[{"id": f"{prefix}_{n}", "custom_values": {"name": "Same Name"}} for n in (1, 2)],
        origin=ORIGIN,
    )
    # A constraint could sit on the draft write or on Save, so go through both and read back.
    saved = client.post(save_url(project_id, version_id), headers={"Origin": ORIGIN, "If-Match": draft["version_etag"]})
    assert saved.status_code == 200, saved.text

    reloaded = client.get(draft_table_url(project_id, version_id, table_name)).json()
    assert [row["custom_values"]["name"] for row in reloaded[rows_attr]] == ["Same Name", "Same Name"]
