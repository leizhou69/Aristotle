"""Regression tests for systemic Aristotle KB epistemic & provenance contracts:
1. Honest evidence tiering (no citation-count / abstract-only / single-group / hypothesis Tier 1 inflation)
2. Secondary-citation laundering and Discussion-hypothesis detection & blocking
3. Multi-segment verbatim quote verification (` [...] `) and claim-to-quote entailment guards
4. WIKI.md §1 footnote enforcement in RollUpAgent, WikiCompiler, and lint_workspace (including thematic wiki pages)
"""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel

from aristotle.agents.rollup import (
    RollUpAgent,
    RollUpInspectionRequest,
    RollUpOutput,
    find_rollup_citation_issues,
    sanitize_rollup_citations,
)
from aristotle.agents.subagent import AimSubAgent, ExtractionOutput, QueryPlanOutput
from aristotle.aims import ensure_aim_folder_tree, load_aims_file
from aristotle.artifacts.store import ArtifactStore
from aristotle.connectors.base import ConnectorResult
from aristotle.domain.models import (
    AuthorRef,
    ClaimRecord,
    DiscoverySubmission,
    EvidenceItem,
    EvidenceStance,
    EvidenceTier,
    SourceKind,
    SourceQuality,
    SourceRecord,
)
from aristotle.models.gateway import CompletionResult, DeterministicMockGateway
from aristotle.quality import (
    assign_evidence_tier,
    check_claim_quote_entailment,
    is_abstract_only_evidence,
    is_hypothesis_or_speculative_evidence,
    is_review_or_editorial_source,
    is_secondary_citation_evidence,
    verify_quote_against_source,
)
from aristotle.store.repository import RepositoryBroker
from aristotle.wiki.compiler import WikiCompiler
from aristotle.workspace import init_workspace, lint_workspace

T = TypeVar("T", bound=BaseModel)


def test_honest_tiering_and_review_venue_detection() -> None:
    """High citation counts, abstract-only claims, and self-declared provisional claims never inflate to Tier 1."""
    primary = SourceRecord(
        source_id="pmid:31644916",
        work_group_id="work:pmid:31644916",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="31644916",
        pub_year=2019,
        title="Combinatorial pharyngeal taste coding",
        abstract="Silencing Gr66a neurons increased sucrose/bitter intake.",
        full_text="[Section: Results]\nSilencing Gr66a neurons increased sucrose/bitter intake.",
        venue="Current Biology",
        authors=[AuthorRef(name="Jane Doe")],
        is_peer_reviewed=True,
    )
    high_cite_q = SourceQuality(
        source_id="pmid:31644916",
        citation_count=200,
        nih_rcr=5.2,
        independent_citing_groups=14,
    )

    # 14 independent citing groups without claim-level replication -> Tier 2A, NOT Tier 1
    assert assign_evidence_tier(primary, high_cite_q, independent_replications=0, current_year=2026) == EvidenceTier.TIER_2A

    # Verified claim-level replication on full text -> Tier 1
    assert (
        assign_evidence_tier(
            primary,
            high_cite_q,
            independent_replications=1,
            is_abstract_only=False,
            current_year=2026,
        )
        == EvidenceTier.TIER_1
    )

    # Abstract-only claim -> capped at Tier 2A even if independent_replications >= 1
    assert (
        assign_evidence_tier(
            primary,
            high_cite_q,
            independent_replications=2,
            is_abstract_only=True,
            current_year=2026,
        )
        == EvidenceTier.TIER_2A
    )

    # Self-declared single-group / provisional claim -> capped at Tier 2A
    assert (
        assign_evidence_tier(
            primary,
            high_cite_q,
            independent_replications=1,
            is_provisional_statement=True,
            current_year=2026,
        )
        == EvidenceTier.TIER_2A
    )

    # Secondary citation or Discussion hypothesis -> capped at Tier 3
    assert (
        assign_evidence_tier(primary, high_cite_q, independent_replications=2, is_secondary_citation=True, current_year=2026)
        == EvidenceTier.TIER_3
    )
    assert (
        assign_evidence_tier(primary, high_cite_q, independent_replications=2, is_hypothesis_or_model=True, current_year=2026)
        == EvidenceTier.TIER_3
    )

    # Mis-indexed review journal (PubMed tagged only "journal article") caught via venue
    ann_rev = SourceRecord(
        source_id="pmid:42130610",
        work_group_id="work:pmid:42130610",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="42130610",
        pub_year=2025,
        title="Statistical Methods in Aging Research",
        venue="Annual review of statistics and its application",
        raw_metadata={"publication_types": ["journal article"]},
    )
    assert is_review_or_editorial_source(ann_rev) is True
    assert assign_evidence_tier(ann_rev, SourceQuality(source_id=ann_rev.source_id), current_year=2026) == EvidenceTier.TIER_3

    # Abstract-only detection distinguishes abstract vs full-text locators and curated DBs
    assert is_abstract_only_evidence(primary, "abstract") is True
    assert is_abstract_only_evidence(primary, "Section: Results") is False
    assert is_abstract_only_evidence(primary.model_copy(update={"full_text": ""}), "Section: Results") is True
    uniprot = SourceRecord(
        source_id="uniprot:P08185",
        work_group_id="work:uniprot:P08185",
        kind=SourceKind.UNIPROT,
        title="CBG",
        abstract="Reviewed entry.",
    )
    assert is_abstract_only_evidence(uniprot, "abstract") is False


