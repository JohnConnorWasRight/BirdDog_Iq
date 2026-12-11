from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from bench.app import create_app
from bench.config import load_config
from bench.parsers import parse_acd, parse_program
from bench.store import Store


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="bench",
        description="Bird Dog, a local read-only data center PLC agent.",
    )
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "mcp", "load"])
    parser.add_argument("path", nargs="?", help="Program export for `bench load`")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4747)
    parser.add_argument("--config", default="bench.toml")
    args = parser.parse_args(argv)
    config_path = Path(args.config)
    config = load_config(config_path if config_path.exists() else None)
    if args.command == "mcp":
        from bench.mcp_server import serve

        serve(config)
        return
    if args.command == "load":
        if not args.path:
            parser.error("bench load needs a path to an export.")
        source = Path(args.path)
        store = Store(Path("data/bench.db"), config.retention_days, config.deadband)
        if source.suffix.lower() == ".acd":
            project = parse_acd(source)
        else:
            project = parse_program(source.name, source.read_text(encoding="utf-8", errors="replace"))
        store.replace(project, seed_fault=False)
        print(f"Loaded {project.source_label} ({project.vendor}, {len(project.rungs)} rungs).")
        return
    uvicorn.run(
        create_app(config, poll=True, config_path=config_path),
        host=args.host,
        port=args.port,
    )


if __name__ == "__main__":
    main()
