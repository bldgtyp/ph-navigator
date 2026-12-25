"""Checks on the prose agents load: live references, a size budget, and no licensed source files.

A dead path or make target sends an agent searching, and text in an always-loaded file is paid for
in every session. Neither shows up in review, so both are checked here. Archives, planning packets
and vendored skills are history or someone else's text and are not scanned.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

UNSCANNED = re.compile(r"^(planning/(?!\.instructions|STATUS)|research/|\.(agents|claude)/skills/render-)")

# Bytes. Raise one only with evidence that the added text changes what an agent does.
SIZE_BUDGETS = {
    "AGENTS.md": 6_000,
    "CLAUDE.md": 400,
    "backend/.instructions.md": 2_500,
    "frontend/.instructions.md": 3_500,
    "planning/.instructions.md": 6_600,
}

# PHPP and designPH workbooks, PHI/Phius/WUFI models and weather files are licensed or client data.
LICENSED_SUFFIXES = {
    ".epw", ".mwp", ".ppp", ".skp", ".stat", ".wac", ".wuf", ".xls", ".xlsb", ".xlsm", ".xlsx",
}  # fmt: skip

LINK = re.compile(r"\]\((?!https?:|#|mailto:)([^)\s#]+)")
CODE_SPAN = re.compile(r"`([^`\n]+)`")
# Commands inside ``` blocks start the line, optionally after `cd <dir> &&`.
FENCED_COMMAND = re.compile(r"^\s*(?:cd \S+ && )?((?:make|pnpm run) [^#\n]+)")
FILE_PATH = re.compile(r"(?:\.{0,2}/)?[\w.\-]+(?:/[\w.\-]+)+\.(?:css|json|md|mjs|py|sh|toml|tsx?|ya?ml)")
FOLDER_PATH = re.compile(r"(?:backend|context|docs|frontend|ops|planning)/[\w./-]+/")
MAKE_TARGET = re.compile(r"\bmake ([a-z][\w-]*[a-z0-9])(?![\w*-])")
PNPM_SCRIPT = re.compile(r"\bpnpm run ([a-z][\w:-]*)")
# A path these prefixes name is outside this repository, or is created at runtime.
EXTERNAL_PREFIXES = ("/", "../ph-navigator", "datasets/", "standards/", "backend/.agent-mcp-token")


def main() -> None:
    tracked = tracked_files(ROOT)
    findings = [
        *check_references(ROOT, tracked),
        *check_size_budgets(ROOT, SIZE_BUDGETS),
        *check_licensed_files(tracked),
    ]
    if findings:
        print("Agent docs check failed:")
        for finding in findings:
            print(f"  - {finding}")
        raise SystemExit(1)
    print("Agent docs check passed.")


def tracked_files(root: Path) -> list[str]:
    # -z: git otherwise quotes names with non-ASCII characters, which would hide their suffix.
    listing = subprocess.run(["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True, text=True).stdout
    return [name for name in listing.split("\0") if name]


def check_references(root: Path, tracked: Iterable[str]) -> Iterator[str]:
    files = set(tracked)
    folders = {parent.as_posix() for name in files for parent in Path(name).parents}
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    make_targets = set(re.findall(r"^([\w-]+):", makefile, re.MULTILINE))
    pnpm_scripts = set(json.loads((root / "frontend/package.json").read_text(encoding="utf-8"))["scripts"])

    for name in sorted(files):
        if not name.endswith(".md") or UNSCANNED.match(name) or (root / name).is_symlink():
            continue
        folder = os.path.dirname(name)
        fenced = False
        for number, line in enumerate((root / name).read_text(encoding="utf-8").splitlines(), 1):
            for target in LINK.findall(line):
                if os.path.normpath(os.path.join(folder, target)) not in files | folders:
                    yield f"{name}:{number}: dead link {target}; point it at the current file or delete it"
            if line.lstrip().startswith("```"):
                fenced = not fenced
            for span in FENCED_COMMAND.findall(line) if fenced else CODE_SPAN.findall(line):
                for target in MAKE_TARGET.findall(span):
                    if target not in make_targets:
                        yield f"{name}:{number}: no `make {target}`; see `make help`"
                for script in PNPM_SCRIPT.findall(span):
                    if script not in pnpm_scripts:
                        yield f"{name}:{number}: no `pnpm run {script}`; see frontend/package.json"
                if FOLDER_PATH.fullmatch(span) and span.rstrip("/") not in folders:
                    yield f"{name}:{number}: no folder {span}; point it at the current folder or delete it"
                if FILE_PATH.fullmatch(span) and not _resolves(span, folder, files):
                    yield f"{name}:{number}: no file {span}; point it at the current file or delete it"


def _resolves(span: str, folder: str, files: set[str]) -> bool:
    """Accept repo-relative, doc-relative, or an unambiguous tail such as `data-table/columns.tsx`."""
    if span.startswith(EXTERNAL_PREFIXES):
        return True
    if os.path.normpath(os.path.join(folder, span)) in files:
        return True
    tail = re.sub(r"^(\.{1,2}/)+", "", os.path.normpath(span))
    return any(name == tail or name.endswith(f"/{tail}") for name in files)


def check_size_budgets(root: Path, budgets: dict[str, int]) -> Iterator[str]:
    for name, budget in budgets.items():
        size = (root / name).stat().st_size
        if size > budget:
            yield (
                f"{name}: {size} bytes, budget {budget}; turn a rule into a check, "
                "or move detail to the document that owns it"
            )


def check_licensed_files(tracked: Iterable[str]) -> Iterator[str]:
    for name in tracked:
        if Path(name).suffix.lower() in LICENSED_SUFFIXES:
            yield (
                f"{name}: licensed or client file type in a public repository; "
                "keep it in a gitignored private folder and use a synthetic fixture"
            )


if __name__ == "__main__":
    main()