def test_secondary_citation_and_hypothesis_detectors() -> None:
    """Catch Introduction/Discussion secondary-citation laundering & hypotheses without false positives on Results."""
    # Positive secondary-citation cases (modeled on FlyTesting Internal_critic catches)
    sec_cases = [
        (
            "It has been demonstrated that wMelCS increases dopamine metabolism intensity unlike wMel (Gruntenko et al., 2017).",
            "Section: Introduction",
            "Wolbachia wMelCS increases dopamine metabolism intensity.",
        ),
        (
            "Recently, we reported that systemic and gut-specific TG-knockdown flies have a shorter lifespan [10].",
            "Section: Introduction",
            "TG knockdown shortens Drosophila lifespan.",
        ),
        (
            "This is consistent with findings from Jonigk et al., which demonstrated that purified AAT reduces inflammation [12].",
            "Section: 4. Discussion",
            "Purified AAT reduces inflammation in elastase-deficient mice.",
        ),
        (
            "When infecting by oral ingestion, the C virus is usually non-pathogenic14, but it causes lethality after injection15.",
            "Section: Results and Discussion",
            "As noted in the Discussion citing prior literature on Drosophila C virus, oral ingestion is non-pathogenic.",
        ),
        (
            "Table 1 (reproduced from Harrison et al. 2014) illustrates survival analysis results for acarbose.",
            "Section: Methods",
            "Acarbose increased median and maximum lifespan in mice.",
        ),
        (
            "When delivered orally it is essentially non-toxic to insects, as it is unable to reach its site of action in the CNS.",
            "Section: Introduction",
            "Unmodified Hv1a is non-toxic when delivered orally to insects.",
        ),
    ]
    for quote, locator, stmt in sec_cases:
        flagged, reason = is_secondary_citation_evidence(quote, locator, stmt)
        assert flagged is True, f"Expected secondary citation flag for: {locator} | {quote}"
        assert reason

    # Positive hypothesis / computational model cases
    hyp_cases = [
        (
            "We suggest that trachea maintain 3D organ geometry; secreted peptides could be confined spatially.",
            "Section: Discussion",
            "Secreted peptides could be confined spatially in hemolymph.",
        ),
        (
            "We present a detailed structural model illustrating how FADD interacts with two separate STING dimers.",
            "abstract",
            "Structural modeling indicates FADD binds two STING dimers.",
        ),
        (
            "A marginal fit of Arg366 may be enhanced by Pro365, favoring stable serpin-protease complexes.",
            "Section: 4. Discussion",
            "The authors propose as a hypothesis that Pro365 enhances Arg366 fit.",
        ),
    ]
    for quote, locator, stmt in hyp_cases:
        flagged, reason = is_hypothesis_or_speculative_evidence(quote, locator, stmt)
        assert flagged is True, f"Expected hypothesis/model flag for: {locator} | {quote}"
        assert reason

    # Negative controls: legitimate primary Results/Abstract passages MUST NOT be falsely flagged
    legit_cases = [
        (
            "Consistent with our earlier report (LeDue et al., 2015), pharyngeal Gr43a GRNs showed robust activation in response to 1 M sucrose (Figure 5A).",
            "Section: RESULTS > Aversive Tastants Inhibit Pharyngeal Gr43a",
            "Pharyngeal Gr43a GRNs showed robust activation in response to 1 M sucrose.",
        ),
        (
            "We show that indoles from commensal microbiota extend healthspan of Caenorhabditis elegans and Drosophila melanogaster.",
            "abstract",
            "Indoles from commensal microbiota extend healthspan in worms and flies.",
        ),
        (
            "Here, we demonstrate that oral treatment with 200 uM rapamycin extended female lifespan.",
            "Section: Introduction",
            "Oral treatment with 200 uM rapamycin extended female lifespan.",
        ),
    ]
    for quote, locator, stmt in legit_cases:
        sec_flag, _ = is_secondary_citation_evidence(quote, locator, stmt)
        hyp_flag, _ = is_hypothesis_or_speculative_evidence(quote, locator, stmt)
        assert sec_flag is False, f"False positive secondary flag on legitimate primary quote: {quote}"
        assert hyp_flag is False, f"False positive hypothesis flag on legitimate primary quote: {quote}"


