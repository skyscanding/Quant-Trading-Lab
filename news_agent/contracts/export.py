"""Export all contract JSON Schemas.

    python -m news_agent.contracts.export            # print to stdout
    python -m news_agent.contracts.export --out DIR  # write <Name>.schema.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .schemas import export_all


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="news_agent.contracts.export")
    p.add_argument("--out", type=Path, default=None,
                   help="directory to write <Name>.schema.json files into")
    args = p.parse_args(argv)
    schemas = export_all()
    if args.out is None:
        print(json.dumps(schemas, indent=2))
        return
    args.out.mkdir(parents=True, exist_ok=True)
    for name, schema in schemas.items():
        (args.out / f"{name}.schema.json").write_text(
            json.dumps(schema, indent=2), encoding="utf-8")
    print(f"wrote {len(schemas)} schemas to {args.out}")


if __name__ == "__main__":
    main()
