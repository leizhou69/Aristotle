"""Backwards-compatible re-exports for `InternalCritic` (formerly `DiogenesCritic`)."""

from __future__ import annotations

from aristotle.agents.internal_critic import (
    InternalCritic as DiogenesCritic,
)
from aristotle.agents.internal_critic import (
    assert_outside_plumbing,
    detect_author_models,
    promote_to_errors_ledger,
    select_disjoint_critic_model,
)
from aristotle.agents.internal_critic import (
    load_internal_critic_charter as load_diogenes_charter,
)

__all__ = [
    "DiogenesCritic",
    "assert_outside_plumbing",
    "detect_author_models",
    "load_diogenes_charter",
    "promote_to_errors_ledger",
    "select_disjoint_critic_model",
]
