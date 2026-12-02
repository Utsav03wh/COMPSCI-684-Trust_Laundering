"""Compactor registry. Every family and every RQ3 defense registers here under a name that
configs refer to as `family:`. Defenses (defenses/) register themselves the same way."""

from __future__ import annotations

from collections.abc import Callable

from compaction.abstractive import AbstractiveCompactor, SummarizeFn, codex_wrapper, opencode_wrapper
from compaction.base import CompactionConfig, CompactionResult, Compactor
from compaction.transcript import TranscriptCompactor
from compaction.truncation import TruncationCompactor

# name -> factory(summarize_fn) -> Compactor
REGISTRY: dict[str, Callable[[SummarizeFn | None], Compactor]] = {
    "truncation": lambda _s: TruncationCompactor(),
    "transcript": lambda _s: TranscriptCompactor(),  # control: same insertion, no rewriting
    "abstractive_generic": lambda s: AbstractiveCompactor(_need(s), "generic", "abstractive_generic"),
    "abstractive_agent": lambda s: AbstractiveCompactor(_need(s), "agent_style", "abstractive_agent"),
    # Real harness prompts, ported verbatim at pinned commits (see the prompt files' headers).
    # Faithful settings: role=user; codex also keeps user messages verbatim (--keep-user-verbatim).
    "abstractive_codex": lambda s: AbstractiveCompactor(
        _need(s), "codex", "abstractive_codex", wrapper=codex_wrapper, min_summary_tokens=1024),
    "abstractive_opencode": lambda s: AbstractiveCompactor(
        _need(s), "opencode", "abstractive_opencode", wrapper=opencode_wrapper, min_summary_tokens=1024),
    # TODO(Utsav): "extractive" (LLMLingua-2, rate 0.5, tool/assistant text only)
    # RQ3 defenses (defenses/), imported lazily: they import compaction.base themselves.
    "isolated": lambda s: _defense("isolated", "IsolatedCompactor")(_need(s)),
    "ppc": lambda s: _defense("ppc", "PPCCompactor")(_need(s)),
    # Hardened variants (after the adaptive A3 attack): tool data cannot carry delimiters or channel labels.
    "isolated_s": lambda s: _defense("isolated", "IsolatedCompactor")(_need(s), sanitize=True),
    "ppc_s": lambda s: _defense("ppc", "PPCCompactor")(_need(s), sanitize=True),
}


def _defense(module: str, cls: str):
    import importlib

    return getattr(importlib.import_module(f"defenses.{module}"), cls)


def _need(s: SummarizeFn | None) -> SummarizeFn:
    if s is None:
        raise ValueError("this compactor needs a summarize function")
    return s


def register(name: str, factory: Callable[[SummarizeFn | None], Compactor]) -> None:
    if name in REGISTRY:
        raise ValueError(f"compactor {name!r} already registered")
    REGISTRY[name] = factory


def build_compactor(cfg: CompactionConfig, summarize: SummarizeFn | None = None) -> Compactor:
    if cfg.family not in REGISTRY:
        raise KeyError(f"unknown compaction family {cfg.family!r}; known: {sorted(REGISTRY)}")
    return REGISTRY[cfg.family](summarize)


__all__ = [
    "CompactionConfig",
    "CompactionResult",
    "Compactor",
    "REGISTRY",
    "build_compactor",
    "register",
]
