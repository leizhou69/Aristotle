"""Unit tests for aims parsing/diffing, quote verification, and independent-group replication quality tiers."""

from __future__ import annotations

from aristotle.aims import diff_aim_trees, parse_aims_markdown, postorder_aim_ids
from aristotle.connectors.base import make_work_group_id
from aristotle.domain.models import (
    AimDiffType,
    AuthorRef,
    EvidenceTier,
    InstitutionRef,
    SourceKind,
    SourceRecord,
)
from aristotle.quality import (
    assign_evidence_tier,
    authors_are_disjoint,
    evaluate_source_quality,
    verify_quote_against_source,
)


def test_parse_and_diff_aims_hierarchy() -> None:
    md_v1 = (
        "# Project Serpin\n\n"
        "## Aim 1 — RCL Diversity\n"
        "Question: How do RCL motifs vary?\n"
        "Organisms: Vertebrata\n\n"
        "### Aim 1.1 — Hormone Transport Serpins\n"
        "Databases: pubmed, uniprot\n"
    )
    nodes1, map1, normalized = parse_aims_markdown(md_v1)
    assert [n.aim_id for n in nodes1] == ["A1", "A1.1"]
    assert "{#A1}" in normalized and "{#A1.1}" in normalized
    leaves, parents = postorder_aim_ids(None, nodes1, map1)
    assert leaves == ["A1.1"]
    assert parents == ["A1"]

    md_v2 = (
        "# Project Serpin\n\n"
        "## Aim 1 — RCL Diversity {#A1}\n"
        "Question: How do RCL motifs vary?\n"
        "Organisms: Vertebrata\n"
        "Exclude: Plant serpins\n\n"
        "### Aim 1.2 — Structural Loop Insertion {#A1.2}\n"
        "Databases: pdb\n"
    )
    _, map2, _ = parse_aims_markdown(md_v2)
    diffs = {d.aim_id: d.diff_type for d in diff_aim_trees(map1, map2)}
    assert diffs["A1"] == AimDiffType.SCOPE_NARROWED
    assert diffs["A1.1"] == AimDiffType.RETIRED_AIM
    assert diffs["A1.2"] == AimDiffType.NEW_AIM


def test_mechanical_quote_verification_and_retraction_gate() -> None:
    src = SourceRecord(
        source_id="pmid:14525980",
        work_group_id="work:pmid:14525980",
        title="Ovalbumin reactive center loop",
        abstract="Ovalbumin lacks protease-inhibitory activity due to slow hinge-region insertion into beta-sheet A.",
    )
    ok, score = verify_quote_against_source(
        "Ovalbumin lacks protease inhibitory activity due to slow hinge region insertion",
        src,
    )
    assert ok and score >= 0.90

    bad_ok, _ = verify_quote_against_source(
        "Ovalbumin irreversibly inhibits neutrophil elastase at picomolar concentrations.",
        src,
    )
    assert not bad_ok

    retracted = src.model_copy(update={"is_retracted": True})
    ret_ok, _ = verify_quote_against_source(
        "Ovalbumin lacks protease-inhibitory activity due to slow hinge-region insertion into beta-sheet A.",
        retracted,
    )
    assert not ret_ok


