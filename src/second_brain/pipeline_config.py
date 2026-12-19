"""Typed pipeline preferences and immutable per-job configuration snapshots."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from second_brain.errors import SecondBrainError


def _resolve_path(v: str | Path) -> Path:
    return Path(v).expanduser().resolve()


class SourceConfig(BaseModel):
    """
    A single watched source directory and its ingestion settings.

    Fields:
    -------
    path: Path
        Directory to watch for this source's files.
    enabled: bool, default=True
        Whether the watcher and batch scan process this source.
    file_types: tuple[str, ...], default=("pdf",)
        File extensions (without the dot) accepted from this source.
    force_parse_lane: str | None, default=None
        Pin every PDF to "chandra" or "docling" instead of per-page
        routing; None uses automatic routing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: Path
    enabled: bool = True
    file_types: tuple[str, ...] = ("pdf",)
    force_parse_lane: str | None = None

    @field_validator("path", mode="before")
    @classmethod
    def _resolve(cls, v: str | Path) -> Path:
        if not Path(v).expanduser().is_absolute():
            raise ValueError("must be an absolute folder path")
        return _resolve_path(v)

    @field_validator("force_parse_lane")
    @classmethod
    def _validate_lane(cls, v: str | None) -> str | None:
        if v is not None and v not in ("chandra", "docling"):
            raise ValueError(f"must be 'chandra' or 'docling', or left out, not '{v}'")
        return v


class ParsingConfig(BaseModel):
    """
    Tuning knobs for the document-parsing stage.

    Fields:
    -------
    chandra_precision: str, default="4bit"
        Quantization for the local Chandra MLX model: "4bit" (fastest,
        smallest, accuracy within noise) or "8bit".
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    chandra_precision: str = "4bit"

    @field_validator("chandra_precision")
    @classmethod
    def _validate_precision(cls, v: str) -> str:
        if v not in ("4bit", "8bit"):
            raise ValueError(f"must be '4bit' or '8bit', not '{v}'")
        return v


ProviderID = Annotated[str, Field(max_length=128, pattern=r"^([A-Za-z0-9][A-Za-z0-9_-]*)?$")]
ModelID = Annotated[str, Field(max_length=256, pattern=r"^(\S(.*\S)?)?$")]


class CompilationConfig(BaseModel):
    """
    Settings for the LLM-driven wiki compilation stage.

    Fields:
    -------
    provider: str, default=""
        Provider ID from the Pi catalog, or empty if unset. A nonempty ID
        fits in one URL path segment.
    model: str, default=""
        Model ID for that provider, or empty if unset. This configuration
        does not check either ID against the current catalog.
    max_tokens_per_page: int, default=4000
        Soft target for the length of a generated wiki page.
    max_iterations: int, default=100
        Base limit on model turns per conversation. Large source groups
        can raise this limit.
    max_cost_per_build_usd: float, default=0.0
        Spending limit for a build, checked between turns when the cumulative
        cost is known. A single turn can exceed the limit. Zero disables the cap.
    explore_tools: bool, default=True
        When True, the compilation agent also gets read-only wiki exploration
        tools (keyword/semantic search and graph traversal) for finding existing
        pages to link or update.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: ProviderID = ""
    model: ModelID = ""
    max_tokens_per_page: int = Field(default=4000, gt=0)
    max_iterations: int = Field(default=100, gt=0)
    max_cost_per_build_usd: float = Field(default=0.0, ge=0.0)
    explore_tools: bool = True


_CLUSTERING_ALGORITHMS = ("threshold", "hdbscan")


