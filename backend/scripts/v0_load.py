"""Load one V0 migration bundle into a new PH-Navigator project through MCP agent tools (migration Phase 3).

Bundle directory in, project out. Every write goes through the MCP agent tools
over the streamable-HTTP transport; file bytes go to the signed upload URLs the
intent tool returns. No browser-session route is used. The script holds no
project identity: the bundle carries it.

Rules (phase 3 spec section 3):

- Preflight first, with no writes; any problem stops the run with the full list.
- Never into an existing project: a project number already in use is refused.
- Ends at the draft unless asked: ``--save`` commits it into the active version and
  ``--save-as`` into a new named version, each only after the verify passes; the
  saved version is read back and diffed again.
- The token comes from the explicit ``--credentials`` file (``{"phn_api", "token"}``,
  as ``context/mcp.md`` documents) and is never printed or stored. It needs a
  user-scoped token with project:read, project:write, asset:read, asset:write and
  project:create.

Run from ``backend/``::

    uv run python -m scripts.v0_load --bundle <bundle dir> --credentials <file> \\
        [--bt-number <new number>] [--out-dir <dir>] [--save-as "<version name>"] [--resume <project id>]

The diff, id maps, computed-value checks and call log are written to
``--out-dir`` (default: the bundle directory). The id maps are written as each
step produces them, so a stopped load can be finished with ``--resume``: it
never creates a project, runs the status-item step only when the project has
none, and verifies the draft (``scripts/_v0_load_resume.py``).

The MCP session is reopened once when it breaks under a call that was never
sent or only reads; a write broken in flight stops the load for ``--resume``.

``--merge-into <project id>`` instead fills the empty tables of a project that
already exists (decision D-4), in two runs: the first writes the draft and stops
for the owner's review; ``--finish --save-as <name>`` verifies it again, saves it
and runs the project-level steps (``scripts/_v0_load_merge.py``).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import httpx

from scripts._v0_load_bundle import BundleError, load_bundle
from scripts._v0_load_client import (
    LoadError,
    Phn,
    ToolError,
    class_names,
    leaf_exceptions,
    open_session,
    read_credentials,
    reconnecting_session,
)
from scripts._v0_load_merge import MergePhn, finish_merge, merge
from scripts._v0_load_resume import resume
from scripts._v0_load_run import LoadOptions, Log, PreflightFailed, check_save_options, clear_evidence, load


async def _run(args: argparse.Namespace, log: Log) -> int:
    if args.resume is not None and not args.resume.strip():
        raise LoadError("--resume needs a project id")
    if args.merge_into is not None:
        if not args.merge_into.strip():
            raise LoadError("--merge-into needs a project id")
        if args.resume is not None or args.save:
            raise LoadError("--merge-into takes neither --resume nor --save")
        if args.finish != (args.save_as is not None):
            raise LoadError("a merge saves only in its --finish run, which needs --save-as")
    elif args.finish:
        raise LoadError("--finish belongs to --merge-into")
    credentials = read_credentials(args.credentials)
    bundle = load_bundle(args.bundle, args.snapshot_root)
    options = LoadOptions(
        api=credentials.phn_api,
        bt_number=args.bt_number or str(bundle.project["bt_number"]),
        out_dir=args.out_dir or args.bundle,
        save_as=args.save_as,
        save=args.save,
    )
    check_save_options(options)
    log(f"bundle {args.bundle}; target {credentials.phn_api}; project number {options.bt_number}")

    async with httpx.AsyncClient(timeout=600, trust_env=False) as plain:  # no Authorization header, no proxy

        async def put(url: str, data: bytes, content_type: str) -> int:
            return (await plain.put(url, content=data, headers={"Content-Type": content_type})).status_code

        async with reconnecting_session(lambda: open_session(credentials)) as session:
            phn = Phn(session)
            if args.merge_into is not None:
                pid = args.merge_into.strip()
                phn = MergePhn(session)
                if args.finish:
                    result = await finish_merge(
                        phn, bundle, pid, options.bt_number, options.out_dir, args.save_as, put, log
                    )
                else:
                    result = await merge(phn, bundle, pid, options.bt_number, options.out_dir, put, log)
            elif args.resume is not None:  # an empty id must never fall through to a load that creates a project
                result = await resume(phn, bundle, options, args.resume, log)
            else:
                try:
                    result = await load(phn, bundle, options, put, log)
                except BaseException:
                    if phn.project_id:
                        log(
                            f"stopped after creating project {phn.project_id}: finish it with --resume "
                            f"{phn.project_id}, or discard its draft and files"
                        )
                    raise
    log(f"{'PASS' if result.passed else 'FAIL'}: project {result.project_id}")
    return 0 if result.passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="v0_load", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--bundle", type=Path, required=True, help="bundle directory written by v0_transform")
    parser.add_argument("--credentials", type=Path, required=True, help="agent credential file (phn_api, token)")
    parser.add_argument("--bt-number", help="project number for the new project (default: the bundle's)")
    parser.add_argument(
        "--snapshot-root", type=Path, help="snapshot folder holding the files (default: from assets.json)"
    )
    parser.add_argument("--out-dir", type=Path, help="where to write the diff and id maps (default: the bundle)")
    parser.add_argument("--save", action="store_true", help="after a PASS, save the draft into the active version")
    parser.add_argument("--save-as", help="after a PASS, save the draft as this new named version")
    parser.add_argument("--resume", metavar="PROJECT_ID", help="finish and verify a stopped load of this project")
    parser.add_argument(
        "--merge-into", metavar="PROJECT_ID", help="fill the empty tables of this existing project (D-4)"
    )
    parser.add_argument("--finish", action="store_true", help="with --merge-into: verify, save as, project steps")
    args = parser.parse_args(argv)

    out_dir: Path = args.out_dir or args.bundle
    out_dir.mkdir(parents=True, exist_ok=True)
    # Before anything can fail: no earlier run's PASS survives a failed attempt. A resume keeps the id maps.
    # A merge keeps them too: run 2 needs run 1's, and a mistaken rerun of run 1 must not strand its draft.
    clear_evidence(out_dir, keep_id_maps=args.resume is not None or args.merge_into is not None)
    with (out_dir / "load.log").open("a") as stream:
        log = Log(stream)
        try:
            return asyncio.run(_run(args, log))
        except (Exception, BaseExceptionGroup) as exc:  # the session's task groups wrap what the load raised
            return _stopped(exc, log)


def _stopped(exc: BaseException, log: Log) -> int:
    """Report a stop by its leaf exceptions: the loader's own errors in full, anything else by class name."""
    leaves = leaf_exceptions(exc)
    if preflight := next((e for e in leaves if isinstance(e, PreflightFailed)), None):
        log(str(preflight))
        for problem in preflight.problems:
            log(f"  - {problem}")
        return 2
    if known := next((e for e in leaves if isinstance(e, (LoadError, BundleError, ToolError))), None):
        log(f"stopped: {known}")
        return 2
    # Transport and SDK errors: their text can carry headers or signed URLs.
    log(f"stopped: {class_names(exc)} (details withheld: they can carry credentials or signed URLs)")
    return 3


if __name__ == "__main__":
    sys.exit(main())
