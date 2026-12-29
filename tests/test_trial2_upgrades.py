"""Unit and integration tests for Trial 2 upgrades:
1. Multi-source `fetch_citing_works()` (OpenAlex + iCite/PubMed efetch/elink + Europe PMC) & OPENALEX_MAILTO warning
2. Review/editorial Tier 3 capping and exclusion from independent replication counts
3. Parent roll-up narrative rendering in `wiki/aims/A*.md`
4. Re-run claim deduplication & orphaned stub directory pruning/archiving
5. Local PDF full-text extraction (multi-Aim tagging, page/section provenance) & PMC/Europe PMC OA XML extraction
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import httpx
import pytest

from aristotle.agents.coordinator import Coordinator
from aristotle.agents.subagent import (
    AimSubAgent,
    format_source_affiliations,
    select_fulltext_for_extraction,
    source_matches_affiliation_exclusion,
)
from aristotle.aims import ensure_aim_folder_tree, load_aims_file, prune_orphaned_aim_dirs
from aristotle.artifacts.store import ArtifactStore, extract_pdf_text
from aristotle.connectors.base import (
    OPENALEX_MAILTO_WARNING,
    ConnectorResult,
    is_non_primary_publication_type,
    make_work_group_id,
)
from aristotle.connectors.europepmc import (
    EuropePMCConnector,
    parse_europepmc_item,
    parse_jats_fulltext_xml,
)
from aristotle.connectors.local_mcp import import_local_file
from aristotle.connectors.openalex_icite import (
    ICiteConnector,
    OpenAlexConnector,
    fetch_citing_works_multi_source,
    parse_openalex_work,
)
from aristotle.connectors.pubmed import PubMedConnector, parse_pubmed_xml
from aristotle.domain.models import (
    AimNode,
    AuthorRef,
    ClaimRecord,
    DiscoverySubmission,
    EvidenceItem,
    EvidenceTier,
    InstitutionRef,
    SourceKind,
    SourceQuality,
    SourceRecord,
)
from aristotle.models.gateway import DeterministicMockGateway
from aristotle.quality import (
    assign_evidence_tier,
    authors_are_disjoint,
    evaluate_source_quality,
)
from aristotle.store.repository import RepositoryBroker, claims_are_near_duplicate
from aristotle.wiki.compiler import WikiCompiler
from aristotle.workspace import init_workspace, lint_workspace


def _make_minimal_pdf(path: Path, pages_text: list[str]) -> Path:
    """Create a real readable multi-page PDF with text streams (no external font dependencies)."""
    # Build minimal valid PDF 1.4 with Helvetica Type1 font and one stream per page
    objects: list[bytes] = []

    def _add(obj_bytes: bytes) -> int:
        objects.append(obj_bytes)
        return len(objects)

    catalog_id = _add(b"")  # placeholder 1
    pages_id = _add(b"")  # placeholder 2
    font_id = _add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids: list[int] = []
    for ptxt in pages_text:
        lines = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in ptxt.splitlines()]
        stream_ops = ["BT", "/F1 11 Tf", "50 750 Td", "14 TL"]
        for i, ln in enumerate(lines):
            if i == 0:
                stream_ops.append(f"({ln}) Tj")
            else:
                stream_ops.append(f"T* ({ln}) Tj")
        stream_ops.append("ET")
        stream_bytes = "\n".join(stream_ops).encode("latin-1", errors="replace")
        content_id = _add(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream"
        )
        pid = _add(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(pid)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    path.write_bytes(bytes(out))
    return path


@pytest.mark.asyncio
async def test_multi_source_citing_works_resilient_to_openalex_429() -> None:
    """OpenAlex HTTP 429 must NOT zero out `independent_citing_groups` for biomedical PMIDs."""
    origin = SourceRecord(
        source_id="pmid:40542165",
        work_group_id=make_work_group_id(doi="10.1038/s41589-025-01929-w", pmid="40542165"),
        kind=SourceKind.PRIMARY_PAPER,
        pmid="40542165",
        doi="10.1038/s41589-025-01929-w",
        pub_year=2025,
        title="Accurate de novo design of high-affinity protein-binding macrocycles",
        authors=[AuthorRef(name="Rettie SA"), AuthorRef(name="Baker D")],
        is_peer_reviewed=True,
    )

    # PubMed efetch XML for iCite cited_by PMIDs:
    # 50000001 = independent primary paper (disjoint authors)
    # 50000002 = same-group follow-up (David Baker)
    # 50000003 = Review (must be excluded from replication count)
    efetch_xml = """<?xml version="1.0"?>
    <PubmedArticleSet>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>50000001</PMID>
          <Article>
            <Journal><Title>Nature Chemistry</Title><JournalIssue><PubDate><Year>2026</Year></PubDate></JournalIssue></Journal>
            <ArticleTitle>Independent validation of cyclic diffusion binders</ArticleTitle>
            <AuthorList>
              <Author><LastName>Rivera</LastName><ForeName>Carlos</ForeName></Author>
            </AuthorList>
            <PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>
          </Article>
        </MedlineCitation>
        <PubmedData><ArticleIdList><ArticleId IdType="doi">10.1038/indep-1</ArticleId></ArticleIdList></PubmedData>
      </PubmedArticle>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>50000002</PMID>
          <Article>
            <Journal><Title>Science</Title><JournalIssue><PubDate><Year>2026</Year></PubDate></JournalIssue></Journal>
            <ArticleTitle>Follow-up macrocycles from the same lab</ArticleTitle>
            <AuthorList>
              <Author><LastName>Baker</LastName><ForeName>David</ForeName></Author>
            </AuthorList>
            <PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>
          </Article>
        </MedlineCitation>
        <PubmedData><ArticleIdList><ArticleId IdType="doi">10.1126/self-1</ArticleId></ArticleIdList></PubmedData>
      </PubmedArticle>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>50000003</PMID>
          <Article>
            <Journal><Title>Nat Rev Drug Discov</Title><JournalIssue><PubDate><Year>2026</Year></PubDate></JournalIssue></Journal>
            <ArticleTitle>Review of macrocyclic peptide design</ArticleTitle>
            <AuthorList>
              <Author><LastName>Patel</LastName><ForeName>Maya</ForeName></Author>
            </AuthorList>
            <PublicationTypeList>
              <PublicationType>Journal Article</PublicationType>
              <PublicationType>Review</PublicationType>
            </PublicationTypeList>
          </Article>
        </MedlineCitation>
      </PubmedArticle>
    </PubmedArticleSet>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.openalex.org" in url:
            return httpx.Response(429, json={"error": "rate limited"})
        if "icite.od.nih.gov" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "pmid": 40542165,
                            "citation_count": 77,
                            "citations_per_year": 38.5,
                            "relative_citation_ratio": 18.3,
                            "nih_percentile": 99.1,
                            "is_research_article": True,
                            "cited_by": [50000001, 50000002, 50000003],
                        }
                    ]
                },
            )
        if "efetch.fcgi" in url:
            return httpx.Response(200, text=efetch_xml)
        if "/MED/40542165/citations" in url:
            return httpx.Response(
                200,
                json={
                    "citationList": {
                        "citation": [
                            # Duplicate of 50000001 (must be deduplicated, not double-counted!)
                            {
                                "id": "50000001",
                                "source": "MED",
                                "title": "Independent validation of cyclic diffusion binders",
                                "authorString": "Rivera C.",
                                "pubYear": "2026",
                                "pubType": "journal article",
                            },
                            # Additional unique independent MED paper from Europe PMC
                            {
                                "id": "50000004",
                                "source": "MED",
                                "title": "Orthogonal cyclic binder benchmark",
                                "authorString": "Chen L, Kim S.",
                                "pubYear": "2026",
                                "pubType": "journal article",
                            },
                            # Preprint (excluded from Tier 1 replication)
                            {
                                "id": "PPR999999",
                                "source": "PPR",
                                "title": "Preprint citing RFpeptides",
                                "authorString": "Wu X.",
                                "pubYear": "2026",
                                "pubType": "preprint",
                            },
                        ]
                    }
                },
            )
        if "ebi.ac.uk/europepmc/webservices/rest/search" in url:
            return httpx.Response(
                200,
                json={
                    "resultList": {
                        "result": [
                            {
                                "id": "50000004",
                                "pmid": "50000004",
                                "doi": "10.1021/indep-2",
                                "source": "MED",
                                "title": "Orthogonal cyclic binder benchmark",
                                "pubYear": "2026",
                                "pubTypeList": {"pubType": ["Journal Article"]},
                                "authorList": {
                                    "author": [
                                        {"firstName": "Lin", "lastName": "Chen", "fullName": "Chen L"},
                                        {"firstName": "Soo", "lastName": "Kim", "fullName": "Kim S"},
                                    ]
                                },
                            }
                        ]
                    }
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        icite = ICiteConnector(client=client)
        oa = OpenAlexConnector(client=client)
        pm = PubMedConnector(client=client)
        epmc = EuropePMCConnector(client=client)

        icite_map = await icite.fetch_metrics(["40542165"])
        assert icite_map["40542165"]["cited_by"] == ["50000001", "50000002", "50000003"]

        citing = await fetch_citing_works_multi_source(
            origin,
            openalex=oa,
            pubmed=pm,
            europepmc=epmc,
            icite_row=icite_map["40542165"],
            max_citing=20,
        )
        # 50000001 deduplicated across PubMed + Europe PMC; 50000002, 50000003, 50000004, PPR999999 -> 5 unique
        assert len(citing) == 5

        qual = evaluate_source_quality(
            origin,
            citing_works=citing,
            icite_row=icite_map["40542165"],
            current_year=2026,
        )
        # Disjoint primary papers: 50000001 and 50000004 -> 2 independent citing groups
        # Same-group follow-up (Baker D vs David Baker): 1 self follow-up
        # Review (50000003) and Preprint (PPR999999): excluded!
        assert qual.independent_citing_groups == 2
        assert qual.self_followup_count == 1
        # Citation-only citing groups keep single-source primary paper at Tier 2A; verified claim replication earns Tier 1
        assert assign_evidence_tier(origin, qual, current_year=2026) == EvidenceTier.TIER_2A
        assert assign_evidence_tier(origin, qual, independent_replications=1, current_year=2026) == EvidenceTier.TIER_1


@pytest.mark.asyncio
async def test_pubmed_elink_fallback_when_icite_has_no_cited_by() -> None:
    """PubMed `fetch_citing_works()` falls back to NCBI `elink` (`pubmed_pubmed_citedin`) when iCite `cited_by` is absent."""
    efetch_xml = """<?xml version="1.0"?>
    <PubmedArticleSet>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>60000001</PMID>
          <Article>
            <ArticleTitle>Elink citing study</ArticleTitle>
            <AuthorList><Author><LastName>Gomez</LastName><ForeName>Elena</ForeName></Author></AuthorList>
            <PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>
          </Article>
        </MedlineCitation>
      </PubmedArticle>
    </PubmedArticleSet>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "elink.fcgi" in url:
            return httpx.Response(
                200,
                json={"linksets": [{"linksetdbs": [{"linkname": "pubmed_pubmed_citedin", "links": ["60000001"]}]}]},
            )
        if "efetch.fcgi" in url:
            return httpx.Response(200, text=efetch_xml)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pm = PubMedConnector(client=client)
        works = await pm.fetch_citing_works("33723038", cited_by_pmids=None, max_citing=10)
        assert len(works) == 1
        assert works[0].pmid == "60000001"


def test_review_and_editorial_capped_at_tier3_and_excluded_from_replication() -> None:
    """Reviews, systematic reviews, editorials, comments, and perspectives must cap at Tier 3 across all connectors."""
    assert is_non_primary_publication_type(["Journal Article", "Review"])
    assert is_non_primary_publication_type(["Systematic Review"])
    assert is_non_primary_publication_type(["Editorial"])
    assert is_non_primary_publication_type(["Comment"])
    assert is_non_primary_publication_type(["Perspective"])
    assert not is_non_primary_publication_type(["Journal Article", "Research Support, N.I.H., Extramural"])

    # PubMed Editorial
    pm_editorial_xml = """<?xml version="1.0"?>
    <PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>70000001</PMID><Article>
      <ArticleTitle>Editorial on peptide AI</ArticleTitle>
      <AuthorList><Author><LastName>Smith</LastName><ForeName>Jane</ForeName></Author></AuthorList>
      <PublicationTypeList><PublicationType>Editorial</PublicationType></PublicationTypeList>
    </Article></MedlineCitation></PubmedArticle></PubmedArticleSet>
    """
    pm_ed = parse_pubmed_xml(pm_editorial_xml)[0]
    assert pm_ed.kind == SourceKind.REVIEW

    # Europe PMC review stored only in pubTypeList (like pmid:42957812!)
    epmc_rev = parse_europepmc_item(
        {
            "id": "42957812",
            "pmid": "42957812",
            "doi": "10.1038/s44386-026-00090-1",
            "source": "MED",
            "title": "Physicochemical rule-embedded generative modeling",
            "pubYear": "2026",
            "pubTypeList": {"pubType": ["review-article", "Review", "Journal Article"]},
            "authorList": {"author": [{"firstName": "Y", "lastName": "Wang"}]},
        }
    )
    assert epmc_rev.kind == SourceKind.REVIEW

    # OpenAlex editorial
    oa_ed = parse_openalex_work(
        {
            "id": "https://openalex.org/W123456",
            "type": "editorial",
            "title": "Perspective on cyclic binders",
            "publication_year": 2026,
            "cited_by_count": 50,
            "authorships": [{"author": {"display_name": "Alex Lee"}, "institutions": []}],
        }
    )
    assert oa_ed.kind == SourceKind.REVIEW

    # Even with high citations and independent citing works, reviews/editorials MUST stay Tier 3
    for src in (pm_ed, epmc_rev, oa_ed):
        q = evaluate_source_quality(src, citing_works=[], current_year=2026)
        assert assign_evidence_tier(src, q, independent_replications=5, current_year=2026) == EvidenceTier.TIER_3

    # Even if a source arrived as PRIMARY_PAPER, iCite is_research_article=False caps it at Tier 3
    misclassified_comment = SourceRecord(
        source_id="pmid:70000099",
        work_group_id="work:pmid:70000099",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="70000099",
        pub_year=2026,
        title="Comment on macrocycle folding",
        authors=[AuthorRef(name="Nadia Ortiz")],
        is_peer_reviewed=True,
        raw_metadata={"publication_types": ["comment"]},
    )
    q_comm = evaluate_source_quality(
        misclassified_comment,
        icite_row={"citation_count": 20, "is_research_article": False},
        current_year=2026,
    )
    assert assign_evidence_tier(misclassified_comment, q_comm, current_year=2026) == EvidenceTier.TIER_3

    # Verify author format matching between Europe PMC ("Bryant P") and PubMed ("Patrick Bryant")
    assert not authors_are_disjoint([AuthorRef(name="Bryant P")], [AuthorRef(name="Patrick Bryant")])
    assert authors_are_disjoint([AuthorRef(name="Bryant P")], [AuthorRef(name="Carlos Rivera")])


@pytest.mark.asyncio
async def test_parent_rollup_rendered_in_wiki_and_no_empty_placeholder(tmp_path: Path) -> None:
    """Parent Aim wiki page renders Synthesis Across Sub-Aims, Cross-Aim Contradictions, and Open Questions."""
    cfg = init_workspace(tmp_path / "ws_rollup", project_name="Rollup Test")
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    folders = ensure_aim_folder_tree(cfg.raw_aims_dir, nodes, node_map)

    a1 = node_map["A1"]
    a1_summary = folders["A1"] / f"{a1.slug}_summary.md"
    a1_summary.write_text(
        "---\naim_id: A1\nslug: A1_test\n---\n"
        "# A1 — Parent Aim (Parent Roll-Up)\n\n"
        "## Synthesis Across Sub-Aims\n"
        "Across A1.1 and A1.2, diffusion methods excel in speed while Rosetta covers D-amino acids.\n\n"
        "## Sub-Aim Pointers\n- A1.1\n\n"
        "## Cross-Aim Contradictions\n"
        "- Free-solution prediction accuracy conflicts between AfCycDesign and Boltz-2 benchmarks.\n\n"
        "## Open Questions\n"
        "- What are matched wet-lab hit rates across identical benchmark targets?\n",
        encoding="utf-8",
    )

    compiler = WikiCompiler(cfg, broker, DeterministicMockGateway())
    await compiler.compile_workspace(profile_name="mock")

    wiki_a1 = (cfg.wiki_dir / "aims" / "A1.md").read_text(encoding="utf-8")
    assert "## Synthesis Across Sub-Aims" in wiki_a1
    assert "diffusion methods excel in speed" in wiki_a1
    assert "## Cross-Aim Contradictions" in wiki_a1
    assert "Free-solution prediction accuracy conflicts" in wiki_a1
    assert "## Open Questions" in wiki_a1
    assert "matched wet-lab hit rates" in wiki_a1
    # Must NOT show the empty placeholder right under the parent heading
    parent_section = wiki_a1.split("### A1.1")[0]
    assert "*No verified claims recorded yet for this scope.*" not in parent_section


def test_claim_deduplication_and_orphaned_stub_pruning(tmp_path: Path) -> None:
    """Back-to-back re-runs deduplicate claims for (aim_id, source_id); orphaned stub dirs are pruned cleanly."""
    assert claims_are_near_duplicate(
        "On a benchmark of 17 ncAA-containing cyclic peptides, CyclicBoltz1 achieved the lowest mean C-alpha RMSD of 2.132 A.",
        "On a benchmark of 17 ncAA-containing cyclic peptides, CyclicBoltz1 achieved the lowest mean C-alpha RMSD of 2.132 A.",
        "On a benchmark of 17 ncAA-containing cyclic peptides, CyclicBoltz1 achieved the lowest mean Cα-RMSD of 2.132 Å.",
        "On a benchmark of 17 ncAA-containing cyclic peptides, CyclicBoltz1 achieved the lowest mean Cα-RMSD of 2.132 Å.",
    )

    cfg = init_workspace(tmp_path / "ws_hygiene", project_name="Hygiene Test")
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    src = SourceRecord(
        source_id="pmid:43168463",
        work_group_id="work:pmid:43168463",
        title="CyclicBoltz1",
        abstract="On a benchmark of 17 ncAA-containing cyclic peptides, CyclicBoltz1 achieved the lowest mean C-alpha RMSD of 2.132 A.",
    )
    qual = SourceQuality(source_id="pmid:43168463")

    def _make_sub(run_id: str, cid: str, ev_id: str, stmt: str) -> DiscoverySubmission:
        return DiscoverySubmission(
            aim_id="A1.1",
            run_id=run_id,
            perspective="gemini_neon",
            sources=[src],
            qualities=[qual],
            claims=[
                ClaimRecord(
                    claim_id=cid,
                    aim_id="A1.1",
                    run_id=run_id,
                    perspective="gemini_neon",
                    statement=stmt,
                    evidence_tier=EvidenceTier.TIER_2A,
                    evidence=[
                        EvidenceItem(
                            evidence_id=ev_id,
                            claim_id=cid,
                            source_id="pmid:43168463",
                            quote=src.abstract,
                            locator="abstract",
                        )
                    ],
                )
            ],
        )

    broker.commit_discovery_sync(
        _make_sub("run_1", "clm_11111111", "ev_11111111", "CyclicBoltz1 achieved mean C-alpha RMSD of 2.132 A on 17 ncAA cyclic peptides.")
    )
    broker.commit_discovery_sync(
        _make_sub("run_2", "clm_22222222", "ev_22222222", "CyclicBoltz1 achieved mean Cα-RMSD of 2.132 Å on 17 ncAA cyclic peptides.")
    )
    active = broker.get_claims_for_aim("A1.1")
    assert len(active) == 1
    assert active[0].claim_id == "clm_22222222"
    assert active[0].supersedes_claim_id == "clm_11111111"

    # Orphaned pre-revision stub directory pruning vs populated orphan archiving
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    folders = ensure_aim_folder_tree(cfg.raw_aims_dir, nodes, node_map)

    empty_orphan = cfg.raw_aims_dir / "A1_old_pre_revision_title"
    empty_orphan.mkdir()
    (empty_orphan / "A1_old_pre_revision_title_summary.md").write_text(
        "---\naim_id: A1\nstatus: initialized\n---\n*No discovery runs recorded yet.*\n",
        encoding="utf-8",
    )
    (empty_orphan / "A1_old_pre_revision_title_history.md").write_text(
        "# History\n- Initialized folder structure from `aims.md`.\n",
        encoding="utf-8",
    )

    populated_orphan = cfg.raw_aims_dir / "A9_retired_populated_aim"
    populated_orphan.mkdir()
    (populated_orphan / "pmid_123_clm_abc_evidence.md").write_text("# Evidence", encoding="utf-8")

    # Lint detects orphans before pruning
    pre_lint = lint_workspace(cfg, broker)
    assert not pre_lint["clean"]
    assert len(pre_lint["orphaned_aim_dirs"]) == 2

    report = prune_orphaned_aim_dirs(cfg.raw_aims_dir, folders)
    assert "A1_old_pre_revision_title" in report["pruned"]
    assert "A9_retired_populated_aim" in report["archived"]
    assert not empty_orphan.exists()
    assert not populated_orphan.exists()
    assert any((cfg.raw_dir / "archived_aims").glob("*A9_retired_populated_aim"))


@pytest.mark.asyncio
async def test_local_pdf_fulltext_extraction_multi_aim_and_mock_run(tmp_path: Path) -> None:
    """Local PDF imported with multiple Aims is parsed with page/section provenance and extracted in `--profile mock`."""
    cfg = init_workspace(tmp_path / "ws_pdf", project_name="PDF Smoke Test")
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    store = ArtifactStore(cfg.artifacts_dir, cfg.shared_cache_dir)

    pdf_path = _make_minimal_pdf(
        tmp_path / "rfpeptides_sample.pdf",
        [
            "Abstract\nRFpeptides designs high-affinity macrocycles using denoising diffusion.",
            "Results\nAgainst GABARAP, RFpeptides yielded PDB 9BT7 with Kd of 6 nM and a 4/20 experimental hit rate. Scrambled negative controls showed no detectable binding by SPR.",
        ],
    )
    extracted = extract_pdf_text(pdf_path)
    assert "[Page 1 | Section: Abstract]" in extracted
    assert "[Page 2 | Section: Results]" in extracted
    assert "PDB 9BT7" in extracted

    art, src, seqs, structs = import_local_file(
        pdf_path,
        store,
        aim_ids=["A1.1", "A1.2"],
        note="RFpeptides PMID 40542165",
    )
    assert art.aim_ids == ["A1.1", "A1.2"]
    assert src.pmid == "40542165"
    assert src.is_peer_reviewed is True
    assert "PDB 9BT7" in src.full_text

    with broker._writer_conn() as conn:
        broker._upsert_source(conn, src)
    broker.record_artifact(art, sequences=seqs, structures=structs)

    # Verify rebuild preserves artifact_aims links!
    counts = broker.rebuild_from_state()
    assert counts["artifact_aims"] == 2
    assert len(broker.get_kept_local_sources_for_aim("A1.1")) == 1
    assert len(broker.get_kept_local_sources_for_aim("A1.2")) == 1

    # Run offline `--profile mock` Coordinator with NO external connectors
    coord = Coordinator(cfg=cfg, broker=broker)
    res = await coord.run(scope_aim_id="A1", profile_name="mock", perspective="mock_pdf")
    assert res["verified_claims"] >= 2

    claims_a11 = broker.get_claims_for_aim("A1.1")
    claims_a12 = broker.get_claims_for_aim("A1.2")
    assert len(claims_a11) >= 1 and len(claims_a12) >= 1
    assert any("Page " in ev.locator for c in claims_a11 for ev in c.evidence)

    # Lint passes with mechanically verified verbatim quotes from the PDF
    assert lint_workspace(cfg, broker)["clean"] is True


@pytest.mark.asyncio
async def test_jats_oa_fulltext_xml_and_subagent_extraction(tmp_path: Path) -> None:
    """PMC/Europe PMC JATS XML parser extracts sections & tables, skips references, and feeds AimSubAgent."""
    sample_jats = """<?xml version="1.0"?>
    <article>
      <front><article-meta><abstract><p>Macrocyclic binders designed against MCL1.</p></abstract></article-meta></front>
      <body>
        <sec>
          <title>Results</title>
          <p>Design MC-1 bound MCL1 with Kd = 42 nM by SPR and co-crystal structure PDB 8XYZ matched at 0.9 A RMSD.</p>
          <table-wrap>
            <label>Table 1</label>
            <caption><p>Experimental hit rates and Kd values</p></caption>
            <table><tr><th>Target</th><th>Hit Rate</th><th>Best Kd</th></tr><tr><td>MCL1</td><td>3/18</td><td>42 nM</td></tr></table>
          </table-wrap>
        </sec>
        <sec>
          <title>References</title>
          <p>1. Irrelevant citation that should be skipped.</p>
        </sec>
      </body>
    </article>
    """
    parsed = parse_jats_fulltext_xml(sample_jats)
    assert "[Section: Results]" in parsed
    assert "PDB 8XYZ" in parsed
    assert "[Table: Table 1" in parsed
    assert "3/18 | 42 nM" in parsed
    assert "Irrelevant citation" not in parsed

    # Verify chunk selection keeps high-signal quantitative sections
    aim = AimNode(aim_id="A1.3", slug="A1.3_diff", title="Diffusion macrocycle design", question="What are hit rates and PDB IDs?")
    selected = select_fulltext_for_extraction(parsed, aim, max_chars=2000)
    assert "PDB 8XYZ" in selected

    # Verify EuropePMCConnector.fetch_fulltext_xml works over mocked HTTP
    def handler(request: httpx.Request) -> httpx.Response:
        if "/PMC9999999/fullTextXML" in str(request.url):
            return httpx.Response(200, text=sample_jats)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        epmc = EuropePMCConnector(client=client)
        ft = await epmc.fetch_fulltext_xml("PMC9999999")
        assert "PDB 8XYZ" in ft

        # Also verify AimSubAgent automatically fetches OA full-text XML for a PMCID-bearing paper
        ws = init_workspace(tmp_path / "ws_oa_xml", project_name="OA XML Test")
        nodes, node_map = load_aims_file(ws.aims_path, write_missing_ids=False)
        folders = ensure_aim_folder_tree(ws.raw_aims_dir, nodes, node_map)

        class FakePMCIDConnector:
            name = "pubmed"

            async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
                return ConnectorResult(
                    sources=[
                        SourceRecord(
                            source_id="pmid:88888888",
                            work_group_id="work:pmid:88888888",
                            kind=SourceKind.PRIMARY_PAPER,
                            pmid="88888888",
                            pmcid="PMC9999999",
                            title="OA Macrocycle Binder Paper",
                            abstract="Short abstract without PDB ID.",
                            pub_year=2025,
                            authors=[AuthorRef(name="Alice Chen")],
                            is_peer_reviewed=True,
                        )
                    ]
                )

        subagent = AimSubAgent(
            cfg=ws,
            gateway=DeterministicMockGateway(),
            connectors={"pubmed": FakePMCIDConnector(), "europepmc": epmc},
            artifact_store=ArtifactStore(ws.artifacts_dir, ws.shared_cache_dir),
            icite=ICiteConnector(client=client),
            openalex=OpenAlexConnector(client=client),
            pubmed=PubMedConnector(client=client),
            europepmc=epmc,
        )
        # Use a non-mock model label with DeterministicMockGateway to exercise the OA XML fetch branch
        prof = ws.get_profile("default")
        sub = await subagent.run_aim(
            aim=node_map["A1.1"],
            parent_aim=node_map["A1"],
            aim_folder=folders["A1.1"],
            run_id="run_oa_test",
            profile=prof,
            perspective="test",
            feedback_items=[],
            errors_ledger_text="",
        )
        assert any("PDB 8XYZ" in s.full_text for s in sub.sources)
        assert any("Section:" in ev.locator for c in sub.claims for ev in c.evidence)


@pytest.mark.asyncio
async def test_openalex_mailto_startup_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-mock run without OPENALEX_MAILTO emits a clear startup warning."""
    monkeypatch.delenv("OPENALEX_MAILTO", raising=False)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)

    cfg = init_workspace(tmp_path / "ws_warn", project_name="Warn Test")

    class DummyLiveLikeGateway(DeterministicMockGateway):
        pass

    class EmptyConn:
        name = "pubmed"

        async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
            return ConnectorResult()

    coord = Coordinator(
        cfg=cfg,
        gateway=DummyLiveLikeGateway(),
        connectors={"pubmed": EmptyConn(), "openalex": EmptyConn()},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        res = await coord.run(
            scope_aim_id="A1.1",
            profile_name="default",
            model_override="gemini/gemini-2.5-pro",
            compile_wiki=False,
        )
    assert any(OPENALEX_MAILTO_WARNING in str(w.message) for w in caught)
    assert OPENALEX_MAILTO_WARNING in res["warnings"]
    manifest_files = list(cfg.raw_runs_dir.glob("run_*/manifest.json"))
    assert len(manifest_files) == 1
    manifest = json.loads(manifest_files[0].read_text(encoding="utf-8"))
    assert OPENALEX_MAILTO_WARNING in manifest["warnings"]

    # Ensure AimSubAgent is importable and clean
    assert AimSubAgent is not None


def test_upsert_source_preserves_fulltext_and_sync_review_tiers(tmp_path: Path) -> None:
    """Second Sub-Aim committing abstract-only source must NOT clobber full_text; review kind caps legacy Tier_2A claims."""
    cfg = init_workspace(tmp_path / "ws_preserve", project_name="Preserve Test")
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)

    src_full = SourceRecord(
        source_id="pmid:40305587",
        work_group_id="work:pmid:40305587",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="40305587",
        pmcid="PMC12043242",
        title="CyclicChamp",
        abstract="Short abstract.",
        full_text="[Section: Results]\nCyclicChamp sampled 24-residue macrocycles with RMSD 0.8 A.",
    )
    src_empty_ft = SourceRecord(
        source_id="pmid:40305587",
        work_group_id="work:pmid:40305587",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="40305587",
        title="CyclicChamp",
        abstract="Short abstract.",
        full_text="",
    )
    broker.commit_discovery_sync(
        DiscoverySubmission(
            aim_id="A1.2",
            run_id="run_a",
            perspective="p1",
            sources=[src_full],
            qualities=[SourceQuality(source_id="pmid:40305587")],
            claims=[],
        )
    )
    broker.commit_discovery_sync(
        DiscoverySubmission(
            aim_id="A2.1",
            run_id="run_a",
            perspective="p1",
            sources=[src_empty_ft],
            qualities=[SourceQuality(source_id="pmid:40305587")],
            claims=[],
        )
    )
    smap = broker.get_sources_map()
    assert "CyclicChamp sampled 24-residue macrocycles" in smap["pmid:40305587"]["full_text"]

    # Legacy Tier_2A claim on a source later reclassified as `review` gets capped at Tier_3
    rev_src_old = SourceRecord(
        source_id="pmid:42957812",
        work_group_id="work:pmid:42957812",
        kind=SourceKind.PRIMARY_PAPER,
        pmid="42957812",
        title="Review paper",
        abstract="We review constrained peptide design methods across generative families.",
    )
    broker.commit_discovery_sync(
        DiscoverySubmission(
            aim_id="A2.1",
            run_id="run_old",
            perspective="p1",
            sources=[rev_src_old],
            qualities=[SourceQuality(source_id="pmid:42957812")],
            claims=[
                ClaimRecord(
                    claim_id="clm_legacy_rev",
                    aim_id="A2.1",
                    run_id="run_old",
                    perspective="p1",
                    statement="Review of constrained peptide generative models.",
                    evidence_tier=EvidenceTier.TIER_2A,
                    evidence=[
                        EvidenceItem(
                            evidence_id="ev_legacy_rev",
                            claim_id="clm_legacy_rev",
                            source_id="pmid:42957812",
                            quote=rev_src_old.abstract,
                            locator="abstract",
                        )
                    ],
                )
            ],
        )
    )
    rev_src_new = rev_src_old.model_copy(update={"kind": SourceKind.REVIEW})
    broker.commit_discovery_sync(
        DiscoverySubmission(
            aim_id="A1.4",
            run_id="run_new",
            perspective="p1",
            sources=[rev_src_new],
            qualities=[SourceQuality(source_id="pmid:42957812")],
            claims=[],
        )
    )
    a21_claims = broker.get_claims_for_aim("A2.1")
    assert len(a21_claims) == 1
    assert a21_claims[0].evidence_tier == EvidenceTier.TIER_3


def test_author_affiliations_jats_openalex_and_exclusion_filter() -> None:
    """Author affiliations are preserved from JATS XML & OpenAlex and enforced against affiliation Exclude rules."""
    excludes = [
        "publications whose corresponding author is affiliated with a Chinese institution (China, P. R. China, People's Republic of China)"
    ]
    cn_src = SourceRecord(
        source_id="pmid:90000001",
        work_group_id="work:pmid:90000001",
        title="Study from Beijing",
        authors=[
            AuthorRef(name="Wei Li", institutions=[InstitutionRef(name="Tsinghua University, Beijing, China")]),
            AuthorRef(
                name="Jun Zhang",
                institutions=[InstitutionRef(name="Peking University, Beijing, P. R. China. Electronic address: jz@pku.edu.cn")],
            ),
        ],
    )
    us_src = SourceRecord(
        source_id="pmid:90000002",
        work_group_id="work:pmid:90000002",
        title="Study from Seattle",
        authors=[
            AuthorRef(name="Wei Li", institutions=[InstitutionRef(name="Tsinghua University, Beijing, China")]),
            AuthorRef(
                name="David Baker",
                institutions=[InstitutionRef(name="University of Washington, Seattle, WA, USA. Electronic address: dabaker@uw.edu")],
            ),
        ],
    )
    assert source_matches_affiliation_exclusion(cn_src, excludes) is True
    assert source_matches_affiliation_exclusion(us_src, excludes) is False

    info = format_source_affiliations(us_src)
    assert "David Baker" in info["corresponding_or_last_author"]
    assert any("Seattle, WA, USA" in a for a in info["corresponding_or_last_affiliations"])

    # OpenAlex country_code is appended to institution display_name
    oa_rec = parse_openalex_work(
        {
            "id": "https://openalex.org/W999",
            "type": "article",
            "title": "OA Test",
            "publication_year": 2025,
            "authorships": [
                {
                    "author": {"display_name": "Jane Doe"},
                    "institutions": [{"display_name": "ETH Zurich", "country_code": "CH"}],
                }
            ],
        }
    )
    assert oa_rec.authors[0].institutions[0].name == "ETH Zurich (CH)"

    # JATS XML extracts <aff> and <corresp> into [Section: Author Affiliations]
    jats = (
        "<article><front><article-meta>"
        "<aff>Department of Chemistry, MIT, Cambridge, MA, USA</aff>"
        "<corresp>Correspondence: prof@mit.edu</corresp>"
        "</article-meta></front><body><sec><title>Methods</title>"
        "<p>Cyclic peptides were custom synthesized by GenScript at >95% purity.</p>"
        "</sec></body></article>"
    )
    parsed = parse_jats_fulltext_xml(jats)
    assert "[Section: Author Affiliations]" in parsed
    assert "MIT, Cambridge, MA, USA" in parsed
    assert "GenScript" in parsed


