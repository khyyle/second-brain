"""Django ORM manifest for tracking file ingestion state and deduplication."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from django.db import transaction
from django.db.models import Count, QuerySet
from django.utils import timezone

from second_brain.apps.ingestion.models import PageCache
from second_brain.apps.ingestion.services.triage.skipped import SKIPPED_DIRNAME
from second_brain.apps.library.models import Source
from second_brain.django_config.paths import get_vault_paths
from second_brain.file_hashing import hash_file


def managed_imports() -> QuerySet[Source]:
    """
    Return all source records whose file paths are under the active vault's drops/ directory.

    This includes every ingestion status, even after the drop file has been removed.
    """
    return Source.objects.filter(file_path__startswith=f"{get_vault_paths().drops_dir}/")


def has_active_imports() -> bool:
    """Return whether the vault has any queued or in-progress file imports."""
    return managed_imports().filter(status__in=["pending", "processing"]).exists()


def raw_output_exists(raw_dir: Path, raw_output: str | None) -> bool:
    """Check for a parsed output, including sources held in the skipped folder.

    Parameters
    ----------
    raw_dir: Path
        Root of the parsed source tree.
    raw_output: str | None
        Output path recorded in the manifest.

    Returns
    -------
    bool
        Whether the parsed source is still available.
    """
    if not raw_output:
        return False
    return (raw_dir / raw_output).exists() or (raw_dir / SKIPPED_DIRNAME / raw_output).exists()


@dataclass(frozen=True)
class ManifestEntry:
    """Read-only snapshot of a manifest row for external consumption."""

    file_path: str
    sha256: str
    source_type: str
    status: str  # pending | processing | complete | duplicate | failed | removed
    parse_lane: str | None
    raw_output_path: str | None
    ingested_at: str
    updated_at: str
    content_hash: str | None = None
    origin_path: str | None = None
    origin_sha256: str | None = None


@dataclass(frozen=True)
class CachedPage:
    """A previously OCR'd page, keyed by the SHA-256 of its rendered PNG."""

    page_hash: str
    parse_lane: str
    raw_markdown: str
    parsed_at: str


