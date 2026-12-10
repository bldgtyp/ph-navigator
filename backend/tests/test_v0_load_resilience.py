"""V0 loader resilience: exception groups, persisted id maps, transport retries, resume.

Same synthetic bundle and ``FakeServer`` as ``test_v0_load.py``. ``FlakyOpener`` opens
fake sessions the way the MCP SDK does: inside a real task group whose transport task
can fail, so a broken call is seen by the loader exactly as in production (the caller
is cancelled and the error surfaces as a group at the session's exit).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest

from scripts import v0_load
from scripts._v0_load_bundle import IdMaps, load_bundle
from scripts._v0_load_client import LoadError, Phn, ReconnectingSession, TransportError, reconnecting_session
from scripts._v0_load_envelope import minted_ids
from scripts._v0_load_resume import resume
from scripts._v0_load_run import LoadOptions, LoadResult, Log, _match_landed, load
from tests import test_v0_load
from tests.test_v0_load import FILES, LOCAL, NEW_BT, FakeServer, _Result

bundle_dir = test_v0_load.bundle_dir  # the shared synthetic-bundle fixture, registered here too

REMOTE = "https://api.example.com"


class ResumeServer(FakeServer):
    """``FakeServer`` plus the reads resume needs: the asset listing and the new project in the project list."""

    def __init__(self) -> None:
        super().__init__()
        self.assets: list[dict[str, Any]] = []

    def t_create_asset_upload_intents(self, args: dict[str, Any]) -> Any:
        out = super().t_create_asset_upload_intents(args)
        for item, sent in zip(out["items"], args["items"], strict=True):
            row = {"id": item["asset"]["id"], "content_hash_sha256": sent["content_hash_sha256"]}
            self.assets.append({**row, "upload_status": "uploaded"})
        return out

    def t_list_assets(self, _: dict[str, Any]) -> Any:
        return {"assets": [dict(a) for a in self.assets]}

    def t_list_projects(self, _: dict[str, Any]) -> Any:
        listing = super().t_list_projects(_)
        if self.project_meta:
            listing["projects"].append({"id": "proj_1", "bt_number": self.project_meta["bt_number"]})
        return listing


class FlakyOpener:
    """Opens fake MCP sessions; ``breaks`` maps (tool, nth call of it) to how that call breaks the transport.

    ``lost``: the request never reaches the server. ``landed``: the server applies it, the reply is lost.
    ``after``: the call succeeds, then the session dies while idle.
    """

    def __init__(self, server: FakeServer, breaks: dict[tuple[str, int], str] | None = None) -> None:
        self.server = server
        self.breaks = dict(breaks or {})
        self.seen: dict[str, int] = {}
        self.opened = 0

    @asynccontextmanager
    async def open(self) -> AsyncIterator[_FlakySession]:
        self.opened += 1
        broken = anyio.Event()

        async def transport() -> None:
            await broken.wait()
            raise httpx.ReadError("read failed for Bearer tok-secret")

        async with anyio.create_task_group() as tg:
            tg.start_soon(transport)
            yield _FlakySession(self, broken)
            tg.cancel_scope.cancel()


class _FlakySession:
    def __init__(self, opener: FlakyOpener, broken: anyio.Event) -> None:
        self.opener = opener
        self.broken = broken

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
        seen = self.opener.seen[name] = self.opener.seen.get(name, 0) + 1
        mode = self.opener.breaks.pop((name, seen), None)
        if mode == "lost":
            self.broken.set()
            await anyio.sleep_forever()
        result = await self.opener.server.call_tool(name, arguments)
        if mode == "landed":
            self.broken.set()
            await anyio.sleep_forever()
        if mode == "after":
            self.broken.set()
        return result


async def _no_put(url: str, data: bytes, content_type: str) -> int:
    return 200


def _options(tmp_path: Path, api: str = LOCAL, save_as: str | None = None, save: bool = False) -> LoadOptions:
    return LoadOptions(api=api, bt_number=NEW_BT, out_dir=tmp_path / "out", save_as=save_as, save=save)


def _flaky_load(opener: FlakyOpener, bundle_dir: Path, tmp_path: Path) -> tuple[LoadResult, ReconnectingSession]:
    async def go() -> tuple[LoadResult, ReconnectingSession]:
        async with reconnecting_session(opener.open) as session:
            result = await load(Phn(session), load_bundle(bundle_dir), _options(tmp_path), _no_put, Log(None))
            return result, session

    return asyncio.run(go())


def _resume(server: FakeServer, bundle_dir: Path, tmp_path: Path, **options: Any) -> LoadResult:
    run = resume(Phn(server), load_bundle(bundle_dir), _options(tmp_path, **options), "proj_1", Log(None))
    return asyncio.run(run)


def _maps(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "out" / "load_id_maps.json").read_text())


# (a) errors inside the session's task group


def _main(
    monkeypatch: pytest.MonkeyPatch, server: FakeServer, bundle_dir: Path, tmp_path: Path, *extra: str
) -> tuple[int, str]:
    opener = FlakyOpener(server)
    monkeypatch.setattr(v0_load, "open_session", lambda credentials: opener.open())
    creds = tmp_path / "creds.json"
    creds.write_text(json.dumps({"phn_api": LOCAL, "token": "tok-secret"}))
    out = tmp_path / "out"
    code = v0_load.main(["--bundle", str(bundle_dir), "--credentials", str(creds), "--out-dir", str(out), *extra])
    return code, (out / "load.log").read_text()


def test_a_load_error_inside_the_session_group_is_reported_as_itself(
    monkeypatch: pytest.MonkeyPatch, bundle_dir: Path, tmp_path: Path
) -> None:
    code, log = _main(monkeypatch, FakeServer(), bundle_dir, tmp_path, "--bt-number", " ")
    assert code == 2
    assert "stopped: the project number is empty" in log


def test_a_preflight_failure_inside_the_session_group_lists_its_problems(
    monkeypatch: pytest.MonkeyPatch, bundle_dir: Path, tmp_path: Path
) -> None:
    code, log = _main(monkeypatch, FakeServer(taken=(NEW_BT,)), bundle_dir, tmp_path, "--bt-number", NEW_BT)
    assert code == 2
    assert "already in use" in log


def test_an_unknown_error_inside_the_session_group_prints_only_its_class(
    monkeypatch: pytest.MonkeyPatch, bundle_dir: Path, tmp_path: Path
) -> None:
    server = FakeServer()

    def leak(_: dict[str, Any]) -> Any:
        raise RuntimeError("failed with Bearer tok-secret")

    server.t_list_projects = leak  # ty: ignore[invalid-assignment]
    code, log = _main(monkeypatch, server, bundle_dir, tmp_path)
    assert code == 3
    assert "RuntimeError" in log
    assert "tok-secret" not in log and "ExceptionGroup" not in log


def test_a_blank_resume_id_stops_and_never_loads(
    monkeypatch: pytest.MonkeyPatch, bundle_dir: Path, tmp_path: Path
) -> None:
    server = FakeServer()
    code, log = _main(monkeypatch, server, bundle_dir, tmp_path, "--resume", " ")
    assert code == 2 and "--resume needs a project id" in log
    assert server.calls == []


# (b) id maps written as they are produced


@pytest.mark.parametrize(
    ("tool", "steps"),
    [
        ("complete_asset_uploads", ["catalog"]),
        ("replace_table", ["catalog", "assets", "picks"]),  # the first replace after the picks: the window types
        ("create_hbjson_file", ["catalog", "assets", "picks"]),
    ],
)
def test_id_maps_survive_a_later_failure(bundle_dir: Path, tmp_path: Path, tool: str, steps: list[str]) -> None:
    server = FakeServer()

    def refuse(args: dict[str, Any]) -> Any:
        if tool == "replace_table" and args["table_name"] != "apertures":
            return original(args)
        raise RuntimeError("stop here")

    original = getattr(server, "t_" + tool)
    setattr(server, "t_" + tool, refuse)
    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(load(Phn(server), load_bundle(bundle_dir), _options(tmp_path), _no_put, Log(None)))
    maps = _maps(tmp_path)
    assert maps["project_id"] == "proj_1" and maps["version_id"] == "ver_1"
    assert maps["steps"] == steps
    assert set(maps["catalog"]) == {"recMatBundle", "recFrameBundle", "recGlzBundle"}
    assert bool(maps["assets"]) == ("assets" in steps)
    assert bool(maps["frames"]) == ("picks" in steps) == bool(maps["glazings"])


# (c) one retry on a transport failure


def test_a_read_broken_in_flight_is_retried_on_a_fresh_session(bundle_dir: Path, tmp_path: Path) -> None:
    opener = FlakyOpener(FakeServer(), {("get_document", 2): "lost", ("list_hbjson_files", 1): "landed"})
    result, session = _flaky_load(opener, bundle_dir, tmp_path)
    assert result.passed
    assert opener.opened == 3 and session.reconnects == 2


def test_a_session_that_died_idle_is_reopened_before_the_next_write(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    opener = FlakyOpener(server, {("get_document", 1): "after"})  # the next call is the first upload intent
    result, session = _flaky_load(opener, bundle_dir, tmp_path)
    assert result.passed and session.reconnects == 1
    assert server.tools().count("create_asset_upload_intents") == len(FILES)
    assert opener.seen["create_asset_upload_intents"] == len(FILES)  # reopened before sending, not sent twice


@pytest.mark.parametrize("mode", ["lost", "landed"])
def test_status_items_broken_in_flight_are_never_created_twice(bundle_dir: Path, tmp_path: Path, mode: str) -> None:
    server = FakeServer()
    opener = FlakyOpener(server, {("create_status_items", 1): mode})
    result, _ = _flaky_load(opener, bundle_dir, tmp_path)
    assert result.passed and result.status_mismatches == 0
    assert [s["title"] for s in server.status] == ["Step 1", "Step 2"]
    assert server.tools().count("create_status_items") == 1  # the server applied exactly one batch
    assert opener.seen["create_status_items"] == (2 if mode == "lost" else 1)  # sent again only when nothing landed


def test_another_write_broken_in_flight_stops_for_resume(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    opener = FlakyOpener(server, {("create_hbjson_file", 1): "lost"})
    with pytest.raises(ExceptionGroup) as caught:
        _flaky_load(opener, bundle_dir, tmp_path)
    error = caught.value.exceptions[0]
    assert isinstance(error, TransportError) and "ReadError" in str(error) and "tok-secret" not in str(error)
    assert "create_hbjson_file" not in server.tools()
    assert _maps(tmp_path)["steps"] == ["catalog", "assets", "picks"]


def test_landed_status_rows_pair_exactly_before_a_stamped_date_is_allowed() -> None:
    base = {"title": "T", "description": None, "order_index": 0}
    batch = [
        {**base, "state": "done", "completion_date": None},
        {**base, "state": "done", "completion_date": "2026-01-02"},
    ]
    dated = {**base, "id": "st_dated", "state": "done", "completion_date": "2026-01-02"}
    stamped = {**base, "id": "st_stamped", "state": "done", "completion_date": "2026-12-09"}
    assert _match_landed(batch, [dated, stamped]) == ["st_stamped", "st_dated"]
    todo = [{**base, "state": "todo", "completion_date": None}]
    assert _match_landed(todo, [{**base, "id": "st_x", "state": "todo", "completion_date": "2026-12-09"}]) is None


# (d) resume an existing draft


def _loaded_without_status(bundle_dir: Path, tmp_path: Path) -> ResumeServer:
    """A finished load whose status items never landed, as in the production pilot."""
    server = ResumeServer()
    assert asyncio.run(load(Phn(server), load_bundle(bundle_dir), _options(tmp_path), _no_put, Log(None))).passed
    server.status.clear()
    server.calls.clear()
    return server


def test_resume_rebuilds_the_maps_creates_the_status_items_and_passes(bundle_dir: Path, tmp_path: Path) -> None:
    server = _loaded_without_status(bundle_dir, tmp_path)
    written = _maps(tmp_path)
    (tmp_path / "out" / "load_id_maps.json").unlink()
    result = _resume(server, bundle_dir, tmp_path)
    assert result.passed, json.loads((tmp_path / "out" / "load_diff.json").read_text())["unexpected"]
    assert {k: v for k, v in _maps(tmp_path).items() if k != "steps"} == {
        k: v for k, v in written.items() if k != "steps"
    }
    assert [s["title"] for s in server.status] == ["Step 1", "Step 2"]
    assert not {"create_project", "save_draft", "save_draft_as"} & set(server.tools())


def test_resume_uses_persisted_maps_and_never_recreates_status_items(bundle_dir: Path, tmp_path: Path) -> None:
    server = _loaded_without_status(bundle_dir, tmp_path)
    assert _resume(server, bundle_dir, tmp_path).passed
    server.calls.clear()
    assert _resume(server, bundle_dir, tmp_path).passed
    assert "list_assets" not in server.tools() and "create_status_items" not in server.tools()
    assert len(server.status) == 2


def test_resume_saves_only_when_asked(bundle_dir: Path, tmp_path: Path) -> None:
    server = _loaded_without_status(bundle_dir, tmp_path)
    result = _resume(server, bundle_dir, tmp_path, api=REMOTE)
    assert result.passed and result.saved_version_id is None
    assert not {"save_draft", "save_draft_as"} & set(server.tools())
    result = _resume(server, bundle_dir, tmp_path, api=REMOTE, save=True)
    assert result.passed and result.saved_version_id == result.version_id
    assert "save_draft" in server.tools()
    server.calls.clear()
    assert _resume(server, bundle_dir, tmp_path, api=REMOTE, save=True).passed  # already saved: re-diffed only
    assert "save_draft" not in server.tools()


def test_resume_refuses_ambiguous_assets_and_another_projects_maps(bundle_dir: Path, tmp_path: Path) -> None:
    server = _loaded_without_status(bundle_dir, tmp_path)
    maps_file = tmp_path / "out" / "load_id_maps.json"
    maps_file.write_text(json.dumps({**_maps(tmp_path), "project_id": "proj_other"}))
    with pytest.raises(LoadError, match="proj_other"):
        _resume(server, bundle_dir, tmp_path)
    maps_file.unlink()
    server.assets.append({**server.assets[0], "id": "asset_twin"})
    with pytest.raises(LoadError, match="asset_twin"):
        _resume(server, bundle_dir, tmp_path)
    assert "create_status_items" not in server.tools()


def test_resume_fails_on_mismatched_status_items_a_missing_weather_source_or_another_number(
    bundle_dir: Path, tmp_path: Path
) -> None:
    server = _loaded_without_status(bundle_dir, tmp_path)
    server.status.append(
        {
            "id": "st_other",
            "title": "Other",
            "state": "todo",
            "completion_date": None,
            "description": None,
            "order_index": 0,
        }
    )
    server.weather_ref = None
    result = _resume(server, bundle_dir, tmp_path)
    assert not result.passed and result.status_mismatches == 1
    assert any("weather source" in p for p in result.file_problems)
    assert "create_status_items" not in server.tools()
    server.project_meta["bt_number"] = "OTHER"
    with pytest.raises(LoadError, match="holds number 'OTHER'"):
        _resume(server, bundle_dir, tmp_path)


def test_a_partly_landed_status_batch_stops_the_load(bundle_dir: Path, tmp_path: Path) -> None:
    server = FakeServer()
    original = server.t_create_status_items
    server.t_create_status_items = lambda a: original({**a, "items": a["items"][:1]})  # ty: ignore[invalid-assignment]
    opener = FlakyOpener(server, {("create_status_items", 1): "landed"})
    with pytest.raises(ExceptionGroup) as caught:
        _flaky_load(opener, bundle_dir, tmp_path)
    assert "1 status item(s) of a batch of 2 landed" in str(caught.value.exceptions[0])
    assert opener.seen["create_status_items"] == 1


def test_resume_maps_a_converted_photo_by_its_original_hash(bundle_dir: Path, tmp_path: Path) -> None:
    server = _loaded_without_status(bundle_dir, tmp_path)
    (tmp_path / "out" / "load_id_maps.json").unlink()
    photo = server.assets[0]
    photo["metadata"] = {"converted_from_content_hash_sha256": photo["content_hash_sha256"].upper()}
    photo["content_hash_sha256"] = "0" * 64  # the stored JPEG's hash
    assert _resume(server, bundle_dir, tmp_path).passed


def test_minted_ids_never_match_a_row_without_a_catalog_origin() -> None:
    rows = [{"id": "pfrm_sym_f1", "name": "F", "catalog_origin": {"catalog_record_id": "recUnmapped"}}]
    with pytest.raises(LoadError, match="left no project row"):
        minted_ids(rows, [{"id": "pfrm_local", "catalog_origin": None}], IdMaps())


# (e) #132 review follow-ups


def test_resume_rebuilds_every_map_from_a_maps_file_written_before_steps(bundle_dir: Path, tmp_path: Path) -> None:
    server = _loaded_without_status(bundle_dir, tmp_path)
    maps_file = tmp_path / "out" / "load_id_maps.json"
    legacy = {k: v for k, v in _maps(tmp_path).items() if k != "steps"}
    maps_file.write_text(json.dumps({**legacy, "assets": {}, "frames": {}, "glazings": {}}))  # never trusted
    result = _resume(server, bundle_dir, tmp_path)
    assert result.passed, json.loads((tmp_path / "out" / "load_diff.json").read_text())["unexpected"]
    assert "list_assets" in server.tools()
    rebuilt = _maps(tmp_path)
    assert rebuilt["steps"] == ["catalog", "assets", "picks"]
    assert {k: rebuilt[k] for k in ("assets", "frames", "glazings")} == {
        k: legacy[k] for k in ("assets", "frames", "glazings")
    }


def _sixty_status_items(bundle_dir: Path) -> None:
    items = [
        {"title": f"S{i}", "state": "todo", "completion_date": None, "description": None, "order_index": i}
        for i in range(60)
    ]
    (bundle_dir / "status_items.json").write_text(json.dumps(items))


@pytest.mark.parametrize("mode", ["lost", "landed"])
def test_a_break_in_the_second_status_batch_creates_each_item_once(bundle_dir: Path, tmp_path: Path, mode: str) -> None:
    _sixty_status_items(bundle_dir)
    server = FakeServer()
    opener = FlakyOpener(server, {("create_status_items", 2): mode})
    result, _ = _flaky_load(opener, bundle_dir, tmp_path)
    assert result.passed and result.status_mismatches == 0
    assert [s["title"] for s in server.status] == [f"S{i}" for i in range(60)]
    assert [len(a["items"]) for n, a in server.calls if n == "create_status_items"] == [50, 10]
    assert opener.seen["create_status_items"] == (3 if mode == "lost" else 2)


def test_a_partly_landed_second_batch_stops_and_resume_never_adds_to_it(bundle_dir: Path, tmp_path: Path) -> None:
    """Known limit: resume creates status items only into an empty list, so this case needs a hand fix."""
    _sixty_status_items(bundle_dir)
    server = ResumeServer()
    original = server.t_create_status_items
    calls = {"n": 0}

    def partial(args: dict[str, Any]) -> Any:
        calls["n"] += 1
        return original({**args, "items": args["items"][:3]} if calls["n"] == 2 else args)

    server.t_create_status_items = partial  # ty: ignore[invalid-assignment]
    opener = FlakyOpener(server, {("create_status_items", 2): "landed"})
    with pytest.raises(ExceptionGroup) as caught:
        _flaky_load(opener, bundle_dir, tmp_path)
    assert "3 status item(s) of a batch of 10 landed" in str(caught.value.exceptions[0])
    server.calls.clear()
    result = _resume(server, bundle_dir, tmp_path)
    assert not result.passed and result.status_mismatches == 1
    assert "create_status_items" not in server.tools() and len(server.status) == 53