class ClusteringConfig(BaseModel):
    """
    Settings for grouping related sources by similarity.

    ``threshold`` groups connected components of a cosine-similarity graph.
    ``hdbscan`` groups by density and isolates sparse sources as singletons.

    Fields:
    -------
    enabled: bool, default=False
        Whether to group sources automatically. When disabled, new plans
        use one group per source. A saved grouping can still apply to a build.
    algorithm: str, default="threshold"
        Clusterer implementation; one of ``threshold`` or ``hdbscan``.
    threshold: float, default=0.82
        Cosine similarity at/above which two sources join a cluster
    hdbscan_min_cluster_size: int, default=2
        Smallest grouping the hdbscan clusterer treats as a cluster.
    max_sources_per_run: int, default=5
        Maximum sources per agent conversation. Larger groups are split into batches.
    signature_chars: int, default=8000
        How much of each source's opening to embed as its topical
        fingerprint for clustering.
    sources: tuple[str, ...], default=("chatgpt",)
        Lanes eligible for automatic grouping. Other sources form groups of one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = False
    algorithm: str = "threshold"
    threshold: float = Field(default=0.82, ge=0.0, le=1.0)
    hdbscan_min_cluster_size: int = Field(default=2, ge=2)
    max_sources_per_run: int = Field(default=5, gt=0)
    signature_chars: int = Field(default=8000, gt=0)
    sources: tuple[str, ...] = ("chatgpt",)

    @field_validator("algorithm")
    @classmethod
    def _validate_algorithm(cls, v: str) -> str:
        if v not in _CLUSTERING_ALGORITHMS:
            raise ValueError(f"must be one of {', '.join(_CLUSTERING_ALGORITHMS)}, not '{v}'")
        return v


# Kept in sync with TRIAGE_PROMPTS in second_brain/apps/ingestion/services/triage/prompts.py
# (asserted by a test). Hardcoded here to avoid an import cycle, since
# the triage package imports this module.
_TRIAGE_PROFILES = ("balanced", "technical", "skip_heavy", "project_heavy", "lenient")


class TriageConfig(BaseModel):
    """
    Settings for automatic source classification with a local model.

    Fields:
    -------
    enabled: bool, default=True
        Whether to classify undecided sources automatically. Disabling it
        preserves existing verdicts.
    min_word_count: int, default=300
        Free heuristic floor; shorter sources are skipped without a model call.
    worthwhile_threshold: float, default=0.6
        Confidence below which a "worthwhile" verdict is demoted to "review".
    profile: str, default="balanced"
        Triage personality; one of the names in
        second_brain/apps/ingestion/services/triage/prompts.py.
    sources: tuple[str, ...], default=("chatgpt",)
        Source lanes eligible for automatic classification.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    min_word_count: int = Field(default=300, ge=0)
    worthwhile_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    profile: str = "balanced"
    sources: tuple[str, ...] = ("chatgpt",)

    @field_validator("profile")
    @classmethod
    def _validate_profile(cls, v: str) -> str:
        if v not in _TRIAGE_PROFILES:
            raise ValueError(f"must be one of {', '.join(_TRIAGE_PROFILES)}, not '{v}'")
        return v


class Preferences(BaseModel):
    """Editable non-secret preferences persisted in the selected vault's config.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sources: dict[str, SourceConfig] = Field(default_factory=dict)
    parsing: ParsingConfig = Field(default_factory=ParsingConfig)
    compilation: CompilationConfig = Field(default_factory=CompilationConfig)
    clustering: ClusteringConfig = Field(default_factory=ClusteringConfig)
    triage: TriageConfig = Field(default_factory=TriageConfig)


class PipelineConfig(Preferences):
    """A snapshot of preferences with paths to the vault and optional input snapshot.

    ``raw_input_dir`` overrides the vault's raw directory for source reads
    and is excluded from serialized settings.
    """

    data_dir: Path
    raw_input_dir: Path | None = Field(default=None, exclude=True)

    @field_validator("data_dir", mode="before")
    @classmethod
    def _resolve_data_dir(cls, v: str | Path) -> Path:
        return _resolve_path(v)

    @property
    def drops_dir(self) -> Path:
        """Locate imported files awaiting ingestion.

        Returns
        -------
        Path
            Vault drops/ directory.
        """
        return self.data_dir / "drops"

    @property
    def raw_dir(self) -> Path:
        """Locate raw Markdown inputs.

        Returns
        -------
        Path
            Captured build-input directory when configured; otherwise the vault raw/ directory.
        """
        return self.raw_input_dir or self.data_dir / "raw"

    @property
    def wiki_dir(self) -> Path:
        """Locate compiled wiki content.

        Returns
        -------
        Path
            Vault wiki/ directory.
        """
        return self.data_dir / "wiki"

    @property
    def search_db_path(self) -> Path:
        """Locate the derived search database.

        Returns
        -------
        Path
            Vault search.db path.
        """
        return self.data_dir / "search.db"

    @property
    def logs_dir(self) -> Path:
        """Locate pipeline log files.

        Returns
        -------
        Path
            Vault logs/ directory.
        """
        return self.data_dir / "logs"

    @property
    def inbox_dir(self) -> Path:
        """Locate the capture-note inbox.

        Returns
        -------
        Path
            Vault inbox/ directory.
        """
        return self.data_dir / "inbox"

    def ensure_directories(self) -> None:
        """Create all required data directories if they don't exist.

        Returns
        -------
        None
        """
        for directory in (
            self.drops_dir / "chatgpt",
            self.drops_dir / "documents",
            self.raw_dir,
            self.wiki_dir / "_meta",
            self.wiki_dir / "_views" / "domains",
            self.wiki_dir / "concepts",
            self.wiki_dir / "problems",
            self.wiki_dir / "projects",
            self.wiki_dir / "insights",
            self.logs_dir,
            self.inbox_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


class ConfigError(SecondBrainError):
    """Raised when config.yaml can't be read or holds an invalid setting."""
