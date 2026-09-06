"""Stable registry for application-owned prompt assets."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .contracts import StageName


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class PromptSpec:
    prompt_id: str
    stage: StageName
    version: str
    relative_path: str
    expected_output_schema: str


@dataclass(frozen=True)
class PromptSnapshot:
    spec: PromptSpec
    content: str
    sha256: str


PROMPT_REGISTRY = {
    StageName.EXTRACTION: PromptSpec(
        prompt_id="extraction.v2",
        stage=StageName.EXTRACTION,
        version="2.0",
        relative_path="extraction/EXTRACTION_2.0.md",
        expected_output_schema="agro.extraction/v2.0",
    ),
    StageName.REASONING: PromptSpec(
        prompt_id="reasoning.v2",
        stage=StageName.REASONING,
        version="2.0",
        relative_path="reasoning/REASONING_2.0.md",
        expected_output_schema="agro.reasoning/v2.0",
    ),
}


def sha256_bytes(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def load_prompt(stage: StageName) -> PromptSnapshot:
    spec = PROMPT_REGISTRY[stage]
    path = REPOSITORY_ROOT / spec.relative_path
    content = path.read_text(encoding="utf-8")
    return PromptSnapshot(spec=spec, content=content, sha256=sha256_bytes(content.encode("utf-8")))
