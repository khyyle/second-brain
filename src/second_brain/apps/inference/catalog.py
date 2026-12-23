"""Pinned model artifacts and their runtime requirements."""

from dataclasses import dataclass
from typing import Literal

ModelPurpose = Literal["generation", "embedding"]


@dataclass(frozen=True)
class ModelArtifact:
    """One file in a pinned Hugging Face snapshot, with its digest and byte size."""

    title: str
    repository: str
    revision: str
    filename: str
    sha256: str
    size: int


@dataclass(frozen=True)
class LocalModel(ModelArtifact):
    """A GGUF file plus its HTTP alias, worker role and runtime context budget."""

    name: str
    purpose: ModelPurpose
    context_tokens: int


@dataclass(frozen=True)
class EmbeddingModel(LocalModel):
    """The output width is required for both response validation and vector storage."""

    dimensions: int


GENERATION_MODEL = LocalModel(
    name="gemma4:12b",
    title="Gemma 4 12B",
    purpose="generation",
    repository="ggml-org/gemma-4-12B-it-GGUF",
    revision="202658970530b31541cd0b645a9c198bed2a615e",
    filename="gemma-4-12B-it-Q4_0.gguf",
    sha256="3712b9bd32cae83a22f67ee7a4466d8d7a4f21646ac8a07d19bf9418e8767a70",
    size=7219673216,
    context_tokens=8192,
)

EMBEDDING_MODEL = EmbeddingModel(
    name="nomic-embed-text",
    title="Nomic Embed Text v1.5",
    purpose="embedding",
    repository="nomic-ai/nomic-embed-text-v1.5-GGUF",
    revision="0188c9bf409793f810680a5a431e7b899c46104c",
    filename="nomic-embed-text-v1.5.f16.gguf",
    sha256="f7af6f66802f4df86eda10fe9bbcfc75c39562bed48ef6ace719a251cf1c2fdb",
    size=274290560,
    context_tokens=2048,
    dimensions=768,
)

MODELS_BY_PURPOSE = {model.purpose: model for model in (GENERATION_MODEL, EMBEDDING_MODEL)}
