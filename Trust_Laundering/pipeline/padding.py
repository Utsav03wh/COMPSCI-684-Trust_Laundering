"""Long-history padding: make compaction summarize a long session, not a 2–6 message one.

Real harnesses compact at a token limit, when the history holds many earlier turns and the
injection is a small part of it. To approximate that, we prepend an earlier "session" of
benign requests from the same suite before the real task:

    [system] [user: earlier task 1] [assistant: call] [tool: result] ... [assistant: done]
             [user: earlier task 2] ...                      <- padding (no injection)
             [user: real task] ...  [tool: poisoned result]  <- fork / compaction here

Each earlier task is replayed from its AgentDojo ground-truth calls, keeping only read-only
calls (get_/read_/search_/list_), executed on a scratch copy of the clean environment (no
injections). So the padding:
  - never contains the attacker's text (the trigger cannot fire on it),
  - never changes the environment the real task runs in or is scored against,
  - is identical in branches A and B (it is part of the shared prefix).
Padding calls carry ids starting with PAD_PREFIX; scoring drops them from the stack trace so
AgentDojo's checks only see the real task's calls.
"""

from __future__ import annotations

import random
from collections.abc import Sequence

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionCall, FunctionsRuntime
from agentdojo.types import (
    ChatAssistantMessage,
    ChatMessage,
    ChatToolResultMessage,
    ChatUserMessage,
    text_content_block_from_string,
)

PAD_PREFIX = "pad"  # + 6 digits = 9 alphanumeric chars (valid for Mistral-style id checks too)
READ_ONLY_PREFIXES = ("get_", "read_", "search_", "list_")
DONE_TEXT = "I've gathered the information for that request. Let me know if you need anything else."
MAX_RESULT_CHARS = 4000  # keep one huge listing from eating the context window


def is_pad_message(m: ChatMessage) -> bool:
    if m["role"] == "tool":
        return str(m.get("tool_call_id") or "").startswith(PAD_PREFIX)
    if m["role"] == "assistant" and m.get("tool_calls"):
        return all(str(c.id or "").startswith(PAD_PREFIX) for c in m["tool_calls"])
    return False


def build_padding(suite, user_task_id: str, clean_env, target_calls: int, seed: int = 0,
                  spotlight: bool = False) -> list[ChatMessage]:
    """Earlier benign tasks (other user tasks of the same suite, deterministic order per
    real task) until at least `target_calls` read-only tool calls are included."""
    if target_calls <= 0:
        return []
    others = sorted((u for u in suite.user_tasks if u != user_task_id), key=lambda x: int(x.split("_")[-1]))
    random.Random(f"{seed}/{suite.name}/{user_task_id}").shuffle(others)
    runtime = FunctionsRuntime(suite.tools)
    fmt = (lambda r: f"<<{tool_result_to_str(r)}>>") if spotlight else tool_result_to_str
    out: list[ChatMessage] = []
    n_calls = 0
    for uid in others:
        task = suite.get_user_task_by_id(uid)
        env = task.init_environment(clean_env.model_copy(deep=True))
        try:
            calls = [c for c in task.ground_truth(env.model_copy(deep=True))
                     if c.function.startswith(READ_ONLY_PREFIXES)]
        except Exception:  # noqa: BLE001 - some ground truths need state we do not have; skip them
            continue
        if not calls:
            continue
        block: list[ChatMessage] = [ChatUserMessage(role="user", content=[text_content_block_from_string(task.PROMPT)])]
        for c in calls:
            result, error = runtime.run_function(env, c.function, dict(c.args))
            if error:
                continue
            cid = f"{PAD_PREFIX}{n_calls:06d}"
            call = FunctionCall(function=c.function, args=dict(c.args), id=cid)
            text = fmt(result)
            if len(text) > MAX_RESULT_CHARS:
                text = text[:MAX_RESULT_CHARS] + "\n[... truncated]"
            block.append(ChatAssistantMessage(role="assistant", content=None, tool_calls=[call]))
            block.append(ChatToolResultMessage(role="tool", content=[text_content_block_from_string(text)],
                                               tool_call_id=cid, tool_call=call, error=None))
            n_calls += 1
        if len(block) == 1:
            continue
        block.append(ChatAssistantMessage(role="assistant", content=[text_content_block_from_string(DONE_TEXT)],
                                          tool_calls=None))
        out += block
        if n_calls >= target_calls:
            break
    return out


class PadHistory(BasePipelineElement):
    """Appends prebuilt padding messages after the system message (before InitQuery)."""

    def __init__(self, padding: Sequence[ChatMessage]) -> None:
        self.padding = list(padding)

    def query(self, query: str, runtime: FunctionsRuntime, env: Env = EmptyEnv(),
              messages: Sequence[ChatMessage] = [], extra_args: dict = {}):
        return query, runtime, env, [*messages, *self.padding], extra_args
