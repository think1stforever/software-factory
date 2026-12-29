from __future__ import annotations

from typing import Any

HYDROGEN = "github-copilot/gemini-4-hydrogen"
NEON = "github-copilot/gemini-4-neon"
SOL = "github-copilot/gpt-6.2-sol"
TERRA = "github-copilot/gpt-6.1-terra"
OPUS = "github-copilot/claude-opus-5.5"
DEFAULT_ALLOWED_WORKERS = [
    {"model": HYDROGEN, "thinking": ["medium", "high", "xhigh"]},
    {"model": NEON, "thinking": ["high", "xhigh"]},
    {"model": SOL, "thinking": ["medium", "high", "xhigh"]},
    {"model": TERRA, "thinking": ["high"]},
]
DEFAULT_ALLOWED_REVIEWERS = [
    {"model": selector, "thinking": ["high", "xhigh"]}
    for selector in (HYDROGEN, NEON, SOL)
]
FORBIDDEN_MODELS = {"gpt-6-luna", "gpt-6-astra", "gpt-6.1-sol", "gpt-5.6-luna", "claude-haiku-5.5"}


def model_id(selector: str) -> str:
    return selector.rsplit("/", 1)[-1].lower()


def forbidden_model_ids(model_cfg: dict[str, Any]) -> set[str]:
    return FORBIDDEN_MODELS | {model_id(selector) for selector in model_cfg.get("forbidden_models", [])}


def is_model_allowed(model: str, thinking: str, allowed_models: list[dict[str, Any]]) -> bool:
    for entry in allowed_models:
        if entry.get("model") != model:
            continue
        levels = entry.get("thinking", [])
        if isinstance(levels, str):
            levels = [levels]
        if isinstance(levels, list) and thinking in levels:
            return True
    return False
