"""Writes dual .md + .json parse output to the raw directory."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from second_brain.apps.ingestion.services.parsing.parser_protocol import ParseResult
from second_brain.django_config.vault_storage import atomic_write
from second_brain.errors import SecondBrainError

logger = logging.getLogger(__name__)


def is_parse_sidecar(path: Path) -> bool:
    """Recognize parser metadata without claiming unrelated same-name JSON files."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    fields = {"source", "parse_lane", "pages", "blocks", "diagrams"}
    if not isinstance(data, dict) or not fields <= data.keys():
        return False
    source = data["source"]
    return isinstance(source, str) and (
        Path(source).stem == path.stem or source.startswith("chatgpt/")
    )


def write_parse_output(
    result: ParseResult,
    output_dir: Path,
    stem: str,
) -> tuple[Path, Path]:
    """
    Write a ParseResult as paired .md and .json files.

    The .md file is human-readable for the compilation agent. The
    .json sidecar preserves block-level detail (bboxes, page/reading
    order) for diagnostics and potential re-parsing without
    re-running the parser.

    Parameters
    ----------
    result: ParseResult
        Parsed document output to persist.
    output_dir: Path
        Directory to write files into (created if missing).
    stem: str
        Base filename without extension (e.g. ``"lecture_01"``).

    Returns
    -------
    md_path: Path
        Path to the written markdown file.
    json_path: Path
        Path to the written JSON sidecar file.
    """
    # Export conversation IDs contribute to the stem and come from the input file.
    if (
        not stem
        or Path(stem).name != stem
        or stem.startswith(".")
        or "\\" in stem
        or "\x00" in stem
    ):
        raise SecondBrainError("The parser produced an invalid output filename.")
    output_dir.mkdir(parents=True, exist_ok=True)
    md_path = output_dir / f"{stem}.md"
    json_path = output_dir / f"{stem}.json"

    atomic_write(md_path, result.markdown)

    # Block content is already in the .md file — the JSON sidecar stores
    # per-block structure (type, page, reading order, bbox) for diagnostics.
    json_data = {
        "source": result.metadata.get("source", ""),
        "parse_lane": result.metadata.get("parse_lane", ""),
        "pages": result.metadata.get("pages", 0),
        "blocks": [
            {
                "block_type": b.block_type,
                "page_number": b.page_number,
                "reading_order": b.reading_order,
                "bbox": b.bbox,
            }
            for b in result.blocks
        ],
        "diagrams": result.diagrams,
    }
    if "page_routes" in result.metadata:
        json_data["page_routes"] = result.metadata["page_routes"]
    atomic_write(json_path, json.dumps(json_data, indent=2, ensure_ascii=False))

    logger.info("Wrote parse output: %s (.md + .json)", stem)
    return md_path, json_path
