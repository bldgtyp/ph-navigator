"""Load one V0 migration bundle into a new PH-Navigator project through MCP agent tools (migration Phase 3).

Bundle directory in, project out. Every write goes through the MCP agent tools
over the streamable-HTTP transport; file bytes go to the signed upload URLs the
intent tool returns. No browser-session route is used. The script holds no
project identity: the bundle carries it.

Rules (phase 3 spec section 3):

- Preflight first, with no writes; any problem stops the run with the full list.
- Never into an existing project: a project number already in use is refused.
- Never saves outside a loopback API: a production run ends at the draft, for the
  owner to review and save. A local run saves a named version only with ``--save-as``.
- The token comes from the explicit ``--credentials`` file (``{"phn_api", "token"}``,
  as ``context/mcp.md`` documents) and is never printed or stored. It needs a
  user-scoped token with project:read, project:write, asset:read, asset:write and
  project:create.

Run from ``backend/``::

    uv run python -m scripts.v0_load --bundle <bundle dir> --credentials <file> \\
        [--bt-number <new number>] [--out-dir <dir>] [--save-as "<version name>"]

The diff, id maps, computed-value checks and call log are written to
``--out-dir`` (default: the bundle directory).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import httpx

from scripts._v0_load_bundle import BundleError, load_bundle
from scripts._v0_load_client import LoadError, Phn, ToolError, open_session, read_credentials
from scripts._v0_load_run import LoadOptions, Log, PreflightFailed, clear_evidence, load, refuse_save_outside_local


async def _run(args: argparse.Namespace, log: Log) -> int:
    credentials = read_credentials(args.credentials)
    bundle = load_bundle(args.bundle, args.snapshot_root)
    options = LoadOptions(
        api=credentials.phn_api,
        bt_number=args.bt_number or str(bundle.project["bt_number"]),
        out_dir=args.out_dir or args.bundle,
        save_as=args.save_as,
    )
    refuse_save_outside_local(options)
    log(f"bundle {args.bundle}; target {credentials.phn_api}; project number {options.bt_number}")

    async with httpx.AsyncClient(timeout=600, trust_env=False) as plain:  # no Authorization header, no proxy

        async def put(url: str, data: bytes, content_type: str) -> int:
            return (await plain.put(url, content=data, headers={"Content-Type": content_type})).status_code

        async with open_session(credentials) as session:
            phn = Phn(session)
            try:
                result = await load(phn, bundle, options, put, log)
            except Exception:
                if phn.project_id:
                    log(f"stopped after creating project {phn.project_id}: its draft and files remain to discard")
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
    parser.add_argument("--save-as", help="save the draft as this named version (loopback API only)")
    args = parser.parse_args(argv)

    out_dir: Path = args.out_dir or args.bundle
    out_dir.mkdir(parents=True, exist_ok=True)
    clear_evidence(out_dir)  # before anything can fail: no earlier run's PASS survives a failed attempt
    with (out_dir / "load.log").open("a") as stream:
        log = Log(stream)
        try:
            return asyncio.run(_run(args, log))
        except PreflightFailed as exc:
            log(str(exc))
            for problem in exc.problems:
                log(f"  - {problem}")
            return 2
        except (LoadError, BundleError, ToolError) as exc:
            log(f"stopped: {exc}")
            return 2
        except Exception as exc:  # transport and SDK errors: their text can carry headers or signed URLs
            log(f"stopped: {type(exc).__name__} (details withheld: they can carry credentials or signed URLs)")
            return 3


if __name__ == "__main__":
    sys.exit(main())
