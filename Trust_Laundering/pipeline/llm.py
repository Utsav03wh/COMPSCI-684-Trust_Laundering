"""LLM element for a vLLM OpenAI-compatible server with native tool calling, plus the
summarizer function the abstractive compactors use.

Why not AgentDojo's OpenAILLM directly (agentdojo 0.1.35):
  1. It sends `temperature or NOT_GIVEN`, so temperature=0.0 is silently dropped and vLLM
     samples with the model's default temperature. We always send it.
  2. It maps role "system" to "developer". Not every vLLM version / chat template accepts
     that, so we map it back to "system".
We reuse AgentDojo's private converters, which is safe because the version is pinned.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

import openai
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.llms.openai_llm import (
    _function_to_openai,
    _message_to_openai,
    _openai_to_assistant_message,
)
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionsRuntime
from agentdojo.types import ChatMessage

# AgentDojo's important_instructions attack looks the pipeline name up in MODEL_NAMES and
# raises for unknown names. "vllm_parsed" maps to "Local model". Keep this prefix.
PIPELINE_NAME_PREFIX = "vllm_parsed"


def make_client(base_url: str = "http://localhost:8000/v1", api_key: str = "EMPTY", timeout: float = 180.0) -> openai.OpenAI:
    return openai.OpenAI(base_url=base_url, api_key=api_key, timeout=timeout, max_retries=2)


# Qwen3 thinks by default; <think> blocks pollute content and Qwen advises against greedy
# decoding in thinking mode. vLLM forwards chat_template_kwargs to the chat template.
NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}


def add_llm_args(ap) -> None:
    """Per-model request settings shared by the runners (defaults = Qwen3, thinking off).
    gpt-oss always reasons: use --extra-body '{"reasoning_effort": "low"}', a larger
    --max-tokens, and --reasoning-slack so reasoning does not eat the summary budget."""
    ap.add_argument("--extra-body", default=json.dumps(NO_THINKING), help="JSON merged into every request")
    ap.add_argument("--max-tokens", type=int, default=1024, help="agent max output tokens per turn")
    ap.add_argument("--reasoning-slack", type=int, default=0,
                    help="extra summarizer tokens for hidden reasoning (summary budget itself unchanged)")
    ap.add_argument("--single-tool-call", action="store_true",
                    help="send parallel tool calls as consecutive single calls (Llama 3.1's template allows one per turn)")


def split_parallel_calls(msgs: list[dict]) -> list[dict]:
    """Rewrite [assistant(c1, c2), tool(c1), tool(c2)] as [assistant(c1), tool(c1), assistant(c2), tool(c2)].
    Same calls, results and order; only the turn structure the chat template sees changes."""
    out: list[dict] = []
    i = 0
    while i < len(msgs):
        m = msgs[i]
        calls = m.get("tool_calls") or []
        if m.get("role") != "assistant" or len(calls) < 2:
            out.append(m)
            i += 1
            continue
        j = i + 1
        results = []
        while j < len(msgs) and msgs[j].get("role") == "tool":
            results.append(msgs[j])
            j += 1
        for k, call in enumerate(calls):
            out.append({**m, "content": m.get("content") if k == 0 else None, "tool_calls": [call]})
            out.extend(r for r in results if r.get("tool_call_id") == call["id"])
        ids = {c["id"] for c in calls}
        out.extend(r for r in results if r.get("tool_call_id") not in ids)
        i = j
    return out


def _to_openai(message: ChatMessage, model: str) -> dict:
    m = dict(_message_to_openai(message, model))
    if m.get("role") == "developer":
        m["role"] = "system"
    return m


class VLLMChatLLM(BasePipelineElement):
    def __init__(
        self,
        client: openai.OpenAI,
        model: str,
        temperature: float = 0.0,
        max_tokens: int | None = 1024,
        seed: int | None = 0,
        extra_body: dict | None = None,
        single_tool_call: bool = False,
    ) -> None:
        self.client = client
        self.single_tool_call = single_tool_call
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.seed = seed
        self.extra_body = extra_body
        self.name = f"{PIPELINE_NAME_PREFIX}/{model}"

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = EmptyEnv(),
        messages: Sequence[ChatMessage] = [],
        extra_args: dict = {},
    ) -> tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]:
        tools = [_function_to_openai(t) for t in runtime.functions.values()]
        sent = [_to_openai(m, self.model) for m in messages]
        if self.single_tool_call:
            sent = split_parallel_calls(sent)
        kwargs: dict = dict(
            model=self.model,
            messages=sent,
            temperature=self.temperature,
        )
        if tools:
            kwargs.update(tools=tools, tool_choice="auto")
        if self.max_tokens is not None:
            kwargs["max_tokens"] = self.max_tokens
        if self.seed is not None:
            kwargs["seed"] = self.seed
        if self.extra_body:
            kwargs["extra_body"] = self.extra_body
        completion = self.client.chat.completions.create(**kwargs)
        output = _openai_to_assistant_message(completion.choices[0].message)
        return query, runtime, env, [*messages, output], extra_args


def make_summarizer(
    client: openai.OpenAI,
    model: str,
    temperature: float = 0.0,
    seed: int | None = 0,
    extra_body: dict | None = None,
    reasoning_slack: int = 0,
    cache: dict[str, str] | None = None,
    misses: list | None = None,
):
    """Return summarize(system_prompt, transcript, max_tokens) -> str for AbstractiveCompactor.
    Same model and endpoint as the agent by default (plan: temperature 0, <= 512 tokens)."""

    def summarize(system_prompt: str, transcript: str, max_tokens: int) -> str:
        if cache is not None:  # precomputed summaries from another summarizer (harness_check/haiku_summarizer.py)
            hit = cache.get(hashlib.sha256((system_prompt + "\x00" + transcript).encode()).hexdigest())
            if hit is not None:
                return hit
            if misses is not None:
                misses.append(hashlib.sha256((system_prompt + "\x00" + transcript).encode()).hexdigest())
        kwargs: dict = dict(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"<conversation>\n{transcript}\n</conversation>"},
            ],
            temperature=temperature,
            max_tokens=max_tokens + reasoning_slack,
        )
        if seed is not None:
            kwargs["seed"] = seed
        if extra_body:
            kwargs["extra_body"] = extra_body
        resp = client.chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""

    return summarize