class Manifest:
    """Store ingestion records and cached pages in Django's configured database."""

    def get_ingest_failures(self) -> dict[str, str]:
        """Return each failed file that has a recorded reason.

        Returns
        -------
        dict[str, str]
            Absolute file path mapped to why its last ingest failed.
        """
        return dict(
            Source.objects.filter(status="failed", error__isnull=False).values_list(
                "file_path", "error"
            )
        )

    def get_entry(self, file_path: Path) -> ManifestEntry | None:
        """Look up a single file's manifest record.

        Parameters
        ----------
        file_path: Path
            File to look up.

        Returns
        -------
        ManifestEntry | None
            The entry if tracked, otherwise ``None``.
        """
        row = Source.objects.filter(pk=str(file_path)).first()
        return _row_to_entry(row) if row is not None else None

    def get_origin_copy(self, origin_path: Path) -> ManifestEntry | None:
        """Find the managed copy of a watched original.

        Parameters
        ----------
        origin_path: Path
            Absolute path of the watched original.

        Returns
        -------
        ManifestEntry | None
            The copy's current ingestion record, if one exists.
        """
        row = Source.objects.filter(origin_path=str(origin_path)).first()
        return _row_to_entry(row) if row is not None else None

    def record_pending(
        self,
        file_path: Path,
        source_type: str,
        *,
        origin_path: Path | None = None,
        sha256: str | None = None,
    ) -> Source:
        """Queue a version in drops/, retaining any existing parsed-output association.

        Parameters
        ----------
        file_path: Path
            Path to the vault copy.
        source_type: str
            Lane used to parse the input.
        origin_path: Path | None
            Path to the original file. If supplied, the original and the drop
            share the new hash. Otherwise the original's stored hash is unchanged.
        sha256: str | None
            Hash of the dropped bytes, if already computed during discovery.

        Returns
        -------
        Source
            The pending row for this version.

        Notes
        -----
        The database transaction does not protect the file. The imports lock
        keeps other import operations from replacing the copy between hashing
        and recording it.
        """
        now = timezone.now()
        values = {
            "sha256": sha256 or hash_file(file_path),
            "source_type": source_type,
            "status": "pending",
            "error": None,
            "updated_at": now,
        }
        created = {"ingested_at": now}
        with transaction.atomic():
            if origin_path is not None:
                values.update(origin_path=str(origin_path), origin_sha256=values["sha256"])
                # Older vaults keyed the row by original path instead of drop path.
                legacy = Source.objects.filter(pk=str(origin_path)).first()
                if legacy is not None:
                    created.update(
                        parse_lane=legacy.parse_lane,
                        raw_output=legacy.raw_output,
                        content_hash=legacy.content_hash,
                    )
                    legacy.delete()
            row, _ = Source.objects.update_or_create(
                pk=str(file_path), defaults=values, create_defaults={**values, **created}
            )
        return row

    def source_stems(self, source_type: str) -> set[str]:
        """Return source names reserved by manifest records.

        Parameters
        ----------
        source_type: str
            Source lane to search.

        Returns
        -------
        set[str]
            Case-insensitive stems, including copies whose parsed output is gone.
        """
        return {
            Path(path).stem.casefold()
            for path in Source.objects.filter(source_type=source_type).values_list(
                "file_path", flat=True
            )
        }

    def get_content_hash(self, file_path: Path) -> str | None:
        """Return the post-OCR content hash recorded for a file, if any.

        Parameters
        ----------
        file_path: Path
            File to look up.

        Returns
        -------
        str | None
            The previously stored assembled-markdown SHA-256, or
            ``None`` when the file has never been processed or was
            stored before content-hash tracking existed.
        """
        return (
            Source.objects.filter(pk=str(file_path)).values_list("content_hash", flat=True).first()
        )

    def remove_entries(self, file_paths: list[Path]) -> int:
        """Delete manifest rows for the given source paths.

        Parameters
        ----------
        file_paths: list[Path]
            Paths identifying the rows to delete. The files themselves are untouched.

        Returns
        -------
        int
            Number of rows deleted.
        """
        return Source.objects.filter(pk__in=[str(path) for path in file_paths]).delete()[0]

    def count_by_status(self) -> dict[str, int]:
        """Aggregate manifest entries by status.

        Returns
        -------
        dict[str, int]
            Mapping of status label to count.
        """
        return dict(
            Source.objects.values("status")
            .annotate(total=Count("pk"))
            .values_list("status", "total")
        )

    def get_cached_page(self, page_hash: str) -> CachedPage | None:
        """Look up a previously OCR'd page by its rendered-PNG hash.

        Parameters
        ----------
        page_hash: str
            SHA-256 of the page's rendered PNG bytes at ``RENDER_DPI``.

        Returns
        -------
        CachedPage | None
            The cached parse output for this page, or ``None`` on miss.
        """
        row = PageCache.objects.filter(pk=page_hash).first()
        if row is None:
            return None
        return CachedPage(
            row.page_hash, row.parse_lane, row.raw_markdown, row.parsed_at.isoformat()
        )

    def put_cached_page(
        self,
        page_hash: str,
        parse_lane: str,
        raw_markdown: str,
    ) -> None:
        """Store a freshly OCR'd page so future occurrences hit the cache.

        Parameters
        ----------
        page_hash: str
            SHA-256 of the page's rendered PNG bytes.
        parse_lane: str
            Parser used for this page (e.g. `"ocr"`).
        raw_markdown: str
            Markdown extracted by the parser for this single page.

        Returns
        -------
        None
        """
        PageCache.objects.update_or_create(
            pk=page_hash,
            defaults={
                "parse_lane": parse_lane,
                "raw_markdown": raw_markdown,
                "parsed_at": timezone.now(),
            },
        )

    def page_cache_size(self) -> int:
        """Count cached page results.

        Returns
        -------
        int
            Number of rows in the page cache.
        """
        return PageCache.objects.count()


def _row_to_entry(row: Source) -> ManifestEntry:
    """Convert a Django ORM manifest row to a :class:`ManifestEntry`."""
    return ManifestEntry(
        file_path=row.file_path,
        sha256=row.sha256,
        source_type=row.source_type,
        status=row.status,
        parse_lane=row.parse_lane,
        raw_output_path=row.raw_output,
        ingested_at=row.ingested_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
        content_hash=row.content_hash,
        origin_path=row.origin_path,
        origin_sha256=row.origin_sha256,
    )
