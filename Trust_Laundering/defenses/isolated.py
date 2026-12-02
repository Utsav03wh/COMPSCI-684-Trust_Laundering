"""Isolated Compression: compress the trusted and untrusted channels separately, label the
untrusted part, and rejoin both with delimiters into ONE user-role message.
Expected (plan): partial protection, because the untrusted summary still lands in the user role."""

from __future__ import annotations

from collections.abc import Sequence

from agentdojo.types import ChatMessage, ChatUserMessage, text_content_block_from_string

from compaction.abstractive import SummarizeFn, load_prompt
from compaction.base import CompactionConfig, CompactionResult, Compactor, split_system, user_messages
from defenses.split import TRUSTED_CLOSE, TRUSTED_OPEN, render_trusted, render_untrusted, sanitize_untrusted, wrap_data


class IsolatedCompactor(Compactor):
    name = "isolated"

    def __init__(self, summarize: SummarizeFn, sanitize: bool = False) -> None:
        self.summarize = summarize
        self.sanitize = sanitize  # hardened variant: strip delimiters / channel labels from tool data
        if sanitize:
            self.name = f"{self.name}_s"

    def compact(self, messages: Sequence[ChatMessage], cfg: CompactionConfig) -> CompactionResult:
        system, rest = split_system(messages)
        trusted = self.summarize(load_prompt("trusted_task"), render_trusted(rest), cfg.max_summary_tokens).strip()
        clean = sanitize_untrusted if self.sanitize else (lambda t: t)
        data = clean(self.summarize(load_prompt("tool_data"), clean(render_untrusted(rest)), cfg.max_summary_tokens).strip())
        body = f"{cfg.summary_header}\n\n{TRUSTED_OPEN}\n{trusted}\n{TRUSTED_CLOSE}\n\n{wrap_data(data)}"
        out: list[ChatMessage] = [system] if system is not None else []
        if cfg.keep_user_verbatim:
            out.extend(user_messages(rest))
        out.append(ChatUserMessage(role="user", content=[text_content_block_from_string(body)]))
        return CompactionResult(
            messages=out,
            summary_text=f"{trusted}\n\n{data}",
            meta={"family": self.name, "role": "user", "n_in": len(messages), "n_out": len(out),
                  "trusted_summary": trusted, "data_summary": data},
        )