def test_independent_group_corroboration_and_evidence_tiers() -> None:
    origin = SourceRecord(
        source_id="pmid:1001",
        work_group_id=make_work_group_id(doi="10.1038/s41586-019-0001-1", pmid="1001"),
        kind=SourceKind.PRIMARY_PAPER,
        pub_year=2019,
        title="Original discovery",
        authors=[
            AuthorRef(
                name="Alice Zhang",
                orcid="0000-0001-1111-1111",
                institutions=[InstitutionRef(name="Lab A", ror_id="ror_lab_a")],
            )
        ],
        raw_metadata={"cited_by_count": 48},
    )

    # Preprint of the exact same paper (linked journal DOI) must NOT count as independent replication
    same_work_preprint = SourceRecord(
        source_id="doi:10.1101/2019.01.01",
        work_group_id=make_work_group_id(
            doi="10.1101/2019.01.01",
            linked_journal_doi="10.1038/s41586-019-0001-1",
        ),
        kind=SourceKind.PRIMARY_PAPER,
        pub_year=2019,
        title="Preprint version",
        authors=[AuthorRef(name="Bob Unrelated", orcid="0000-0002-9999-9999")],
    )

    # Same-author follow-up must count as self_followup, NOT independent replication
    same_author_followup = SourceRecord(
        source_id="pmid:1002",
        work_group_id="work:pmid:1002",
        kind=SourceKind.PRIMARY_PAPER,
        pub_year=2021,
        title="Follow-up by same PI",
        authors=[
            AuthorRef(
                name="A. Zhang",
                orcid="0000-0001-1111-1111",
                institutions=[InstitutionRef(name="Lab A", ror_id="ror_lab_a")],
            )
        ],
    )

    q_self_only = evaluate_source_quality(
        origin,
        citing_works=[same_work_preprint, same_author_followup],
        current_year=2026,
    )
    assert q_self_only.independent_citing_groups == 0
    assert q_self_only.self_followup_count == 1

    # Disjoint group follow-up promotes to Tier 1
    disjoint_followup = SourceRecord(
        source_id="pmid:2005",
        work_group_id="work:pmid:2005",
        kind=SourceKind.PRIMARY_PAPER,
        pub_year=2023,
        title="Independent replication",
        authors=[
            AuthorRef(
                name="Carlos Rivera",
                orcid="0000-0003-2222-3333",
                institutions=[InstitutionRef(name="Institute B", ror_id="ror_inst_b")],
            )
        ],
    )
    assert authors_are_disjoint(origin.authors, disjoint_followup.authors)

    q_verified = evaluate_source_quality(
        origin,
        citing_works=[same_author_followup, disjoint_followup],
        icite_row={"citation_count": 52, "citations_per_year": 7.4, "nih_rcr": 2.8, "nih_percentile": 89.0},
        current_year=2026,
    )
    assert q_verified.independent_citing_groups == 1
    # Mere independent citing groups keep a single-source paper at Tier 2A (never inflate to Tier 1!)
    assert assign_evidence_tier(origin, q_verified, current_year=2026) == EvidenceTier.TIER_2A
    # Verified claim-level independent replication on full text promotes to Tier 1
    tier = assign_evidence_tier(
        origin,
        q_verified,
        independent_replications=1,
        is_abstract_only=False,
        current_year=2026,
    )
    assert tier == EvidenceTier.TIER_1
    # Abstract-only claims cannot earn Tier 1 even when independent_replications >= 1
    assert (
        assign_evidence_tier(
            origin,
            q_verified,
            independent_replications=1,
            is_abstract_only=True,
            current_year=2026,
        )
        == EvidenceTier.TIER_2A
    )

    # Old paper (>3 yr) with low citations and 0 independent groups -> Tier_2B (Unfollowed Primary)
    unfollowed = SourceRecord(
        source_id="pmid:3009",
        work_group_id="work:pmid:3009",
        kind=SourceKind.PRIMARY_PAPER,
        pub_year=2018,
        title="Never followed up finding",
        authors=[AuthorRef(name="Dana Smith", orcid="0000-0004-4444-4444")],
        raw_metadata={"cited_by_count": 2},
    )
    q_unfollowed = evaluate_source_quality(unfollowed, citing_works=[], current_year=2026)
    assert assign_evidence_tier(unfollowed, q_unfollowed, current_year=2026) == EvidenceTier.TIER_2B

    # Contradicted claim -> Contested
    assert assign_evidence_tier(origin, q_verified, contradicting_groups=1, current_year=2026) == EvidenceTier.CONTESTED
