"""Guarded LLM tool calling: a small, offline demonstration.

The language model may *propose* tool calls and *draft* replies. Server-side
code decides what actually happens (validation, policy, identity, budget) and
what may be said to the user (grounding against a ledger of facts).
"""

__version__ = "0.1.0"
