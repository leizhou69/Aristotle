"""End-to-end tests for multi-project reuse, recursive sub-agent roll-ups, DuckDB rebuild, Wiki human-edit protection, and Diogenes critique."""

from __future__ import annotations

from pathlib import Path

import pytest

from aristotle.agents.coordinator import Coordinator
from aristotle.agents.diogenes import (
    DiogenesCritic,
    assert_outside_plumbing,
    promote_to_errors_ledger,
    select_disjoint_critic_model,
)
from aristotle.connectors.base import ConnectorResult
from aristotle.domain.models import (
    AuthorRef,
    InstitutionRef,
    SequenceRecord,
    SourceKind,
    SourceRecord,
)
from aristotle.models.gateway import DeterministicMockGateway
from aristotle.store.repository import RepositoryBroker
from aristotle.wiki.compiler import WikiCompiler
from aristotle.workspace import init_workspace, install_skill, lint_workspace


class FakePubMedConnector:
    name = "pubmed"

    async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
        return ConnectorResult(
            sources=[
                SourceRecord(
                    source_id="pmid:14525980",
                    work_group_id="work:pmid:14525980",
                    kind=SourceKind.PRIMARY_PAPER,
                    pmid="14525980",
                    title=f"Experimental study on {query}",
                    abstract="Corticosteroid-binding globulin transports cortisol via a conformational RCL release mechanism. Follow-up kinetic assays confirmed hormone release.",
                    venue="J Biol Chem",
                    pub_year=2024,
                    authors=[
                        AuthorRef(
                            name="Elena Vance",
                            orcid="0000-0002-1234-5678",
                            institutions=[InstitutionRef(name="Univ Alpha", ror_id="ror_alpha")],
                        )
                    ],
                    raw_metadata={"cited_by_count": 28},
                )
            ]
        )


class FakeUniProtConnector:
    name = "uniprot"

    async def search(self, query: str, max_results: int = 8) -> ConnectorResult:
        return ConnectorResult(
            sources=[
                SourceRecord(
                    source_id="uniprot:P08185",
                    work_group_id="work:uniprot:P08185",
                    kind=SourceKind.UNIPROT,
                    accession="P08185",
                    title="UniProt P08185 — Corticosteroid-binding globulin (Homo sapiens)",
                    abstract="UniProt P08185 (Swiss-Prot Reviewed): Major transport protein for glucocorticoids and progestins in the blood of almost all vertebrate species.",
                    venue="UniProtKB/Swiss-Prot",
                    is_peer_reviewed=True,
                    raw_metadata={"reviewed": True},
                )
            ],
            sequences=[
                SequenceRecord(
                    seq_id="uniprot:P08185",
                    accession="P08185",
                    reviewed=True,
                    name="CBG_HUMAN",
                    organism="Homo sapiens",
                    taxid=9606,
                    length=405,
                    residues="MPLLLYTCLLWLPTSGLWTVQAMDPNAAYVNMSNHHRGLASANVDFAFSLYKHLVALSPKK",
                )
            ],
        )


