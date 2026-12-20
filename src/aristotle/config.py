"""Workspace and runtime configuration loading for Aristotle."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

WORKSPACE_CONFIG_FILENAME = "aristotle.toml"


@dataclass
class DiscoveryConfig:
    max_hits_per_connector: int = 15
    max_extract_per_aim: int = 8
    quote_match_threshold: float = 0.90
    connectors: list[str] = field(
        default_factory=lambda: [
            "pubmed",
            "ncbi",
            "europepmc",
            "openalex",
            "icite",
            "uniprot",
            "pdb",
        ]
    )


@dataclass
class QualityConfig:
    unfollowed_grace_years: int = 3
    max_citing_papers_inspected: int = 20
    pdb_high_res_angstrom: float = 2.5


@dataclass
class InternalCriticConfig:
    enforce_disjoint_family: bool = True
    default_effort: str = "high"
    fallback_models: list[str] = field(
        default_factory=lambda: [
            "openai/gpt-4.1",
            "anthropic/claude-sonnet-4-5",
            "gemini/gemini-2.5-pro",
        ]
    )


# Backwards-compatible alias for legacy callers/tests
DiogenesConfig = InternalCriticConfig


@dataclass
class ModelProfile:
    name: str
    roles: dict[str, str] = field(default_factory=dict)
    api_base: str | None = None
    effort: str | None = None
    structured_max_tokens: int = 16384

    def model_for_role(self, role: str, override: str | None = None) -> str:
        if override:
            return override
        if role in ("Internal_critic", "internal_critic", "diogenes"):
            for alias in ("Internal_critic", "internal_critic", "diogenes"):
                if alias in self.roles:
                    return self.roles[alias]
        if role in self.roles:
            return self.roles[role]
        if "*" in self.roles:
            return self.roles["*"]
        return "anthropic/claude-sonnet-4-5"


@dataclass
class WorkspaceConfig:
    root: Path
    project_name: str = "aristotle-project"
    default_profile: str = "default"
    max_concurrent_subagents: int = 4
    shared_cache_dir: Path | None = None
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    quality: QualityConfig = field(default_factory=QualityConfig)
    internal_critic: InternalCriticConfig = field(default_factory=InternalCriticConfig)
    profiles: dict[str, ModelProfile] = field(default_factory=dict)

    @property
    def diogenes(self) -> InternalCriticConfig:
        """Backwards-compatible alias for `internal_critic`."""
        return self.internal_critic

    @property
    def aims_path(self) -> Path:
        return self.root / "aims.md"

    @property
    def errors_path(self) -> Path:
        return self.root / "errors.md"

    @property
    def wiki_conventions_path(self) -> Path:
        return self.root / "WIKI.md"

    @property
    def db_path(self) -> Path:
        return self.root / "kb.duckdb"

    @property
    def raw_dir(self) -> Path:
        return self.root / "raw"

    @property
    def raw_aims_dir(self) -> Path:
        return self.root / "raw" / "aims"

    @property
    def raw_runs_dir(self) -> Path:
        return self.root / "raw" / "runs"

    @property
    def raw_compare_dir(self) -> Path:
        return self.root / "raw" / "compare"

    @property
    def wiki_dir(self) -> Path:
        return self.root / "wiki"

    @property
    def artifacts_dir(self) -> Path:
        return self.root / "artifacts"

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    def get_profile(self, name: str | None = None) -> ModelProfile:
        target = name or self.default_profile
        if target in self.profiles:
            return self.profiles[target]
        if "default" in self.profiles:
            return self.profiles["default"]
        return ModelProfile(name=target, roles={"*": "anthropic/claude-sonnet-4-5"})


def find_workspace_root(start: Path | None = None) -> Path:
    """Locate the enclosing Aristotle project workspace by walking upwards for aristotle.toml."""
    cur = (start or Path.cwd()).resolve()
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        if (candidate / WORKSPACE_CONFIG_FILENAME).is_file():
            return candidate
    raise FileNotFoundError(
        f"No '{WORKSPACE_CONFIG_FILENAME}' found in {cur} or parent directories. "
        "Run `aristotle init <dir>` first or pass `--workspace <dir>`."
    )


def load_workspace_config(workspace_or_child: Path | None = None) -> WorkspaceConfig:
    root = find_workspace_root(workspace_or_child)
    cfg_file = root / WORKSPACE_CONFIG_FILENAME
    raw: dict[str, Any] = tomllib.loads(cfg_file.read_text(encoding="utf-8"))

    proj = raw.get("project", {})
    shared_cache_raw = proj.get("shared_cache_dir")
    shared_cache = (
        Path(os.path.expanduser(shared_cache_raw)).resolve()
        if shared_cache_raw
        else None
    )

    disc_raw = raw.get("discovery", {})
    discovery = DiscoveryConfig(
        max_hits_per_connector=int(disc_raw.get("max_hits_per_connector", 15)),
        max_extract_per_aim=int(disc_raw.get("max_extract_per_aim", 8)),
        quote_match_threshold=float(disc_raw.get("quote_match_threshold", 0.90)),
        connectors=list(
            disc_raw.get(
                "connectors",
                ["pubmed", "ncbi", "europepmc", "openalex", "icite", "uniprot", "pdb"],
            )
        ),
    )

    qual_raw = raw.get("quality", {})
    quality = QualityConfig(
        unfollowed_grace_years=int(qual_raw.get("unfollowed_grace_years", 3)),
        max_citing_papers_inspected=int(qual_raw.get("max_citing_papers_inspected", 20)),
        pdb_high_res_angstrom=float(qual_raw.get("pdb_high_res_angstrom", 2.5)),
    )

    critic_raw = (
        raw.get("Internal_critic")
        or raw.get("internal_critic")
        or raw.get("diogenes")
        or {}
    )
    internal_critic = InternalCriticConfig(
        enforce_disjoint_family=bool(critic_raw.get("enforce_disjoint_family", True)),
        default_effort=str(critic_raw.get("default_effort", "high")),
        fallback_models=list(
            critic_raw.get(
                "fallback_models",
                [
                    "openai/gpt-4.1",
                    "anthropic/claude-sonnet-4-5",
                    "gemini/gemini-2.5-pro",
                ],
            )
        ),
    )

    profiles: dict[str, ModelProfile] = {}
    raw_profiles = raw.get("models", {}).get("profiles", {})
    _non_role_keys = {"api_base", "effort", "structured_max_tokens"}
    for pname, pdata in raw_profiles.items():
        if not isinstance(pdata, dict):
            continue
        api_base = pdata.get("api_base")
        effort = pdata.get("effort")
        structured_max_tokens = int(pdata.get("structured_max_tokens", 16384))
        roles = {k: str(v) for k, v in pdata.items() if k not in _non_role_keys}
        profiles[pname] = ModelProfile(
            name=pname,
            roles=roles,
            api_base=api_base,
            effort=str(effort) if effort is not None else None,
            structured_max_tokens=structured_max_tokens,
        )

    return WorkspaceConfig(
        root=root,
        project_name=str(proj.get("name", root.name)),
        default_profile=str(proj.get("default_profile", "default")),
        max_concurrent_subagents=int(proj.get("max_concurrent_subagents", 4)),
        shared_cache_dir=shared_cache,
        discovery=discovery,
        quality=quality,
        internal_critic=internal_critic,
        profiles=profiles,
    )


def infer_model_family(model_id: str) -> str:
    """Normalize a provider/model string to its underlying weight family for Internal_critic checks."""
    low = model_id.lower().strip()
    if "mock-alt" in low:
        return "mock-alt"
    if low.startswith("mock/") or "mock" in low:
        return "mock"
    if "claude" in low or low.startswith("anthropic/"):
        return "anthropic"
    if "gemini" in low or low.startswith("gemini/") or low.startswith("vertex_ai/gemini"):
        return "google"
    if any(tok in low for tok in ("gpt-", "o1", "o3", "o4", "openai/gpt")):
        return "openai"
    if "qwen" in low:
        return "qwen"
    if "llama" in low:
        return "llama"
    if "deepseek" in low:
        return "deepseek"
    if "/" in low:
        return low.split("/", 1)[0]
    return low
