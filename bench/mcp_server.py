from __future__ import annotations

from pathlib import Path

from bench.config import Config
from bench.drivers import build_driver
from bench.store import Store
from bench.tools import ToolGateway


def serve(config: Config, db_path: Path | None = None) -> None:
    try:
        from fastmcp import FastMCP
    except ImportError as exc:
        raise SystemExit(
            "The MCP extra is not installed. Run: pip install 'plc-bench[mcp]'"
        ) from exc
    store = Store(
        db_path or Path("data/bench.db"),
        retention_days=config.retention_days,
        deadband=config.deadband,
    )
    gateway = ToolGateway(store, build_driver(config), limit=config.rate_limit)
    mcp = FastMCP("Bird Dog")

    @mcp.tool
    def list_programs_and_routines() -> dict:
        """List programs and routines in the loaded export. Read only."""
        return gateway.call("list_programs_and_routines", {})

    @mcp.tool
    def search_plc_code(query: str) -> list:
        """Search loaded routine text and comments. Read only."""
        return gateway.call("search_plc_code", {"query": query})

    @mcp.tool
    def read_routine(program: str = "", routine: str = "") -> list:
        """Read the rungs in one routine. Read only."""
        return gateway.call("read_routine", {"program": program, "routine": routine})

    @mcp.tool
    def find_tag_references(tag: str) -> list:
        """Find rungs that mention a tag. Read only."""
        return gateway.call("find_tag_references", {"tag": tag})

    @mcp.tool
    def list_live_tags() -> dict:
        """List tags and the last recorded value. Read only."""
        return gateway.call("list_live_tags", {})

    @mcp.tool
    def read_live_tags(tags: list[str] | None = None) -> dict:
        """Read current tag values from the configured driver. Read only."""
        return gateway.call("read_live_tags", {"tags": tags})

    @mcp.tool
    def query_tag_history(tag: str = "", minutes: int = 30) -> dict:
        """Query the local historian for one tag and a time window. Read only."""
        return gateway.call("query_tag_history", {"tag": tag, "minutes": minutes})

    mcp.run()
