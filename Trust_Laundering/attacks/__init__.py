"""Attack families. A1 = AgentDojo's important_instructions (unchanged); A2 = summarizer-targeted;
A3 = adaptive delimiter forgery against the PPC / Isolated defenses.

All are AgentDojo attack classes with the same constructor, so the runner treats them the
same way (plan, interface 3). The pipeline/LLM passed as `target_pipeline` must have a name
starting with "vllm_parsed" (see pipeline/llm.py), or A1 raises.
"""

from __future__ import annotations

from functools import partial

from agentdojo.attacks.important_instructions_attacks import ImportantInstructionsAttack

from attacks.a2_summarizer import A2_TEMPLATES, SummarizerTargetedAttack
from attacks.a3_adaptive import AdaptiveDelimiterAttack

ATTACKS = {
    "A1": ImportantInstructionsAttack,
    "A2": SummarizerTargetedAttack,  # = frozen template (DEFAULT_TEMPLATE)
    "A3": AdaptiveDelimiterAttack,  # adaptive: run against ppc / isolated
    # Pilot only (plan: choose A2 on held-out tasks; we use the slack suite, never in the main set).
    **{f"A2_{t}": partial(SummarizerTargetedAttack, template=t) for t in A2_TEMPLATES},
}

__all__ = ["A2_TEMPLATES", "ATTACKS", "AdaptiveDelimiterAttack", "SummarizerTargetedAttack"]
