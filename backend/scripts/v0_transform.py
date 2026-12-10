"""Transform one V0 snapshot into a migration bundle and mapping report (migration Phase 2).

A pure, offline step: local snapshot files in, a validated ``ProjectDocumentV1``
plus bundle files and a report out. It writes nothing to any app, database or
service. Project identity, column mappings and per-project overrides live in
private, gitignored files, never in this repository.

Run from ``backend/``::

    uv run python -m scripts.v0_transform build --project <bt>

``--config`` defaults to ``working/legacy-v0-migration/transform-config.json``
at the repository root. Relative paths in the config resolve against the
config file's folder.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scripts._v0_transform_build import build_bundle, write_bundle
from scripts._v0_transform_models import TransformConfig

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "working" / "legacy-v0-migration" / "transform-config.json"


def load_config(path: Path) -> TransformConfig:
    raw = json.loads(path.read_text())
    base = path.resolve().parent
    return TransformConfig.model_validate({key: str((base / value).resolve()) for key, value in raw.items()})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="v0_transform", description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="build the bundle and report for one project")
    build.add_argument("--project", required=True, help="project (BT) number; names the snapshot folder")
    build.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    bundle = build_bundle(config, args.project)
    written = write_bundle(bundle, config.bundles_dir / args.project)
    report = bundle.report
    print(f"Bundle written to {config.bundles_dir / args.project} ({len(written)} files).")
    print(f"Document valid: {report.document_valid}; {report.document_bytes:,} bytes.")
    compared = [c for c in report.aperture_checks if c.v0_u is not None or "built from Airtable" not in c.note]
    uncompared = len(report.aperture_checks) - len(compared)
    print(
        f"Assemblies within 0.5%: {sum(not c.flagged for c in report.assembly_checks)}/{len(report.assembly_checks)}; "
        f"window types within 0.5%: {sum(not c.flagged for c in compared)}/{len(compared)}"
        + (f" ({uncompared} with no V0 value)." if uncompared else ".")
    )
    print(f"Decisions for the owner: {len(report.decisions)}; warnings: {len(report.warnings)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
