"""The docs checks must catch planted rot, and hosted CI must run what `make ci` promises."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.check_agent_docs import check_licensed_files, check_references, check_size_budgets, tracked_files

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "Makefile").write_text("ci: ci-backend\n", encoding="utf-8")
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend/package.json").write_text('{"scripts": {"lint": "eslint ."}}', encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("[a](gone.md)", "dead link gone.md"),
        ("run `make nope` first", "no `make nope`"),
        ("run `pnpm run nope`", "no `pnpm run nope`"),
        ("see `backend/gone.py`", "no file backend/gone.py"),
        ("see `planning/gone/`", "no folder planning/gone/"),
        ("see `.github/workflows/gone.yml`", "no file .github/workflows/gone.yml"),
    ],
)
def test_dead_reference_is_reported(repo: Path, line: str, expected: str) -> None:
    (repo / "AGENTS.md").write_text(f"{line}\n", encoding="utf-8")
    findings = list(check_references(repo, ["AGENTS.md", "Makefile"]))
    assert len(findings) == 1
    assert findings[0].startswith(f"AGENTS.md:1: {expected}")


def test_command_in_a_fenced_block_is_checked(repo: Path) -> None:
    (repo / "AGENTS.md").write_text("make the case\n```bash\nmake nope  # comment\n```\n", encoding="utf-8")
    assert [f.split(";")[0] for f in check_references(repo, ["AGENTS.md"])] == ["AGENTS.md:3: no `make nope`"]


def test_live_references_pass(repo: Path) -> None:
    text = "[s](context/) `make ci` `pnpm run lint` `context/A.md` `tail/b.py` `make seed-*`\n"
    (repo / "AGENTS.md").write_text(text, encoding="utf-8")
    (repo / "context").mkdir()
    (repo / "context/A.md").write_text("ok\n", encoding="utf-8")
    assert list(check_references(repo, ["AGENTS.md", "context/A.md", "backend/tail/b.py"])) == []


def test_size_budget_and_licensed_files_are_reported(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("x" * 11, encoding="utf-8")
    assert "11 bytes, budget 10" in next(iter(check_size_budgets(tmp_path, {"AGENTS.md": 10})))
    findings = list(check_licensed_files(["backend/tests/PHPP.XLSX", "a/b.csv"]))
    assert len(findings) == 1
    assert "licensed" in findings[0]


def test_licensed_file_with_a_non_ascii_name_is_reported(tmp_path: Path) -> None:
    (tmp_path / "Pr\u00fcfung.xlsx").write_bytes(b"")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    assert len(list(check_licensed_files(tracked_files(tmp_path)))) == 1


def _commands(text: str, pattern: str) -> list[str]:
    commands = re.findall(pattern, text, re.MULTILINE)
    # Pytest differs only in where the worker count comes from.
    return [re.sub(r"pytest -n \S+", "pytest", command) for command in commands]


@pytest.mark.parametrize("job", ["backend", "frontend"])
def test_hosted_ci_runs_every_local_gate(job: str) -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = re.search(rf"^ci-{job}:.*\n((?:\t.*\n)+)", makefile, re.MULTILINE)
    assert recipe is not None
    local = _commands(recipe[1], r"^\tcd \w+ && (?:DATABASE_URL=\S+ )?(.+)$")
    hosted = _commands((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"), r"^\s+run: (.+)$")
    missing = [command for command in local if command not in hosted]
    assert missing == [], f"add these steps to .github/workflows/ci.yml: {missing}"


def test_pnpm_protections_stay_on() -> None:
    settings = (ROOT / "frontend/pnpm-workspace.yaml").read_text(encoding="utf-8").splitlines()
    # A day's delay lets a hijacked release be pulled before it is installed here.
    assert {"minimumReleaseAge: 1440", "minimumReleaseAgeStrict: true", "blockExoticSubdeps: true"} <= set(settings)
    # Without this, pnpm only warns when the Node version is not the one in package.json.
    assert "engineStrict: true" in settings


def _published_to_network(compose: str) -> list[object]:
    services = yaml.safe_load(compose)["services"].values()
    ports = [port for service in services for port in service.get("ports", [])]
    return [port for port in ports if not str(port).startswith("127.0.0.1:")]


def test_local_services_are_not_published_to_the_network() -> None:
    exposed = _published_to_network((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert exposed == [], f"docker-compose.yml: write each of these as 127.0.0.1:<host>:<container>: {exposed}"


@pytest.mark.parametrize("port", ['"5433:5432"', "5433:5432/tcp", "{target: 5432, published: 5433}"])
def test_a_port_without_a_local_address_is_found(port: str) -> None:
    assert len(_published_to_network(f"services: {{db: {{ports: [{port}]}}}}")) == 1
