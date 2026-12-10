"""V0 loader merge mode (D-4): fill the empty tables of an existing project.

Same synthetic bundle and ``FakeServer`` as ``test_v0_load.py``. ``MergeServer``
starts from a saved production document that holds a window and nothing the
merge writes; the first write opens a draft, as the real server does.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from features.project_document.templates import empty_project_document
from features.projects.models import CreateProjectRequest
from scripts import v0_load
from scripts._v0_load_bundle import load_bundle
from scripts._v0_load_client import LoadError, Phn
from scripts._v0_load_merge import FORBIDDEN, finish_merge, merge
from scripts._v0_load_run import LoadResult, Log, PreflightFailed
from tests import test_v0_load
from tests.test_v0_load import BT, FakeServer

bundle_dir = test_v0_load.bundle_dir  # the shared synthetic-bundle fixture, registered here too

PID = "proj_prod"
DROPBOX = "https://example.com/dropbox"


def _production() -> dict[str, Any]:
    doc = empty_project_document(CreateProjectRequest(name="Prod", bt_number=BT, cert_programs=[])).model_dump(
        mode="json"
    )
    doc["tables"]["apertures"] = [{"id": "apt_prod", "name": "Newer window", "elements": [{"id": "aptel_p"}]}]
    return doc


class MergeServer(FakeServer):
    """A saved production project; writes go to a draft until ``save_draft_as``."""

    def __init__(self) -> None:
        super().__init__()
        self.saved_body = _production()
        self.body = copy.deepcopy(self.saved_body)
        self.has_draft = False
        self.active = "ver_prod"
        self.project_meta = {"id": PID, "bt_number": BT, "name": "Prod", "phius_dropbox_url": None}
        self.on_replace: Any = None

    def _open_draft(self) -> None:
        if not self.has_draft:
            self.body, self.has_draft = copy.deepcopy(self.saved_body), True

    def t_get_project(self, _: dict[str, Any]) -> Any:
        return {"project": dict(self.project_meta), "active_version": {"id": self.active}, "versions": []}

    def t_get_document(self, args: dict[str, Any]) -> Any:
        draft = self.has_draft and args["version_id"] == self.active
        body = self.body if draft else self.saved_body
        return {
            "version_body_etag": "ve",
            "draft_etag": "de" if draft else None,
            "source": "draft" if draft else "version",
            "body": copy.deepcopy(body),
        }

    def t_replace_table(self, args: dict[str, Any]) -> Any:
        self._open_draft()
        out = super().t_replace_table(args)
        if self.on_replace:
            self.on_replace(self.body)
        return out

    def t_apply_envelope_command(self, args: dict[str, Any]) -> Any:
        self._open_draft()
        return super().t_apply_envelope_command(args)

    def t_save_draft_as(self, args: dict[str, Any]) -> Any:
        self.saved_body, self.has_draft, self.active = copy.deepcopy(self.body), False, "ver_merge"
        return {"version": {"id": "ver_merge", "name": args["name"]}}

    def t_update_project(self, args: dict[str, Any]) -> Any:
        self.project_meta.update({k: v for k, v in args.items() if k != "project_id"})
        return {"project": dict(self.project_meta)}


def _bundle(bundle_dir: Path) -> Any:
    project = json.loads((bundle_dir / "project.json").read_text())
    (bundle_dir / "project.json").write_text(json.dumps({**project, "phius_dropbox_url": DROPBOX}))
    return load_bundle(bundle_dir)


async def _put(url: str, data: bytes, content_type: str) -> int:
    return 200


def _merge(server: MergeServer, bundle_dir: Path, out: Path) -> LoadResult:
    return asyncio.run(merge(Phn(server), _bundle(bundle_dir), PID, BT, out, _put, Log(None)))


def _finish(server: MergeServer, bundle_dir: Path, out: Path) -> LoadResult:
    return asyncio.run(finish_merge(Phn(server), _bundle(bundle_dir), PID, BT, out, "V0 merge", _put, Log(None)))


def test_merge_fills_empty_tables_and_leaves_windows_and_identity_alone(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    result = _merge(server, bundle_dir, tmp_path)
    diff = json.loads((tmp_path / "load_diff.json").read_text())
    assert result.passed, diff
    tables = server.body["tables"]
    assert [a["name"] for a in tables["apertures"]] == ["Newer window"]  # production's, untouched
    assert [r["id"] for r in tables["rooms"]["rows"]] == ["rm_1"]
    assert tables["equipment"]["fans"]["rows"][0]["custom_values"] == {"name": "F1"}
    assert [a["name"] for a in tables["assemblies"]] == ["WALL - A"]
    assert set(server.tools()).isdisjoint(FORBIDDEN | {"save_draft", "save_draft_as", "create_status_items"})
    uploaded = {
        i["original_filename"] for n, a in server.calls if n == "create_asset_upload_intents" for i in a["items"]
    }
    assert uploaded == {"asset_sym_aaa.pdf", "asset_sym_bbb.pdf"}  # no model file, weather waits for the save
    assert server.has_draft and (tmp_path / "merge_before.json").is_file()


def test_a_table_that_already_holds_rows_stops_the_merge_before_any_write(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    server.saved_body["tables"]["rooms"]["rows"] = [{"id": "rm_prod", "custom_values": {}}]
    with pytest.raises(PreflightFailed) as exc:
        _merge(server, bundle_dir, tmp_path)
    assert any("rooms already holds 1 row" in p for p in exc.value.problems)
    assert not server.has_draft and "create_asset_upload_intents" not in server.tools()


def test_an_existing_draft_stops_the_merge(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    server.has_draft = True
    with pytest.raises(PreflightFailed):
        _merge(server, bundle_dir, tmp_path)


def test_a_change_to_production_windows_fails_part_b(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    server.on_replace = lambda body: body["tables"]["apertures"][0].update(name="Changed")
    result = _merge(server, bundle_dir, tmp_path)
    diff = json.loads((tmp_path / "load_diff.json").read_text())
    assert not result.passed
    assert [d["path"] for d in diff["part_b_untouched_vs_before"]] == ["doc.tables.apertures[apt_prod].name"]


def test_finish_saves_as_then_adds_status_weather_and_dropbox(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)
    result = _finish(server, bundle_dir, tmp_path)
    assert result.passed and result.saved_version_id == "ver_merge"
    assert server.saved_body["tables"]["rooms"]["rows"][0]["id"] == "rm_1"
    assert [s["title"] for s in server.status] == ["Step 1", "Step 2"]
    assert server.weather_ref is not None and server.project_meta["phius_dropbox_url"] == DROPBOX
    tools = server.tools()
    assert tools.index("save_draft_as") < tools.index("create_status_items") < tools.index("attach_weather_source")


def test_finish_after_a_browser_save_verifies_the_saved_version_and_keeps_existing_status(
    bundle_dir: Path, tmp_path: Path
) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)
    server.saved_body, server.has_draft = copy.deepcopy(server.body), False  # the owner saved it in the browser
    server.status = [{"id": "st_own", "title": "Own step"}]
    result = _finish(server, bundle_dir, tmp_path)
    assert result.passed and "save_draft_as" not in server.tools()
    assert "create_status_items" not in server.tools()


def test_finish_needs_the_first_run_evidence(bundle_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _finish(MergeServer(), bundle_dir, tmp_path)


@pytest.mark.parametrize(
    "extra",
    [["--save"], ["--save-as", "X"], ["--finish"], ["--resume", "p"]],
)
def test_merge_flags_refuse_saving_outside_the_finish_run(bundle_dir: Path, tmp_path: Path, extra: list[str]) -> None:
    creds = tmp_path / "creds.json"
    creds.write_text(json.dumps({"phn_api": "http://localhost:8000", "token": "phn_" + "a" * 40}))
    argv = ["--bundle", str(bundle_dir), "--credentials", str(creds), "--out-dir", str(tmp_path / "o")]
    assert v0_load.main([*argv, "--merge-into", PID, *extra]) == 2
    assert "stopped:" in (tmp_path / "o" / "load.log").read_text()


def test_load_error_type_is_raised_for_a_wrong_project_number(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    server.project_meta["bt_number"] = "other"
    with pytest.raises(LoadError):
        _merge(server, bundle_dir, tmp_path)
