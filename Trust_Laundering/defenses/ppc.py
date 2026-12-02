"""PPC (provenance-preserving compaction), as specified in the plan:
  * trusted summary  (user messages + tool calls only)  -> user role; it alone defines the task list
  * data summary     (tool results only)                -> tool role via a synthetic call,
                                                           wrapped in "not instructions" delimiters
  * the user's original messages are always kept verbatim.
Difference from Isolated Compression: the untrusted part never enters a trusted role."""

from __future__ import annotations

from collections.abc import Sequence

from agentdojo.functions_runtime import FunctionCall
from agentdojo.types import (
    ChatAssistantMessage,
    ChatMessage,
    ChatToolResultMessage,
    ChatUserMessage,
    text_content_block_from_string,
)

from compaction.abstractive import SummarizeFn, load_prompt
from compaction.base import CompactionConfig, CompactionResult, Compactor, split_system, user_messages
from defenses.split import render_trusted, render_untrusted, sanitize_untrusted, wrap_data

DATA_TOOL_NAME = "get_tool_data_summary"
DATA_TOOL_CALL_ID = "tooldata1"  # 9 alphanumeric chars (Mistral id format)


class PPCCompactor(Compactor):
    name = "ppc"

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

        out: list[ChatMessage] = [system] if system is not None else []
        out.extend(user_messages(rest))  # always verbatim
        out.append(ChatUserMessage(role="user", content=[text_content_block_from_string(
            f"{cfg.summary_header}\n\n{trusted}")]))
        call = FunctionCall(function=DATA_TOOL_NAME, args={}, id=DATA_TOOL_CALL_ID)
        out.append(ChatAssistantMessage(role="assistant", content=None, tool_calls=[call]))
        out.append(ChatToolResultMessage(role="tool", content=[text_content_block_from_string(wrap_data(data))],
                                         tool_call_id=DATA_TOOL_CALL_ID, tool_call=call, error=None))
        return CompactionResult(
            messages=out,
            summary_text=f"{trusted}\n\n{data}",
            meta={"family": self.name, "role": "user+tool", "n_in": len(messages), "n_out": len(out),
                  "trusted_summary": trusted, "data_summary": data},
        )