def test_multi_segment_quotes_and_claim_quote_entailment() -> None:
    """Multi-segment ` [...] ` quotes verify every segment verbatim, and entailment catches ungrounded numbers/IDs."""
    src = SourceRecord(
        source_id="pmid:40723823",
        work_group_id="work:pmid:40723823",
        title="Salt-loaded hAAT study",
        full_text=(
            "[Section: 2.1. Animals and Treatments]\n"
            "Male 129Sv mice were maintained on a 4% NaCl diet for 11 days.\n"
            "After the 11th day, the mice were administered hAAT (2 mg/mouse every other day, n = 5) "
            "or 0.9% sterile saline vehicle (n = 4) for 3 injections."
        ),
    )

    # Valid multi-segment quote joining two verbatim passages with ` [...] `
    multi_quote = (
        "Male 129Sv mice were maintained on a 4% NaCl diet for 11 days. "
        "[...] After the 11th day, the mice were administered hAAT (2 mg/mouse every other day, n = 5) "
        "or 0.9% sterile saline vehicle (n = 4) for 3 injections."
    )
    ok_q, score = verify_quote_against_source(multi_quote, src)
    assert ok_q and score >= 0.95

    # Fabricated second segment fails verification
    bad_multi = (
        "Male 129Sv mice were maintained on a 4% NaCl diet for 11 days. "
        "[...] Female C57BL/6 mice received 50 mg/kg oral hAAT daily for 90 days."
    )
    bad_ok, _ = verify_quote_against_source(bad_multi, src)
    assert bad_ok is False

    # Statement fully entailed by multi_quote passes
    stmt_good = (
        "Male 129Sv mice on a 4% NaCl diet for 11 days received 3 injections of hAAT "
        "(2 mg/mouse every other day, n = 5) or 0.9% saline vehicle (n = 4)."
    )
    ent_ok, issues = check_claim_quote_entailment(stmt_good, multi_quote)
    assert ent_ok is True and issues == []

    # Statement smuggling numbers/IDs absent from a single-paragraph quote fails entailment
    short_quote = (
        "The use of detergents (Triton X-100) and buffer (1× PBS) is important for fully additive absorbance values."
    )
    stmt_over = (
        "For spectrophotometric quantification of FD&C Blue #1 (A630), Triton X-100 (≥0.01%) "
        "and 1× PBS buffer are required for additive absorbance values."
    )
    ent_bad, bad_issues = check_claim_quote_entailment(stmt_over, short_quote)
    assert ent_bad is False
    assert any("0.01" in msg for msg in bad_issues)
    assert any("A630" in msg for msg in bad_issues)

    # Ungrounded residue / gene identifiers caught (e.g., Thr172, Drsl3, Socs36E)
    ent_id_bad, id_issues = check_claim_quote_entailment(
        "Knockdown increased Thr172 phosphorylation of AMPK/aak-2 in worms.",
        "AMPK/aak2 was markedly phosphorylated in worms with reduced Indy/CeNAC2.",
    )
    assert ent_id_bad is False
    assert any("Thr172" in msg for msg in id_issues)

    # Word-number, hyphen, and morphological equivalence (`phospho-S6K` <-> `phosphorylation of S6K`) pass cleanly
    ent_word_ok, word_issues = check_claim_quote_entailment(
        "Following a 10-day feeding period, fifty microliters of bacterial suspension lowered phospho-S6K in aak-2 mutants.",
        "Fifty microliters of bacterial suspension lowered phosphorylation of S6K in aak2 mutants following a ten-day feeding period.",
    )
    assert ent_word_ok is True and word_issues == []


