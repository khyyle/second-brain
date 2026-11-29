"""User-editable settings and public catalog entries; secrets are write-only."""

from typing import Literal

from ninja import Schema
from pydantic import ConfigDict, Field, SecretStr

from second_brain.pipeline_config import (
    ClusteringConfig,
    CompilationConfig,
    ModelID,
    ParsingConfig,
    ProviderID,
    SourceConfig,
    TriageConfig,
)


class CompilationUpdate(Schema):
    """Partial fields. Settings saves the provider; the Build tab saves that provider's model."""

    model_config = ConfigDict(extra="forbid")
    provider: ProviderID | None = None
    model: ModelID | None = None
    max_tokens_per_page: int | None = None
    max_iterations: int | None = None
    max_cost_per_build_usd: float | None = None
    explore_tools: bool | None = None


class SettingsPatchIn(Schema):
    model_config = ConfigDict(extra="forbid")
    sources: dict[str, SourceConfig] | None = None
    parsing: ParsingConfig | None = None
    compilation: CompilationUpdate | None = None
    clustering: ClusteringConfig | None = None
    triage: TriageConfig | None = None

    def changes(self) -> dict[str, object]:
        """Pass only explicitly supplied fields to the preferences service."""
        return self.model_dump(mode="json", exclude_unset=True)


class SourceSettingsOut(Schema):
    path: str
    enabled: bool
    file_types: list[str]
    force_parse_lane: str | None

    @staticmethod
    def resolve_path(source: SourceConfig) -> str:
        return str(source.path)


class SettingsOut(Schema):
    sources: dict[str, SourceSettingsOut]
    parsing: ParsingConfig
    compilation: CompilationConfig
    clustering: ClusteringConfig
    triage: TriageConfig


class WatchedFolder(Schema):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[\w-]+$", max_length=100)
    path: str
    enabled: bool = True
    file_types: list[str] = Field(default_factory=lambda: ["pdf", "md", "txt"])
    force_parse_lane: str | None = None


class ModelChoiceResponse(Schema):
    id: str
    name: str


class Catalog(Schema):
    file_types: list[str]
    triage_profiles: list[str]
    clustering_algorithms: list[str]


class ConnectionStatus(Schema):
    connected: bool


class LoginRequest(Schema):
    method: Literal["api_key", "oauth"]


class LoginStarted(Schema):
    login_id: str


class LoginAnswer(Schema):
    prompt_id: int = Field(strict=True, gt=0)
    answer: SecretStr
