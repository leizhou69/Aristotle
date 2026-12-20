"""Agents package exports."""

from aristotle.agents.coordinator import Coordinator
from aristotle.agents.internal_critic import InternalCritic, promote_to_errors_ledger
from aristotle.agents.rollup import RollUpAgent
from aristotle.agents.subagent import AimSubAgent

# Backwards-compatible alias
DiogenesCritic = InternalCritic

__all__ = [
    "AimSubAgent",
    "Coordinator",
    "DiogenesCritic",
    "InternalCritic",
    "RollUpAgent",
    "promote_to_errors_ledger",
]