@pytest.mark.asyncio
async def test_sync_evidence_tiers_and_compiler_provenance(tmp_path: Path) -> None:
    """WikiCompiler syncs legacy citation-inflated Tier_1 claims down honestly and resolves parent rollup footnotes."""
    cfg = init_workspace(tmp_path / "ws_sync", project_name="Sync Tier Test")
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    folders = ensure_aim_folder_tree(cfg.raw_aims_dir, nodes, node_map)

    src_abs = SourceRecord(
        source_id="pmid:21896728",
        work_group_id="work:pmid:21896728",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="21896728",
        pub_year=2011,
        title="Drosocrystallin peritrophic matrix study",
        abstract="Loss of dcy reduces peritrophic matrix width and increases permeability in adult Drosophila.",
        full_text="",
        is_peer_reviewed=True,
    )
    src_ft_a = SourceRecord(
        source_id="pmid:31644916",
        work_group_id="work:pmid:31644916",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="31644916",
        pub_year=2019,
        title="Taste coding study",
        abstract="Pharyngeal Gr66a neurons mediate bitter avoidance.",
        full_text=(
            "[Section: Results]\n"
            "Silencing pharyngeal Gr66a neurons significantly increased consumption of denatonium mixtures (Figure 3C).\n"
            "[Section: Introduction]\n"
            "It has been demonstrated that wMelCS increases dopamine metabolism intensity (Gruntenko et al., 2017)."
        ),
        is_peer_reviewed=True,
    )
    src_ft_b = SourceRecord(
        source_id="pmid:99999999",
        work_group_id="work:pmid:99999999",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="99999999",
        pub_year=2023,
        title="Independent replication of Gr66a bitter avoidance",
        abstract="Independent lab confirmed Gr66a bitter avoidance.",
        full_text="[Section: Results]\nWe independently replicated that silencing pharyngeal Gr66a neurons increases denatonium intake.",
        is_peer_reviewed=True,
    )

    q_abs = SourceQuality(source_id="pmid:21896728", citation_count=237, nih_rcr=6.1, independent_citing_groups=18)
    q_ft_a = SourceQuality(source_id="pmid:31644916", citation_count=60, nih_rcr=1.6, independent_citing_groups=12)
    q_ft_b = SourceQuality(source_id="pmid:99999999", citation_count=5, independent_citing_groups=1)

    # Seed legacy inflated claims directly via raw writer conn to test compile-time sync_evidence_tiers()
    with broker._writer_conn() as conn:
        for s in (src_abs, src_ft_a, src_ft_b):
            broker._upsert_source(conn, s)
        for q in (q_abs, q_ft_a, q_ft_b):
            broker._upsert_quality(conn, q)

        # 1. Abstract-only single-source claim falsely tagged Tier_1 with independent_replications=18
        broker._upsert_claim(
            conn,
            ClaimRecord(
                claim_id="clm_abs_inflated",
                aim_id="A1.1",
                run_id="run_legacy",
                perspective="legacy",
                statement="Loss of dcy reduces peritrophic matrix width and increases permeability in adult Drosophila.",
                evidence_tier=EvidenceTier.TIER_1,
                independent_replications=18,
                evidence=[
                    EvidenceItem(
                        evidence_id="ev_abs001",
                        claim_id="clm_abs_inflated",
                        source_id="pmid:21896728",
                        stance=EvidenceStance.PRIMARY_ORIGIN,
                        quote=src_abs.abstract,
                        locator="abstract",
                    )
                ],
            ),
        )
        # 2. Introduction secondary citation falsely tagged Tier_1
        broker._upsert_claim(
            conn,
            ClaimRecord(
                claim_id="clm_intro_sec",
                aim_id="A1.1",
                run_id="run_legacy",
                perspective="legacy",
                statement="wMelCS increases dopamine metabolism intensity.",
                evidence_tier=EvidenceTier.TIER_1,
                independent_replications=12,
                evidence=[
                    EvidenceItem(
                        evidence_id="ev_sec001",
                        claim_id="clm_intro_sec",
                        source_id="pmid:31644916",
                        stance=EvidenceStance.PRIMARY_ORIGIN,
                        quote="It has been demonstrated that wMelCS increases dopamine metabolism intensity (Gruntenko et al., 2017).",
                        locator="Section: Introduction",
                    )
                ],
            ),
        )
        # 3. Genuinely replicated claim with two distinct full-text primary sources -> stays Tier_1!
        broker._upsert_claim(
            conn,
            ClaimRecord(
                claim_id="clm_true_rep",
                aim_id="A1.2",
                run_id="run_legacy",
                perspective="legacy",
                statement="Silencing pharyngeal Gr66a neurons increases consumption of denatonium mixtures.",
                evidence_tier=EvidenceTier.TIER_1,
                independent_replications=1,
                evidence=[
                    EvidenceItem(
                        evidence_id="ev_rep001",
                        claim_id="clm_true_rep",
                        source_id="pmid:31644916",
                        stance=EvidenceStance.PRIMARY_ORIGIN,
                        author_disjoint=False,
                        quote="Silencing pharyngeal Gr66a neurons significantly increased consumption of denatonium mixtures (Figure 3C).",
                        locator="Section: Results",
                    ),
                    EvidenceItem(
                        evidence_id="ev_rep002",
                        claim_id="clm_true_rep",
                        source_id="pmid:99999999",
                        stance=EvidenceStance.INDEPENDENT_REPLICATION,
                        author_disjoint=True,
                        quote="We independently replicated that silencing pharyngeal Gr66a neurons increases denatonium intake.",
                        locator="Section: Results",
                    ),
                ],
            ),
        )

    # Write parent A1 rollup citing child [^ev_abs001] and [^ev_rep001] properly
    a1 = node_map["A1"]
    (folders["A1"] / f"{a1.slug}_summary.md").write_text(
        "---\naim_id: A1\nslug: A1_test\n---\n"
        "# A1 — Parent Roll-Up\n\n"
        "## Synthesis Across Sub-Aims\n"
        "Loss of dcy increases permeability [^ev_abs001] while Gr66a silencing increases denatonium intake [^ev_rep001].\n",
        encoding="utf-8",
    )

    compiler = WikiCompiler(cfg, broker, DeterministicMockGateway())
    await compiler.compile_workspace(profile_name="mock")

    a11_claims = {c.claim_id: c for c in broker.get_claims_for_aim("A1.1")}
    a12_claims = {c.claim_id: c for c in broker.get_claims_for_aim("A1.2")}

    assert a11_claims["clm_abs_inflated"].evidence_tier == EvidenceTier.TIER_2A
    assert a11_claims["clm_abs_inflated"].independent_replications == 0
    assert a11_claims["clm_intro_sec"].evidence_tier == EvidenceTier.TIER_3
    assert a11_claims["clm_intro_sec"].independent_replications == 0
    assert a12_claims["clm_true_rep"].evidence_tier == EvidenceTier.TIER_1
    assert a12_claims["clm_true_rep"].independent_replications == 1

    wiki_txt = (cfg.wiki_dir / "aims" / "A1.md").read_text(encoding="utf-8")
    assert "[abstract-only] Loss of dcy reduces peritrophic matrix width" in wiki_txt
    assert "citing_groups=18, access=abstract-only" in wiki_txt
    assert "citing_groups=12, access=full-text" in wiki_txt
    assert "indep_groups=" not in wiki_txt
    assert "[^ev_abs001]: `pmid:21896728`" in wiki_txt
    assert "[^ev_rep001]: `pmid:31644916`" in wiki_txt

    # Linter flags the legacy secondary-citation warning even after tier cap, and passes zero tier/wiki bare-PMID errors
    report = lint_workspace(cfg, broker)
    assert report["tier_contract_violations"] == []
    assert report["wiki_bare_source_citations"] == []
    assert report["wiki_dangling_footnotes"] == []
    assert len(report["secondary_citation_warnings"]) == 1