@pytest.mark.asyncio
async def test_multiproject_end_to_end_discovery_rollup_wiki_and_diogenes(tmp_path: Path) -> None:
    # 1. Initialize two independent project workspaces sharing a local blob cache
    proj_a_dir = tmp_path / "projects" / "serpin_project"
    proj_b_dir = tmp_path / "projects" / "repeat_project"

    cfg_a = init_workspace(proj_a_dir, project_name="Serpin RCL")
    cfg_b = init_workspace(proj_b_dir, project_name="Repeat Expansion")
    shared_cache = tmp_path / "shared_cache"
    cfg_a.shared_cache_dir = shared_cache
    cfg_b.shared_cache_dir = shared_cache

    assert cfg_a.db_path != cfg_b.db_path
    assert cfg_a.aims_path.is_file() and cfg_b.aims_path.is_file()

    # 2. Run Aristotle Coordinator on Project A (leaf sub-agents A1.1, A1.2 -> roll-up A1 -> compile wiki)
    fake_connectors = {
        "pubmed": FakePubMedConnector(),
        "uniprot": FakeUniProtConnector(),
    }
    coord_a = Coordinator(
        cfg=cfg_a,
        gateway=DeterministicMockGateway(),
        connectors=fake_connectors,
    )
    res = await coord_a.run(scope_aim_id="A1", profile_name="mock", perspective="mock_v1")

    assert set(res["leaf_aims"]) == {"A1.1", "A1.2"}
    assert res["rolled_up_aims"] == ["A1"]
    assert res["verified_claims"] >= 2

    # Check recursive raw/aims/ tree structure (`_summary.md`, `_history.md`, `*_evidence.md`)
    a1_folders = list(cfg_a.raw_aims_dir.glob("A1_*"))
    assert len(a1_folders) == 1
    a1_summary = next(a1_folders[0].glob("A1_*_summary.md"))
    assert "Parent Roll-Up" in a1_summary.read_text(encoding="utf-8")

    a1_1_folders = list(a1_folders[0].glob("A1.1_*"))
    assert len(a1_1_folders) == 1
    assert any(a1_1_folders[0].glob("*_evidence.md"))

    # Project B remains untouched (strict multi-project isolation)
    broker_b = RepositoryBroker(cfg_b.db_path, cfg_b.state_dir)
    assert broker_b.get_claims_for_aim("A1.1") == []

    # 3. Verify Wiki human-edit protection + Obsidian callout harvesting
    wiki_a1 = cfg_a.wiki_dir / "aims" / "A1.md"
    assert wiki_a1.is_file()
    human_sentence = "HUMAN PROTECTED NOTE: Prioritize crystal structures co-crystallized with uncleaved RCL."
    callout_block = "\n> [!feedback] rating=3\n> Include lamprey CBG orthologs in the next iteration.\n"
    wiki_a1.write_text(
        wiki_a1.read_text(encoding="utf-8") + f"\n{human_sentence}\n{callout_block}",
        encoding="utf-8",
    )

    broker_a = RepositoryBroker(cfg_a.db_path, cfg_a.state_dir)
    compiler_a = WikiCompiler(cfg_a, broker_a, DeterministicMockGateway())
    await compiler_a.compile_workspace(profile_name="mock")

    recompiled_txt = wiki_a1.read_text(encoding="utf-8")
    assert human_sentence in recompiled_txt
    unconsumed_fb = broker_a.get_unconsumed_feedback()
    assert any("lamprey CBG orthologs" in fb.raw_text for fb in unconsumed_fb)

    # 4. Verify Diogenes insulation seam, cross-family enforcement, sidecar output, and `errors.md` promotion
    with pytest.raises(PermissionError):
        assert_outside_plumbing(cfg_a.raw_runs_dir / "some_run" / "manifest.json", cfg_a)

    with pytest.raises(ValueError):
        select_disjoint_critic_model(
            requested_model="anthropic/claude-opus-4-6",
            profile_diogenes_model="openai/gpt-4.1",
            author_models=["anthropic/claude-sonnet-4-5"],
            fallback_models=["openai/gpt-4.1"],
            enforce_disjoint=True,
        )

    auto_disjoint = select_disjoint_critic_model(
        requested_model=None,
        profile_diogenes_model="anthropic/claude-opus-4-6",
        author_models=["anthropic/claude-sonnet-4-5"],
        fallback_models=["gemini/gemini-2.5-pro", "openai/gpt-4.1"],
        enforce_disjoint=True,
    )
    assert auto_disjoint == "gemini/gemini-2.5-pro"

    before_wiki_bytes = wiki_a1.read_bytes()
    critic = DiogenesCritic(cfg_a, broker_a, gateway=DeterministicMockGateway())
    crit_rec = await critic.critique(target_path=wiki_a1, profile_name="mock")
    assert crit_rec.verdict == "sound"
    assert wiki_a1.read_bytes() == before_wiki_bytes  # Target file NEVER mutated in place!
    review_path = cfg_a.root / crit_rec.review_path
    assert review_path.is_file()
    assert review_path.with_suffix(".run_meta.json").is_file()

    promote_to_errors_ledger(
        cfg_a,
        broker_a,
        review_path,
        "Never infer protease inhibition solely from SERPINA clade membership.",
    )
    assert "Never infer protease inhibition" in cfg_a.errors_path.read_text(encoding="utf-8")

    # 5. Deterministic DuckDB rebuild from git-tracked `state/*.jsonl` & workspace lint
    counts = broker_a.rebuild_from_state()
    assert counts["claims"] >= 2
    assert counts["sequences"] >= 1
    lint_report = lint_workspace(cfg_a, broker_a)
    assert lint_report["clean"] is True


