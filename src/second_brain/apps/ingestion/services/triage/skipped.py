"""Holding folder under raw/ for skipped sources.

Skipped chats stay here so they can be restored until a fully successful
build finalizes the curation and clears the folder.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

SKIPPED_DIRNAME = ".skipped"


def purge_skipped(raw_dir: Path) -> None:
    """Permanently remove the skipped-source holding folder.

    Leaves triage decisions intact. Missing folders are a no-op; filesystem failures
    are logged and do not propagate.

    Parameters
    ----------
    raw_dir: Path
        The raw output directory containing the holding folder.

    Returns
    -------
    None
    """
    skipped_dir = raw_dir / SKIPPED_DIRNAME
    if not skipped_dir.exists():
        return
    try:
        shutil.rmtree(skipped_dir)
    except OSError as e:
        logger.warning("Could not purge skipped folder: %s", e)