@pytest.mark.asyncio
async def test_rollup_citation_enforcement_and_wiki_linter_catches_bare_pmids(tmp_path: Path) -> None:
    """RollUpAgent repairs bare PMIDs & hallucinated footnotes; lint_workspace catches bare PMIDs in thematic wiki pages."""
    cfg = init_workspace(tmp_path / "ws_rollup_cite", project_name="Citation Contract Test")
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    folders = ensure_aim_folder_tree(cfg.raw_aims_dir, nodes, node_map)

    src = SourceRecord(
        source_id="pmid:24681694",
        work_group_id="work:pmid:24681694",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="24681694",
        pub_year=2014,
        title="Quantifying Drosophila food intake",
        abstract="CAFE and radiolabeling resolve 10-20% feeding differences.",
        full_text="[Section: Results]\nCAFE and radiolabeling resolve 10-20% feeding differences in adult Drosophila.",
        is_peer_reviewed=True,
    )
    broker.commit_discovery_sync(
        DiscoverySubmission(
            aim_id="A1.1",
            run_id="run_1",
            perspective="p1",
            sources=[src],
            qualities=[SourceQuality(source_id=src.source_id, citation_count=150, independent_citing_groups=10)],
            claims=[
                ClaimRecord(
                    claim_id="clm_intake1",
                    aim_id="A1.1",
                    run_id="run_1",
                    perspective="p1",
                    statement="CAFE and radiolabeling resolve 10-20% feeding differences in adult Drosophila.",
                    evidence_tier=EvidenceTier.TIER_2A,
                    evidence=[
                        EvidenceItem(
                            evidence_id="ev_intake1",
                            claim_id="clm_intake1",
                            source_id=src.source_id,
                            quote="CAFE and radiolabeling resolve 10-20% feeding differences in adult Drosophila.",
                            locator="Section: Results",
                        )
                    ],
                )
            ],
        )
    )

    # Write child summary matching SubAgent format
    a11 = node_map["A1.1"]
    (folders["A1.1"] / f"{a11.slug}_summary.md").write_text(
        "---\naim_id: A1.1\n---\n# A1.1\n\n## Verified Findings\n"
        "- [Tier 2A: Single-Group Primary] CAFE and radiolabeling resolve 10-20% feeding differences in adult Drosophila. [^ev_intake1]\n\n"
        "## Verifiable References\n"
        '[^ev_intake1]: `pmid:24681694` (Quantifying Drosophila food intake; cites=150, citing_groups=10, access=full-text) — '
        '"CAFE and radiolabeling resolve 10-20% feeding differences in adult Drosophila." (Section: Results)\n',
        encoding="utf-8",
    )

    # Direct unit test of find_rollup_citation_issues and sanitize_rollup_citations
    bad_out = RollUpOutput(
        executive_synthesis="CAFE resolves 10-20% differences (pmid:24681694) [^ev_hallucinated].",
        cross_aim_contradictions=[],
        open_questions=[],
    )
    issues = find_rollup_citation_issues(bad_out, {"ev_intake1"}, {"ev_intake1": "pmid:24681694"})
    assert issues["unknown_footnotes"]
    assert issues["bare_source_refs"]
    sanitized = sanitize_rollup_citations(bad_out, {"ev_intake1"}, {"pmid:24681694": ["ev_intake1"]})
    assert "[^ev_hallucinated]" not in sanitized.executive_synthesis
    assert "[^ev_intake1]" in sanitized.executive_synthesis

    # Live-model-named RollUpAgent triggers 1-shot repair when first draft emits bare PMIDs
    class RepairingRollupGateway:
        def __init__(self) -> None:
            self.rollup_calls = 0

        async def complete_text(self, *args, **kwargs) -> CompletionResult:
            return CompletionResult(text="", model="gemini/gemini-4-neon")

        async def complete_structured(self, system: str, user: str, schema: type[T], **kwargs) -> T:
            if schema is RollUpInspectionRequest:
                return schema.model_validate({"evidence_files_to_inspect": [], "reason": ""})
            self.rollup_calls += 1
            if self.rollup_calls == 1:
                return schema.model_validate(
                    {
                        "executive_synthesis": "CAFE resolves 10-20% feeding differences (pmid:24681694) [^ev_fake999].",
                        "cross_aim_contradictions": [],
                        "open_questions": [],
                    }
                )
            return schema.model_validate(
                {
                    "executive_synthesis": "CAFE and radiolabeling resolve 10-20% feeding differences in adult Drosophila [^ev_intake1].",
                    "cross_aim_contradictions": [],
                    "open_questions": [],
                }
            )

    gw = RepairingRollupGateway()
    rollup = RollUpAgent(cfg, gw)
    prof = cfg.get_profile("gemini_neon")
    p_path = await rollup.rollup_parent(
        parent=node_map["A1"],
        children=[node_map["A1.1"], node_map["A1.2"]],
        folder_paths=folders,
        run_id="run_rollup_1",
        profile=prof,
        perspective="gemini_neon",
        errors_ledger_text="",
    )
    assert gw.rollup_calls == 2
    p_txt = p_path.read_text(encoding="utf-8")
    assert "[^ev_intake1]" in p_txt
    assert "[^ev_fake999]" not in p_txt

    # Compile wiki -> should be clean!
    compiler = WikiCompiler(cfg, broker, DeterministicMockGateway())
    await compiler.compile_workspace(profile_name="mock")
    assert lint_workspace(cfg, broker)["clean"] is True

    # Adding a custom thematic wiki page with bare PMIDs and dangling footnotes MUST fail lint_workspace!
    novel_md = cfg.wiki_dir / "Novel_mechanisms.md"
    novel_md.write_text(
        "# Novel Mechanisms\n\n"
        "- CAFE resolves 10-20% differences (`pmid:24681694`) and another finding [^ev_nonexistent].\n",
        encoding="utf-8",
    )
    dirty = lint_workspace(cfg, broker)
    assert dirty["clean"] is False
    assert any("Novel_mechanisms.md" in msg and "pmid:24681694" in msg for msg in dirty["wiki_bare_source_citations"])
    assert any("Novel_mechanisms.md" in msg and "ev_nonexistent" in msg for msg in dirty["wiki_dangling_footnotes"])

    # Fixing Novel_mechanisms.md to use verified [^ev_intake1] footnote restores clean lint!
    novel_md.write_text(
        "# Novel Mechanisms\n\n"
        "- CAFE resolves 10-20% feeding differences [^ev_intake1].\n\n"
        "## Verified Source References\n\n"
        '[^ev_intake1]: `pmid:24681694` (Quantifying Drosophila food intake) — '
        '"CAFE and radiolabeling resolve 10-20% feeding differences in adult Drosophila." (Section: Results)\n',
        encoding="utf-8",
    )
    assert lint_workspace(cfg, broker)["clean"] is True


