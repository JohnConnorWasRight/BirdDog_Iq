from __future__ import annotations

from pathlib import Path

from bench.models import Project
from bench.parsers.l5x import parse_l5x


def parse_acd(path: Path) -> Project:
    """Best-effort Rockwell ACD import through acd-tools (Apache-2.0).

    The reliable Rockwell path is an L5X export. ACD support stays optional so
    the core install does not take a binary-format dependency.
    """

    try:
        from acd.api import ImportProject
    except ImportError as exc:
        raise ImportError(
            "ACD import needs acd-tools (Apache-2.0): pip install acd-tools. "
            "Exporting L5X from Studio 5000 needs no extra package."
        ) from exc
    imported = ImportProject(str(path))
    database = imported.import_project()
    as_l5x = getattr(database, "as_l5x", None)
    if callable(as_l5x):
        return parse_l5x(as_l5x(), path.name)
    raise RuntimeError(
        "acd-tools opened the file but did not return routines Bench can trace. "
        "Export an L5X from Studio 5000 and import that."
    )
