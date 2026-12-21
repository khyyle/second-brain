"""Pinned LightOnOCR-3 4B MLX files. Never fetch the repository's full-precision root."""

from pathlib import Path

from second_brain.apps.inference.catalog import ModelArtifact
from second_brain.apps.inference.services.model_files import ModelFiles
from second_brain.pipeline_config import OCRPrecision

REPOSITORY = "prithivMLmods/LightOnOCR-3-4B-MLX"
REVISION = "e93084acf44a380776866b23b122f48fe47cab7f"

# Relative filename, bytes and SHA-256. Both quantizations use the same processor.
_COMMON = [
    (
        "chat_template.jinja",
        7759,
        "d5ddb788d5f3df12e32244954037eb535409d24eeb48c2429d7588af4e7b69a7",
    ),
    (
        "generation_config.json",
        204,
        "8ce51af0baac298c116b7db144efe1ebd78b0b792d084002634fd3ed63f4d515",
    ),
    (
        "preprocessor_config.json",
        390,
        "27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516",
    ),
    (
        "processor_config.json",
        992,
        "361048fbb4d3ef01e74b60884904599bcc5224fc57f867fcb2f7141d48bf76c3",
    ),
    (
        "tokenizer.json",
        19989339,
        "a5cd9732badce41de57e6efce8302930ded1c1188c5f81feb2bd6c24c4a1941f",
    ),
    (
        "tokenizer_config.json",
        1190,
        "7d884d6eaf8142a3343a933ca5ab6ccc2fa93d52591cdbbe2ea33559bb2b503a",
    ),
    ("vocab.json", 6722759, "ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003"),
]
_VARIANTS = {
    "4bit": [
        ("config.json", 3871, "d18f2fb6ba9d0063a50db2510cefce5e5ec2e19313b5141779b48dd7c56c37b2"),
        (
            "model.safetensors.index.json",
            101944,
            "840634e215ba74eb1ff53c03660b82443d249845884910e87b1a99a258225951",
        ),
        (
            "model.safetensors",
            3034299525,
            "a20c65d4fe2a9feec09e3cb38c5889575ab4058b86ed7fb4aa132205eaaa780e",
        ),
    ],
    "8bit": [
        ("config.json", 3871, "c30af3d2604e023294f6ea220336fc65a947be61fe889c9005ffa687d163b10a"),
        (
            "model.safetensors.index.json",
            101944,
            "b2509109dd795a3aa81bc12778b26685b492c7e3358a9340e96d4ec915d90e16",
        ),
        (
            "model.safetensors",
            5136694631,
            "69865211678f2520fa99de033fd4e802e461b02abfe98fd5391de59de74e2b42",
        ),
    ],
}


def ensure_snapshot(precision: OCRPrecision) -> Path:
    """Return the selected Hub snapshot subdirectory after verifying all its files."""
    files = ModelFiles()
    for name, size, digest in _COMMON + _VARIANTS[precision]:
        path = files.ensure(
            ModelArtifact(
                title=f"LightOnOCR-3 4B {precision} ({name})",
                repository=REPOSITORY,
                revision=REVISION,
                filename=f"{precision}/{name}",
                size=size,
                sha256=digest,
            )
        )
    # Keep the snapshot path: resolving the symlink would point at a single Hub blob.
    return path.parent