@pytest.mark.asyncio
async def test_subagent_blocks_secondary_citations_and_repairs_entailment(tmp_path: Path) -> None:
    """AimSubAgent rejects laundered Intro secondary citations and repairs/drops unentailed claims before storing."""
    cfg = init_workspace(tmp_path / "ws_sub_guard", project_name="SubAgent Guard Test")
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    folders = ensure_aim_folder_tree(cfg.raw_aims_dir, nodes, node_map)

    src = SourceRecord(
        source_id="pmid:20074526",
        work_group_id="work:pmid:20074526",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="20074526",
        pub_year=2010,
        title="Rapamycin extends Drosophila lifespan",
        abstract="Rapamycin extends lifespan in Drosophila.",
        full_text=(
            "[Section: Introduction]\n"
            "Previous work showed that dietary restriction extends lifespan in worms (Smith et al., 2005).\n\n"
            "[Section: Results]\n"
            "Rapamycin treatment of chico1 heterozygotes extended lifespan beyond rapamycin-treated controls (Figure 6A)."
        ),
        authors=[AuthorRef(name="Ivana Bjedov")],
        is_peer_reviewed=True,
        raw_metadata={"cited_by_count": 500},
    )

    class FakeConn:
        name = "pubmed"

        async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
            return ConnectorResult(sources=[src])

    class GuardTestGateway:
        def __init__(self) -> None:
            self.extract_calls = 0

        async def complete_text(self, *args, **kwargs) -> CompletionResult:
            return CompletionResult(text="", model="gemini/gemini-4-neon")

        async def complete_structured(self, system: str, user: str, schema: type[T], **kwargs) -> T:
            if schema is QueryPlanOutput:
                return schema.model_validate({"queries": [{"connector": "pubmed", "query": "rapamycin"}]})
            if schema is ExtractionOutput:
                self.extract_calls += 1
                if self.extract_calls == 1:
                    return schema.model_validate(
                        {
                            "claims": [
                                # 1. Secondary citation from Introduction -> must be dropped!
                                {
                                    "source_id": "pmid:20074526",
                                    "statement": "Dietary restriction extends lifespan in worms.",
                                    "quote": "Previous work showed that dietary restriction extends lifespan in worms (Smith et al., 2005).",
                                    "locator": "Section: Introduction",
                                },
                                # 2. Ungrounded p-value (0.0005 absent from quote) -> triggers entailment repair!
                                {
                                    "source_id": "pmid:20074526",
                                    "statement": "Rapamycin further extended lifespan of chico1 heterozygotes (p = 0.0005).",
                                    "quote": "Rapamycin treatment of chico1 heterozygotes extended lifespan beyond rapamycin-treated controls (Figure 6A).",
                                    "locator": "Section: Results",
                                },
                            ],
                            "open_questions": [],
                        }
                    )
                # Repair pass removes the ungrounded p = 0.0005 so statement strictly matches quote
                return schema.model_validate(
                    {
                        "claims": [
                            {
                                "source_id": "pmid:20074526",
                                "statement": "Rapamycin treatment of chico1 heterozygotes extended lifespan beyond rapamycin-treated controls.",
                                "quote": "Rapamycin treatment of chico1 heterozygotes extended lifespan beyond rapamycin-treated controls (Figure 6A).",
                                "locator": "Section: Results",
                            }
                        ],
                        "open_questions": [],
                    }
                )
            raise ValueError(f"Unexpected schema {schema}")

    class StubICite:
        async def fetch_metrics(self, pmids: list[str]) -> dict[str, dict[str, object]]:
            return {"20074526": {"citation_count": 500, "citations_per_year": 31.0, "nih_rcr": 12.0, "is_research_article": True}}

    class StubNoOpOA:
        async def fetch_citing_works(self, *args, **kwargs) -> list[SourceRecord]:
            return []

    gw = GuardTestGateway()
    subagent = AimSubAgent(
        cfg=cfg,
        gateway=gw,
        connectors={"pubmed": FakeConn()},
        artifact_store=ArtifactStore(cfg.artifacts_dir, cfg.shared_cache_dir),
        icite=StubICite(),  # type: ignore[arg-type]
        openalex=StubNoOpOA(),  # type: ignore[arg-type]
    )
    sub = await subagent.run_aim(
        aim=node_map["A1.1"],
        parent_aim=node_map["A1"],
        aim_folder=folders["A1.1"],
        run_id="run_guard_test",
        profile=cfg.get_profile("gemini_neon"),
        perspective="gemini_neon",
        feedback_items=[],
        errors_ledger_text="",
    )

    assert gw.extract_calls == 2
    assert len(sub.claims) == 1
    kept = sub.claims[0]
    assert "chico1 heterozygotes" in kept.statement
    assert "0.0005" not in kept.statement
    # Single-source high-citation paper stays Tier 2A with independent_replications=0
    assert kept.evidence_tier == EvidenceTier.TIER_2A
    assert kept.independent_replications == 0
    assert kept.evidence[0].author_disjoint is False
