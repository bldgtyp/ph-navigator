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
from scripts._v0_load_client import LoadError, ToolError
from scripts._v0_load_merge import MergePhn, finish_merge, merge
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
        self.location_epw: str | None = None
        self.version_etag = "ve"
        self.locked = False

    def _open_draft(self) -> None:
        if not self.has_draft:
            self.body, self.has_draft = copy.deepcopy(self.saved_body), True

    def t_get_project(self, _: dict[str, Any]) -> Any:
        active = {"id": self.active, "locked": self.locked}
        return {"project": dict(self.project_meta), "active_version": active, "versions": []}

    def t_get_document(self, args: dict[str, Any]) -> Any:
        draft = self.has_draft and args["version_id"] == "ver_prod"
        body = self.body if draft else self.saved_body
        return {
            "version_body_etag": self.version_etag,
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

    def t_get_project_location(self, _: dict[str, Any]) -> Any:
        return {"epw_asset_id": self.location_epw}


def _bundle(bundle_dir: Path) -> Any:
    project = json.loads((bundle_dir / "project.json").read_text())
    (bundle_dir / "project.json").write_text(json.dumps({**project, "phius_dropbox_url": DROPBOX}))
    return load_bundle(bundle_dir)


async def _put(url: str, data: bytes, content_type: str) -> int:
    return 200


def _merge(server: MergeServer, bundle_dir: Path, out: Path) -> LoadResult:
    return asyncio.run(merge(MergePhn(server), _bundle(bundle_dir), PID, BT, out, _put, Log(None)))


def _finish(server: MergeServer, bundle_dir: Path, out: Path) -> LoadResult:
    return asyncio.run(finish_merge(MergePhn(server), _bundle(bundle_dir), PID, BT, out, "V0 merge", _put, Log(None)))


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
    assert set(server.tools()).isdisjoint({"save_draft", "save_draft_as", "create_status_items", "create_project"})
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


def test_finish_saves_as_then_adds_status_and_weather(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)
    result = _finish(server, bundle_dir, tmp_path)
    assert result.passed and result.saved_version_id == "ver_merge"
    assert server.saved_body["tables"]["rooms"]["rows"][0]["id"] == "rm_1"
    assert [s["title"] for s in server.status] == ["Step 1", "Step 2"]
    assert server.weather_ref is not None
    assert "update_project" not in server.tools()  # no agent tool sets a Dropbox link on an existing project
    tools = server.tools()
    assert tools.index("save_draft_as") < tools.index("create_status_items") < tools.index("attach_weather_source")


def test_finish_after_a_browser_save_verifies_the_saved_version_and_keeps_existing_status(
    bundle_dir: Path, tmp_path: Path
) -> None:
    server = MergeServer()
    server.status = [{"id": "st_own", "title": "Own step"}]
    _merge(server, bundle_dir, tmp_path)
    server.saved_body, server.has_draft = copy.deepcopy(server.body), False  # the owner saved it in the browser
    server.version_etag = "ve2"
    result = _finish(server, bundle_dir, tmp_path)
    assert result.passed and "save_draft_as" not in server.tools()
    assert "create_status_items" not in server.tools()


def test_finish_leaves_an_existing_location_epw_alone(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    server.location_epw = "asset_prod_epw"
    _merge(server, bundle_dir, tmp_path)
    assert _finish(server, bundle_dir, tmp_path).passed
    assert "attach_weather_source" not in server.tools()


def test_finish_refuses_when_another_version_was_saved_since_run_one(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)
    server.active = "ver_someone_else"
    with pytest.raises(LoadError, match="saved since run 1"):
        _finish(server, bundle_dir, tmp_path)
    assert "save_draft_as" not in server.tools()


def test_finish_refuses_when_production_was_saved_in_place_since_run_one(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)
    server.version_etag = "ve_edited"
    with pytest.raises(LoadError, match="saved since run 1"):
        _finish(server, bundle_dir, tmp_path)
    assert server.has_draft and "save_draft_as" not in server.tools()


def test_finish_runs_again_after_stopping_past_its_save(
    bundle_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)

    def refuse(_: dict[str, Any]) -> Any:
        raise test_v0_load._Refuse("epw_unreadable")

    with monkeypatch.context() as patch:
        patch.setattr(server, "t_attach_weather_source", refuse)
        with pytest.raises(ToolError):
            _finish(server, bundle_dir, tmp_path)
    assert server.active == "ver_merge" and len(server.status) == 2
    result = _finish(server, bundle_dir, tmp_path)
    assert result.passed and result.saved_version_id == "ver_merge" and server.weather_ref
    assert server.tools().count("save_draft_as") == 1 and len(server.status) == 2


def test_finish_rerun_reports_partial_status_items(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)
    _finish(server, bundle_dir, tmp_path)
    server.status.pop()
    result = _finish(server, bundle_dir, tmp_path)
    assert not result.passed and result.status_mismatches == 1


def test_finish_refuses_an_active_version_that_does_not_hold_the_merge(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    _merge(server, bundle_dir, tmp_path)
    server.has_draft, server.active = False, "ver_other"  # draft discarded, another version active
    with pytest.raises(LoadError, match="differs"):
        _finish(server, bundle_dir, tmp_path)
    assert "create_status_items" not in server.tools() and "attach_weather_source" not in server.tools()


def test_a_locked_active_version_stops_preflight(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    server.locked = True
    with pytest.raises(PreflightFailed, match="preflight"):
        _merge(server, bundle_dir, tmp_path)
    assert "create_asset_upload_intents" not in server.tools()


def test_the_guard_refuses_a_forbidden_tool_before_sending_it() -> None:
    server = MergeServer()
    phn = MergePhn(server)
    for tool, args in (
        ("create_hbjson_file", {}),
        ("save_draft", {}),
        ("replace_table", {"table_name": "apertures"}),
    ):
        with pytest.raises(LoadError):
            asyncio.run(phn.call(tool, args))
    assert server.calls == []


def test_an_option_production_uses_that_the_bundle_would_drop_stops_preflight(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    server.saved_body["single_select_options"]["rooms.cf_sel"] = [
        {"id": "opt_prod", "label": "Prod", "color": "#000000", "order": 0}
    ]
    with pytest.raises(PreflightFailed) as exc:
        _merge(server, bundle_dir, tmp_path)
    assert any("option list rooms.cf_sel" in p for p in exc.value.problems)


def test_changed_built_in_field_definitions_stop_preflight(bundle_dir: Path, tmp_path: Path) -> None:
    server = MergeServer()
    defs = server.saved_body["tables"]["equipment"]["fans"]["field_defs"]
    defs[0] = {**defs[0], "description": "edited in production"}
    with pytest.raises(PreflightFailed) as exc:
        _merge(server, bundle_dir, tmp_path)
    assert any("built-in field definitions differ" in p for p in exc.value.problems)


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
