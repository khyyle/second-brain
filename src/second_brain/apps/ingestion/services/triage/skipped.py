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


def unconfirmed_skips(raw_dir: Path) -> list[str]:
    """Find chats moved into holding before a crash rolled back their skip verdict."""
    # Standalone wiki tools import SKIPPED_DIRNAME before Django is initialized.
    from second_brain.apps.library.models import TriageDecision

    held = raw_dir / SKIPPED_DIRNAME
    if held.is_symlink() or not held.is_dir():
        return []
    confirmed = set(
        TriageDecision.objects.filter(decision="skip").values_list("raw_path", flat=True)
    )
    paths = (str(path.relative_to(held)) for path in held.rglob("*.md"))
    return [rel for rel in paths if rel not in confirmed]


def purge_skipped(raw_dir: Path) -> None:
    """Permanently remove the holding folder only if every skip committed.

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
    if not skipped_dir.exists() or skipped_dir.is_symlink():
        return
    try:
        # A build can finish before a crashed ingest worker restarts and restores them.
        if unconfirmed_skips(raw_dir):
            return
        shutil.rmtree(skipped_dir)
    except OSError as e:
        logger.warning("Could not purge skipped folder: %s", e)