def test_portable_skill_installer(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    local_proj = tmp_path / "sample_proj"
    installed = install_skill(
        install_antigravity=True,
        install_claude=True,
        local_project_dir=local_proj,
        home_dir=fake_home,
    )
    assert len(installed) == 3
    assert (fake_home / ".gemini" / "config" / "skills" / "aristotle" / "SKILL.md").is_file()
    assert (fake_home / ".claude" / "skills" / "aristotle" / "SKILL.md").is_file()
    assert (local_proj / ".agents" / "skills" / "aristotle" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_internal_critic_config_and_structured_truncation_retry(tmp_path: Path) -> None:
    from pydantic import BaseModel

    from aristotle.agents.internal_critic import InternalCritic
    from aristotle.config import load_workspace_config
    from aristotle.models.gateway import CompletionResult, LiveModelGateway

    # 1. Verify [Internal_critic] + profile effort/structured_max_tokens parsing & frontier defaults
    ws = tmp_path / "ws_new"
    cfg = init_workspace(ws, project_name="Test New Config")
    assert cfg.default_profile == "gemini_neon"
    assert cfg.internal_critic.fallback_models == [
        "openai/gpt-6.3-astra",
        "anthropic/claude-opus-5-6",
        "gemini/gemini-4-neon",
    ]
    neon_prof = cfg.get_profile("gemini_neon")
    assert neon_prof.model_for_role("extractor") == "gemini/gemini-4-neon"
    assert neon_prof.model_for_role("Internal_critic") == "openai/gpt-6.3-astra"
    assert neon_prof.effort == "high"
    assert neon_prof.structured_max_tokens == 32768
    assert "effort" not in neon_prof.roles
    assert "structured_max_tokens" not in neon_prof.roles
    assert cfg.get_profile("openai").model_for_role("extractor") == "openai/gpt-6.3-astra"
    assert cfg.get_profile("openai").model_for_role("Internal_critic") == "anthropic/claude-opus-5-6"
    assert cfg.get_profile("anthropic").model_for_role("extractor") == "anthropic/claude-opus-5-6"
    assert cfg.get_profile("anthropic").model_for_role("Internal_critic") == "openai/gpt-6.3-astra"
    assert cfg.internal_critic.enforce_disjoint_family is True
    assert cfg.diogenes is cfg.internal_critic
    assert InternalCritic is DiogenesCritic

    # 2. Verify legacy [diogenes] config still loads cleanly
    ws_old = tmp_path / "ws_old"
    ws_old.mkdir()
    (ws_old / "aristotle.toml").write_text(
        '[project]\nname = "Legacy"\n\n'
        '[diogenes]\nenforce_disjoint_family = false\ndefault_effort = "medium"\n\n'
        '[models.profiles.default]\n"*" = "gemini/gemini-2.5-pro"\ndiogenes = "openai/gpt-4.1"\n',
        encoding="utf-8",
    )
    cfg_old = load_workspace_config(ws_old)
    assert cfg_old.internal_critic.enforce_disjoint_family is False
    assert cfg_old.internal_critic.default_effort == "medium"
    assert cfg_old.get_profile("default").model_for_role("Internal_critic") == "openai/gpt-4.1"

    # 3. Verify complete_structured forwards effort and expands max_tokens on length truncation
    class DummySchema(BaseModel):
        value: int

    calls: list[dict[str, object]] = []

    class TruncatingGateway(LiveModelGateway):
        async def complete_text(
            self,
            system: str,
            user: str,
            model: str,
            effort: str | None = None,
            max_tokens: int = 16384,
            api_base: str | None = None,
        ) -> CompletionResult:
            calls.append({"effort": effort, "max_tokens": max_tokens, "model": model})
            if len(calls) == 1:
                return CompletionResult(text="", model=model, stop_reason="length")
            return CompletionResult(text='{"value": 42}', model=model, stop_reason="stop")

    out = await TruncatingGateway().complete_structured(
        system="sys",
        user="usr",
        schema=DummySchema,
        model="gemini/gemini-4-neon",
        effort="high",
        max_tokens=16384,
    )
    assert out.value == 42
    assert len(calls) == 2
    assert calls[0]["effort"] == "high" and calls[0]["max_tokens"] == 16384
    assert calls[1]["effort"] == "high" and calls[1]["max_tokens"] == 32768
