"""AimSubAgent: Isolated sub-agent discovering literature & DB records for a single Aim/Sub-Aim."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from aristotle.artifacts.store import ArtifactStore, extract_pdf_text, serialize_evidence_card
from aristotle.config import ModelProfile, WorkspaceConfig
from aristotle.connectors import (
    EuropePMCConnector,
    ICiteConnector,
    OpenAlexConnector,
    PubMedConnector,
    SourceConnector,
    fetch_citing_works_multi_source,
)
from aristotle.connectors.base import normalize_doi
from aristotle.domain.models import (
    AimNode,
    ArtifactRecord,
    ClaimRecord,
    DiscoverySubmission,
    EvidenceItem,
    EvidenceStance,
    FeedbackRecord,
    SequenceRecord,
    SourceKind,
    SourceQuality,
    SourceRecord,
    StructureRecord,
)
from aristotle.models.gateway import ModelGateway
from aristotle.quality import (
    assign_evidence_tier,
    check_claim_quote_entailment,
    evaluate_source_quality,
    is_abstract_only_evidence,
    is_hypothesis_or_speculative_evidence,
    is_provisional_or_single_group_statement,
    is_review_or_editorial_source,
    is_secondary_citation_evidence,
    verify_quote_against_source,
)
from aristotle.store.repository import claims_are_near_duplicate


class PlannedQuery(BaseModel):
    connector: str
    query: str


class QueryPlanOutput(BaseModel):
    rationale: str = ""
    queries: list[PlannedQuery] = Field(default_factory=list)


class RawClaimExtraction(BaseModel):
    source_id: str
    statement: str
    quote: str
    locator: str = "abstract"
    is_secondary_citation: bool = False
    is_hypothesis_or_model: bool = False


class ExtractionOutput(BaseModel):
    claims: list[RawClaimExtraction] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


_CHUNK_SPLIT_RE = re.compile(r"(?=\[(?:Page\s+\d+|Section:|Table:))")
_REF_SECTION_RE = re.compile(
    r"\[(?:Page\s+\d+\s*\|\s*)?Section:\s*(?:References|Bibliography|Acknowledgements?)\]",
    re.IGNORECASE,
)
_QUANT_SIGNAL_RE = re.compile(
    r"\b(?:PDB|RMSD|IC50|IC_50|Kd|K_d|KD|EC50|Ki|SPR|BLI|ITC|nM|uM|μM|hit rate|"
    r"co-crystal|crystal structure|cryo-EM|macrocycl|cycliz|thioether|lactam|disulfide|"
    r"scrambled|negative control|non-binder|inactive|Table\s+\d|sequence|peptide|"
    r"synthesized by|purchased from|custom peptide|purity|HPLC|GenScript|WuXi|Bachem|"
    r"CPC Scientific|Peptide 2\.0|LifeTein|AnaSpec|Mimotopes|CSBio|AmbioPharm|PolyPeptide|"
    r"Bio-Synthesis|PeptideSynthetics|JPT)\b",
    re.IGNORECASE,
)

_AFFIL_EXCLUDE_TRIGGER_RE = re.compile(
    r"\b(?:corresponding\s+author|author|institution|affiliation)\b",
    re.IGNORECASE,
)
_CHINA_EXCLUDE_TRIGGER_RE = re.compile(
    r"\b(?:china|chinese|p\.?\s*r\.?\s*china|people'?s\s+republic\s+of\s+china)\b",
    re.IGNORECASE,
)
_CHINA_AFFIL_MATCH_RE = re.compile(
    r"(?:\bchina\b|\bp\.?\s*r\.?\s*china\b|people'?s\s+republic\s+of\s+china|\(cn\)|\.cn\b)",
    re.IGNORECASE,
)


def format_source_affiliations(src: SourceRecord) -> dict[str, Any]:
    """Summarize author names and institutional affiliations (highlighting corresponding/senior author)."""
    if not src.authors:
        return {"author_count": 0, "corresponding_or_last_author": "", "corresponding_or_last_affiliations": [], "all_affiliations": []}

    all_affs: list[str] = []
    corresp_authors: list[str] = []
    corresp_affs: list[str] = []

    for au in src.authors:
        au_affs = [inst.name.strip() for inst in au.institutions if inst.name and inst.name.strip()]
        for a in au_affs:
            if a not in all_affs:
                all_affs.append(a)
        if any(tok in a.lower() for a in au_affs for tok in ("@", "electronic address", "correspond")):
            corresp_authors.append(au.name)
            for a in au_affs:
                if a not in corresp_affs:
                    corresp_affs.append(a)

    last_au = src.authors[-1]
    last_affs = [inst.name.strip() for inst in last_au.institutions if inst.name and inst.name.strip()]
    primary_corresp_names = corresp_authors if corresp_authors else [last_au.name]
    primary_corresp_affs = corresp_affs if corresp_affs else last_affs

    return {
        "author_count": len(src.authors),
        "first_author": src.authors[0].name,
        "corresponding_or_last_author": ", ".join(primary_corresp_names[:3]),
        "corresponding_or_last_affiliations": primary_corresp_affs[:4],
        "all_affiliations": all_affs[:10],
    }


def source_matches_affiliation_exclusion(src: SourceRecord, excludes: list[str]) -> bool:
    """Return True if `src` violates an explicit author/institution affiliation `Exclude:` rule."""
    if not excludes:
        return False
    joined_excl = " ; ".join(excludes)
    if not _AFFIL_EXCLUDE_TRIGGER_RE.search(joined_excl):
        return False

    if _CHINA_EXCLUDE_TRIGGER_RE.search(joined_excl):
        info = format_source_affiliations(src)
        target_affs = info["corresponding_or_last_affiliations"] or info["all_affiliations"]
        if any(_CHINA_AFFIL_MATCH_RE.search(a) for a in target_affs):
            return True
    return False


def select_fulltext_for_extraction(
    full_text: str,
    aim: AimNode,
    max_chars: int = 32000,
) -> str:
    """Select high-signal verbatim page/section chunks from `full_text` within `max_chars` without mutating text."""
    if not full_text:
        return ""
    if len(full_text) <= max_chars:
        return full_text

    chunks = [c for c in _CHUNK_SPLIT_RE.split(full_text) if c.strip()]
    if len(chunks) <= 1:
        return full_text[:max_chars]

    # Filter out pure reference/bibliography tail chunks
    filtered: list[tuple[int, str]] = []
    for idx, ch in enumerate(chunks):
        header_line = ch.splitlines()[0] if ch.splitlines() else ""
        if _REF_SECTION_RE.search(header_line):
            continue
        filtered.append((idx, ch))
    if not filtered:
        filtered = list(enumerate(chunks))

    aim_terms = {
        tok.lower()
        for tok in re.findall(
            r"[A-Za-z0-9_+-]{3,}",
            f"{aim.title} {aim.question} {' '.join(aim.scope_hints.include)}",
        )
    }

    scored: list[tuple[float, int, str]] = []
    for pos, (orig_idx, ch) in enumerate(filtered):
        low = ch.lower()
        header = ch.splitlines()[0].lower() if ch.splitlines() else ""
        score = 0.0
        if pos == 0:
            score += 50.0  # Always anchor with opening page/abstract
        if "author affiliation" in header:
            score += 45.0  # Preserve affiliation provenance block
        if any(k in header for k in ("result", "table", "method", "material", "experimental", "procedure")):
            score += 18.0
        elif "abstract" in header:
            score += 12.0
        elif any(k in header for k in ("discussion", "conclusion")):
            score += 2.0
        elif any(k in header for k in ("introduction", "background")):
            score -= 6.0
        quant_hits = len(_QUANT_SIGNAL_RE.findall(ch))
        score += min(quant_hits * 1.5, 30.0)
        if aim_terms:
            term_hits = sum(1 for t in aim_terms if t in low)
            score += min(term_hits * 1.2, 24.0)
        scored.append((score, orig_idx, ch))

    scored.sort(key=lambda t: (-t[0], t[1]))
    chosen: list[tuple[int, str]] = []
    used_chars = 0
    for _score, orig_idx, ch in scored:
        if used_chars + len(ch) + 2 <= max_chars:
            chosen.append((orig_idx, ch))
            used_chars += len(ch) + 2
        elif not chosen:
            chosen.append((orig_idx, ch[:max_chars]))
            used_chars = max_chars
            break

    chosen.sort(key=lambda t: t[0])
    return "\n\n".join(ch for _, ch in chosen)


class AimSubAgent:
    """Executes bounded, verifiable knowledge discovery inside a single Aim/Sub-Aim folder."""

    def __init__(
        self,
        cfg: WorkspaceConfig,
        gateway: ModelGateway,
        connectors: dict[str, SourceConnector],
        artifact_store: ArtifactStore,
        icite: ICiteConnector | None = None,
        openalex: OpenAlexConnector | None = None,
        pubmed: PubMedConnector | None = None,
        europepmc: EuropePMCConnector | None = None,
    ) -> None:
        self.cfg = cfg
        self.gateway = gateway
        self.connectors = connectors
        self.artifact_store = artifact_store
        self.icite = icite or ICiteConnector()
        oa_conn = connectors.get("openalex")
        pm_conn = connectors.get("pubmed")
        epmc_conn = connectors.get("europepmc")
        self.openalex = openalex or (oa_conn if isinstance(oa_conn, OpenAlexConnector) else OpenAlexConnector())
        self.pubmed = pubmed or (pm_conn if isinstance(pm_conn, PubMedConnector) else None)
        self.europepmc = europepmc or (epmc_conn if isinstance(epmc_conn, EuropePMCConnector) else None)

    async def run_aim(
        self,
        aim: AimNode,
        parent_aim: AimNode | None,
        aim_folder: Path,
        run_id: str,
        profile: ModelProfile,
        perspective: str,
        feedback_items: list[FeedbackRecord],
        errors_ledger_text: str,
        model_override: str | None = None,
        effort: str | None = None,
        local_sources: list[SourceRecord] | None = None,
    ) -> DiscoverySubmission:
        planner_model = profile.model_for_role("planner", override=model_override)
        extractor_model = profile.model_for_role("extractor", override=model_override)
        is_mock = planner_model.startswith("mock") or extractor_model.startswith("mock")
        eff = effort if effort is not None else profile.effort
        max_tok = profile.structured_max_tokens
        models_used = {"planner": planner_model, "extractor": extractor_model}
        if eff:
            models_used["effort"] = eff

        summary_file = aim_folder / f"{aim.slug}_summary.md"
        history_file = aim_folder / f"{aim.slug}_history.md"
        prior_summary = summary_file.read_text(encoding="utf-8") if summary_file.exists() else ""

        allowed_connectors = [
            c for c in (aim.scope_hints.databases or self.cfg.discovery.connectors) if c in self.connectors
        ]
        if not allowed_connectors:
            allowed_connectors = [c for c in self.cfg.discovery.connectors if c in self.connectors]

        # 1. Plan targeted queries in an isolated context packet
        plan_sys = (
            "You are an Aristotle AimSubAgent query planner. "
            "Given a single Research Aim, prior summary, researcher feedback, and known project errors, "
            f"plan concise queries using ONLY these connectors: {', '.join(allowed_connectors)}."
        )
        parent_ctx = f"PARENT_AIM: {parent_aim.aim_id} — {parent_aim.title}\n" if parent_aim else ""
        fb_txt = "\n".join(f"- [{fb.origin}] {fb.raw_text}" for fb in feedback_items) or "None"
        plan_user = (
            f"{parent_ctx}"
            f"AIM_ID: {aim.aim_id}\n"
            f"AIM_TITLE: {aim.title}\n"
            f"QUESTION: {aim.question}\n"
            f"SCOPE_ORGANISMS: {', '.join(aim.scope_hints.organisms)}\n"
            f"SCOPE_INCLUDE: {', '.join(aim.scope_hints.include)}\n"
            f"SCOPE_EXCLUDE: {', '.join(aim.scope_hints.exclude)}\n"
            f"BODY:\n{aim.body}\n\n"
            f"STANDING_ERRORS_TO_AVOID:\n{errors_ledger_text[-6000:]}\n\n"
            f"RECENT_FEEDBACK:\n{fb_txt}\n\n"
            f"PRIOR_SUMMARY:\n{prior_summary[:3000]}"
        )
        plan = await self.gateway.complete_structured(
            system=plan_sys,
            user=plan_user,
            schema=QueryPlanOutput,
            model=planner_model,
            effort=eff,
            max_tokens=max_tok,
            api_base=profile.api_base,
        )

        # 2. Execute connector searches & deduplicate sources (round-robin across queries so no single query starves extraction)
        sources_by_id: dict[str, SourceRecord] = {}
        per_query_sources: list[list[SourceRecord]] = []
        sequences: list[SequenceRecord] = []
        structures: list[StructureRecord] = []
        queries_log: list[dict[str, Any]] = []

        for pq in plan.queries:
            conn = self.connectors.get(pq.connector.lower())
            if conn is None:
                continue
            res = await conn.search(pq.query, max_results=self.cfg.discovery.max_hits_per_connector)
            queries_log.append(
                {
                    "connector": pq.connector,
                    "query": pq.query,
                    "hits": len(res.sources),
                    "error": res.error,
                }
            )
            if res.sources:
                per_query_sources.append(list(res.sources))
            for seq in res.sequences:
                seq.aim_id = aim.aim_id
                sequences.append(seq)
            structures.extend(res.structures)

        max_q_len = max((len(lst) for lst in per_query_sources), default=0)
        for idx_in_q in range(max_q_len):
            for lst in per_query_sources:
                if idx_in_q < len(lst):
                    s = lst[idx_in_q]
                    sources_by_id.setdefault(s.source_id, s)

        # 2.5 Inject kept local artifacts tagged to this Aim (PDFs / full-text notes) at top priority
        priority_source_ids: list[str] = []
        prepared_locals: list[SourceRecord] = []
        for lsrc in local_sources or []:
            hydrated = lsrc
            if not hydrated.full_text:
                rel_p = str(hydrated.raw_metadata.get("artifact_rel_path") or "")
                art_kind = str(hydrated.raw_metadata.get("artifact_kind") or "")
                if rel_p and art_kind == "pdf":
                    pdf_file = self.artifact_store.resolve_path(rel_p)
                    if pdf_file.is_file():
                        extracted_txt = extract_pdf_text(pdf_file)
                        if extracted_txt:
                            hydrated = hydrated.model_copy(update={"full_text": extracted_txt})
            prepared_locals.append(hydrated)

        # Optionally hydrate PubMed metadata for local PDFs carrying a PMID (in live runs)
        local_pmids_to_hydrate = [
            ls.pmid
            for ls in prepared_locals
            if ls.pmid and not ls.authors and not is_mock and self.pubmed is not None
        ]
        pubmed_hydrated_map: dict[str, SourceRecord] = {}
        if local_pmids_to_hydrate and self.pubmed is not None:
            for pm_rec in await self.pubmed.fetch_by_pmids([p for p in local_pmids_to_hydrate if p]):
                if pm_rec.pmid:
                    pubmed_hydrated_map[pm_rec.pmid] = pm_rec

        for lsrc in prepared_locals:
            # Check if an identical paper (by PMID or DOI) was already discovered online; if so, attach PDF full_text to it!
            matched_sid: str | None = None
            l_doi = normalize_doi(lsrc.doi)
            for sid, existing in sources_by_id.items():
                if (lsrc.pmid and existing.pmid and lsrc.pmid == existing.pmid) or (
                    l_doi and normalize_doi(existing.doi) == l_doi
                ):
                    matched_sid = sid
                    break

            if matched_sid is not None:
                existing = sources_by_id[matched_sid]
                if lsrc.full_text and len(lsrc.full_text) > len(existing.full_text):
                    sources_by_id[matched_sid] = existing.model_copy(
                        update={
                            "full_text": lsrc.full_text,
                            "fulltext_artifact_id": lsrc.fulltext_artifact_id or existing.fulltext_artifact_id,
                            "raw_metadata": {
                                **existing.raw_metadata,
                                "local_pdf_artifact_id": lsrc.fulltext_artifact_id,
                                "local_pdf_filename": lsrc.raw_metadata.get("artifact_filename"),
                            },
                        }
                    )
                if matched_sid not in priority_source_ids:
                    priority_source_ids.append(matched_sid)
            else:
                # Hydrate with PubMed metadata if available
                if lsrc.pmid and lsrc.pmid in pubmed_hydrated_map:
                    pm_rec = pubmed_hydrated_map[lsrc.pmid]
                    lsrc = pm_rec.model_copy(
                        update={
                            "full_text": lsrc.full_text,
                            "fulltext_artifact_id": lsrc.fulltext_artifact_id,
                            "raw_metadata": {
                                **pm_rec.raw_metadata,
                                "local_pdf_artifact_id": lsrc.fulltext_artifact_id,
                                "local_pdf_filename": lsrc.raw_metadata.get("artifact_filename"),
                                "note": lsrc.raw_metadata.get("note", ""),
                            },
                        }
                    )
                sources_by_id[lsrc.source_id] = lsrc
                if lsrc.source_id not in priority_source_ids:
                    priority_source_ids.append(lsrc.source_id)

        # Place priority local-PDF-backed sources first, followed by discovered sources
        ordered_ids = [
            *priority_source_ids,
            *(sid for sid in sources_by_id if sid not in priority_source_ids),
        ]
        all_sources = [sources_by_id[sid] for sid in ordered_ids]

        # 3. Assess citation metrics & multi-source independent-group replication
        pmids = [s.pmid for s in all_sources if s.pmid]
        icite_map = (
            await self.icite.fetch_metrics([p for p in pmids if p])
            if pmids and not is_mock
            else {}
        )

        qualities: dict[str, SourceQuality] = {}
        citing_budget = max(self.cfg.discovery.max_extract_per_aim, 8)
        citing_inspected = 0
        for src in all_sources:
            ic_row = icite_map.get(src.pmid or "")
            citing_works: list[SourceRecord] = []
            eligible_for_citing = (
                citing_inspected < citing_budget
                and not is_mock
                and src.is_peer_reviewed
                and not src.is_retracted
                and src.kind not in (SourceKind.UNIPROT, SourceKind.PDB, SourceKind.NCBI_RECORD, SourceKind.PREPRINT, SourceKind.REVIEW)
                and not is_review_or_editorial_source(src, icite_row=ic_row)
                and bool(src.pmid or src.openalex_id or src.doi)
            )
            if eligible_for_citing:
                citing_inspected += 1
                citing_works = await fetch_citing_works_multi_source(
                    src,
                    openalex=self.openalex,
                    pubmed=self.pubmed,
                    europepmc=self.europepmc,
                    icite_row=ic_row,
                    max_citing=self.cfg.quality.max_citing_papers_inspected,
                )
            qualities[src.source_id] = evaluate_source_quality(
                source=src,
                citing_works=citing_works,
                icite_row=ic_row,
            )

        # 3.5 Hydrate missing author affiliations when Aim has an affiliation exclusion, filter excluded sources,
        # and fetch PMC / Europe PMC open-access full-text XML for top-ranked candidate papers lacking full_text
        has_affil_exclude = bool(
            aim.scope_hints.exclude
            and _AFFIL_EXCLUDE_TRIGGER_RE.search(" ; ".join(aim.scope_hints.exclude))
        )
        if has_affil_exclude and not is_mock and self.pubmed is not None:
            missing_aff_pmids = [
                s.pmid
                for s in all_sources[: max(self.cfg.discovery.max_extract_per_aim * 3, 24)]
                if s.pmid and not any(au.institutions for au in s.authors)
            ]
            if missing_aff_pmids:
                pm_hydrated = await self.pubmed.fetch_by_pmids([p for p in missing_aff_pmids if p])
                pm_by_pmid = {r.pmid: r for r in pm_hydrated if r.pmid}
                for sid, s in list(sources_by_id.items()):
                    if s.pmid and s.pmid in pm_by_pmid and not any(au.institutions for au in s.authors):
                        pm_r = pm_by_pmid[s.pmid]
                        if any(au.institutions for au in pm_r.authors):
                            sources_by_id[sid] = s.model_copy(update={"authors": pm_r.authors})
                all_sources = [sources_by_id[sid] for sid in ordered_ids]

        candidate_sources = [
            s
            for s in all_sources
            if not s.is_retracted and not source_matches_affiliation_exclusion(s, aim.scope_hints.exclude)
        ][: self.cfg.discovery.max_extract_per_aim]
        if not is_mock and self.europepmc is not None:
            oa_fetched = 0
            max_oa_fulltext = 6
            for i, src in enumerate(candidate_sources):
                if oa_fetched >= max_oa_fulltext:
                    break
                if src.full_text or not src.pmcid:
                    continue
                xml_txt = await self.europepmc.fetch_fulltext_xml(src.pmcid)
                if xml_txt:
                    updated = src.model_copy(
                        update={
                            "full_text": xml_txt,
                            "raw_metadata": {**src.raw_metadata, "oa_fulltext_source": "europepmc_jats"},
                        }
                    )
                    candidate_sources[i] = updated
                    sources_by_id[src.source_id] = updated
                    oa_fetched += 1
            all_sources = [sources_by_id[sid] for sid in ordered_ids]

        # 4. Extract atomic claims with exact quotes & mechanically verify them
        verified_claims: list[ClaimRecord] = []
        open_questions: list[str] = []

        if candidate_sources:
            ext_sys = (
                "You are an Aristotle scientific evidence extractor. "
                "Extract concise, atomic scientific statements strictly entailed by exact verbatim quotes from `abstract` or `full_text` in SOURCES_JSON. "
                "HARD PROVENANCE RULES:\n"
                "1. STRICT CLAIM-TO-QUOTE ENTAILMENT: Every single number, p-value, sample size (n), dose, concentration, duration, age, temperature, "
                "wavelength, fold-change, strain, sex, reagent, gene/protein identifier, and mechanistic qualifier in `statement` MUST appear explicitly "
                "in `quote`. Never pull parameters from another paragraph without quoting that paragraph too. When an experimental parameter (e.g., dose, "
                "diet, sex, duration in Methods) and outcome (in Results) live in separate paragraphs of the SAME paper, either quote BOTH verbatim passages "
                "joined by ` [...] ` (and list both locators, e.g., `Section: Methods; Section: Results`) OR omit the unquoted parameter from `statement` "
                "and extract it as a separate atomic claim.\n"
                "2. NO SECONDARY-CITATION LAUNDERING: From primary research articles, extract ONLY the paper's OWN primary experimental methods, results, "
                "and controls from `Results`, `Methods`, `Tables`, or primary `Abstract`. NEVER extract claims from `Introduction`/`Background` or `Discussion` "
                "that merely summarize or cite another group's earlier publication (`Author et al.`, `[12]`). Set `is_secondary_citation: true` whenever a "
                "passage attributes a finding to prior work.\n"
                "3. HYPOTHESES & COMPUTATIONAL MODELS: Never upgrade tentative `Discussion` hypotheses (`may`, `could`, `suggests`) or unvalidated "
                "computational/structural models into established experimental facts; set `is_hypothesis_or_model: true` when extracting a hypothesis or model.\n"
                "4. ABSTRACT-ONLY & EXCLUSIONS: When `full_text` is absent, never invent parameters not in `abstract`. Honor `EXCLUDE` rules and standing "
                "errors strictly, including author/institution affiliation exclusions using `authors_affiliations` (state corresponding-author "
                "country/institution in `statement` only when shown in `authors_affiliations` or `full_text`).\n"
                "5. FULL-TEXT DETAIL: When `full_text` is provided (from local PDFs or PMC/Europe PMC XML), extract concrete primary experimental details "
                "with verbatim quotes and exact page/section locators (e.g., `Page 4 | Section: Results` or `Section: Methods`): exact PDB IDs, peptide "
                "sequences, cyclization chemistries/topologies, per-target hit rates, quantitative Kd/IC50/EC50 values and assay methods (SPR/BLI/ITC), "
                "structural RMSDs, negative/inactive controls, and custom synthesis providers named in Materials/Methods."
            )

            fulltext_batch_sources = [s for s in candidate_sources if len(s.full_text.strip()) >= 400]
            abstract_batch_sources = [s for s in candidate_sources if len(s.full_text.strip()) < 400]

            extraction_batches: list[list[dict[str, Any]]] = []
            # Process full-text papers in small batches (up to 2 per call) with rich verbatim text budgets
            for start in range(0, len(fulltext_batch_sources), 2):
                grp = fulltext_batch_sources[start : start + 2]
                extraction_batches.append(
                    [
                        {
                            "source_id": s.source_id,
                            "title": s.title,
                            "venue": s.venue,
                            "pub_year": s.pub_year,
                            "authors_affiliations": format_source_affiliations(s),
                            "abstract": s.abstract[:2500],
                            "full_text": select_fulltext_for_extraction(s.full_text, aim, max_chars=32000),
                        }
                        for s in grp
                    ]
                )

            if abstract_batch_sources:
                extraction_batches.append(
                    [
                        {
                            "source_id": s.source_id,
                            "title": s.title,
                            "venue": s.venue,
                            "pub_year": s.pub_year,
                            "authors_affiliations": format_source_affiliations(s),
                            "abstract": s.abstract[:2500],
                            "full_text": s.full_text[:2000],
                        }
                        for s in abstract_batch_sources
                    ]
                )

            raw_claims_all: list[RawClaimExtraction] = []
            for payload in extraction_batches:
                ext_user = (
                    f"AIM: {aim.aim_id} — {aim.title}\n"
                    f"QUESTION: {aim.question}\n"
                    f"EXCLUDE: {', '.join(aim.scope_hints.exclude)}\n"
                    f"FEEDBACK:\n{fb_txt}\n\n"
                    f"SOURCES_JSON:\n{json.dumps(payload, ensure_ascii=False)}"
                )
                ext_out = await self.gateway.complete_structured(
                    system=ext_sys,
                    user=ext_user,
                    schema=ExtractionOutput,
                    model=extractor_model,
                    effort=eff,
                    max_tokens=max_tok,
                    api_base=profile.api_base,
                )
                raw_claims_all.extend(ext_out.claims)
                for oq in ext_out.open_questions:
                    if oq and oq not in open_questions:
                        open_questions.append(oq)

            # Bounded 1-shot entailment repair for live runs when statement introduces ungrounded numbers/identifiers
            repaired_raw_claims: list[RawClaimExtraction] = []
            repair_candidates: list[dict[str, Any]] = []
            for raw_c in raw_claims_all:
                src = sources_by_id.get(raw_c.source_id)
                if src is None:
                    continue
                ok_q, _ = verify_quote_against_source(
                    quote=raw_c.quote,
                    source=src,
                    threshold=self.cfg.discovery.quote_match_threshold,
                )
                if not ok_q:
                    continue
                ent_ok, ent_issues = check_claim_quote_entailment(raw_c.statement, raw_c.quote)
                if ent_ok or is_mock:
                    repaired_raw_claims.append(raw_c)
                else:
                    repair_candidates.append(
                        {
                            "source_id": raw_c.source_id,
                            "statement": raw_c.statement,
                            "quote": raw_c.quote,
                            "locator": raw_c.locator,
                            "issues": ent_issues,
                            "abstract": src.abstract[:1500],
                            "full_text_excerpt": select_fulltext_for_extraction(src.full_text, aim, max_chars=8000)
                            if src.full_text
                            else "",
                        }
                    )

            if repair_candidates and not is_mock:
                repair_sys = (
                    "You are an Aristotle claim-to-quote entailment auditor. "
                    "Each candidate claim below failed mechanical entailment because `statement` included numbers or identifiers "
                    "not present in `quote`. For EACH candidate, either: "
                    "(A) rewrite `statement` strictly so EVERY number, p-value, dose, duration, sample size, and identifier appears explicitly in `quote`, OR "
                    "(B) expand `quote` using verbatim passage(s) from the same source joined by ` [...] ` (updating `locator` to include all quoted sections) "
                    "so every detail in `statement` is literally quoted. Drop any claim that cannot be strictly entailed by verbatim text from the source."
                )
                try:
                    rep_out = await self.gateway.complete_structured(
                        system=repair_sys,
                        user=f"CANDIDATES_TO_REPAIR_JSON:\n{json.dumps(repair_candidates[:16], ensure_ascii=False)}",
                        schema=ExtractionOutput,
                        model=extractor_model,
                        effort=eff,
                        max_tokens=max_tok,
                        api_base=profile.api_base,
                    )
                    repaired_raw_claims.extend(rep_out.claims)
                except Exception:
                    pass

            seen_claims_by_src: dict[str, list[tuple[str, str]]] = {}
            for raw_c in repaired_raw_claims:
                src = sources_by_id.get(raw_c.source_id)
                if src is None:
                    continue
                ok, match_score = verify_quote_against_source(
                    quote=raw_c.quote,
                    source=src,
                    threshold=self.cfg.discovery.quote_match_threshold,
                )
                if not ok:
                    continue

                # Enforce mechanical claim-to-quote entailment on all accepted claims
                ent_ok, _ = check_claim_quote_entailment(raw_c.statement, raw_c.quote)
                if not ent_ok:
                    continue

                # Block secondary-citation laundering from primary research articles (reviews remain allowed at Tier 3)
                is_review_src = is_review_or_editorial_source(src)
                is_sec_det, _ = is_secondary_citation_evidence(raw_c.quote, raw_c.locator, raw_c.statement)
                is_sec = bool(raw_c.is_secondary_citation or is_sec_det)
                if is_sec and not is_review_src:
                    continue

                prior_pairs = seen_claims_by_src.setdefault(src.source_id, [])
                if any(
                    claims_are_near_duplicate(raw_c.statement, raw_c.quote, p_stmt, p_quote)
                    for p_stmt, p_quote in prior_pairs
                ):
                    continue
                prior_pairs.append((raw_c.statement, raw_c.quote))

                qual = qualities[src.source_id]
                is_abs_only = is_abstract_only_evidence(src, raw_c.locator)
                is_hyp_det, _ = is_hypothesis_or_speculative_evidence(raw_c.quote, raw_c.locator, raw_c.statement)
                is_hyp = bool(raw_c.is_hypothesis_or_model or is_hyp_det)
                is_prov = is_provisional_or_single_group_statement(raw_c.statement)

                # A single newly extracted PRIMARY_ORIGIN source has 0 verified claim-level independent replications.
                # Citation counts (`qual.independent_citing_groups`) are kept as bibliometric metadata, NEVER promoted to Tier 1.
                tier = assign_evidence_tier(
                    primary_source=src,
                    quality=qual,
                    independent_replications=0,
                    cfg=self.cfg.quality,
                    is_abstract_only=is_abs_only,
                    is_secondary_citation=is_sec,
                    is_hypothesis_or_model=is_hyp,
                    is_provisional_statement=is_prov,
                )
                cid = f"clm_{uuid.uuid4().hex[:8]}"
                ev_id = f"ev_{uuid.uuid4().hex[:8]}"
                safe_src = re.sub(r"[^A-Za-z0-9_.-]+", "_", src.source_id)
                ev_filename = f"{safe_src}_{cid}_evidence.md"
                ev_path = aim_folder / ev_filename
                rel_ev_path = str(ev_path.relative_to(self.cfg.root))

                card_md = serialize_evidence_card(
                    claim_id=cid,
                    aim_id=aim.aim_id,
                    source_id=src.source_id,
                    title=src.title,
                    tier_badge=tier.badge,
                    quote=raw_c.quote,
                    locator=raw_c.locator,
                    statement=raw_c.statement,
                    quality_meta=qual.model_dump(),
                )
                ev_path.write_text(card_md, encoding="utf-8")

                ev_item = EvidenceItem(
                    evidence_id=ev_id,
                    claim_id=cid,
                    source_id=src.source_id,
                    stance=EvidenceStance.PRIMARY_ORIGIN,
                    author_disjoint=False,
                    quote=raw_c.quote,
                    locator=raw_c.locator,
                    match_score=match_score,
                    evidence_file=rel_ev_path,
                )
                verified_claims.append(
                    ClaimRecord(
                        claim_id=cid,
                        aim_id=aim.aim_id,
                        run_id=run_id,
                        perspective=perspective,
                        statement=raw_c.statement,
                        evidence_tier=tier,
                        independent_replications=0,
                        evidence=[ev_item],
                    )
                )

        # 5. Propose sequence FASTA artifacts for curated sequences
        proposed_artifacts: list[ArtifactRecord] = []
        for seq in sequences[:4]:
            if seq.residues:
                fa_bytes = f">{seq.seq_id} {seq.name} [{seq.organism}]\n{seq.residues}\n".encode()
                safe_acc = re.sub(r"[^A-Za-z0-9_.-]+", "_", seq.accession)
                art = self.artifact_store.put_bytes(
                    data=fa_bytes,
                    filename=f"{safe_acc}.fasta",
                    kind="fasta",
                    source_id=seq.seq_id,
                    curation_status="proposed",
                    proposed_by=run_id,
                    reason=f"Sequence candidate for {aim.aim_id} ({seq.name})",
                    aim_ids=[aim.aim_id],
                )
                seq.artifact_id = art.artifact_id
                proposed_artifacts.append(art)

        # 6. Render `<slug>_summary.md` and append `<slug>_history.md`
        summary_md = self._render_aim_summary(
            aim=aim,
            run_id=run_id,
            perspective=perspective,
            models_used=models_used,
            claims=verified_claims,
            sources_by_id=sources_by_id,
            qualities=qualities,
            open_questions=open_questions,
        )
        summary_file.write_text(summary_md, encoding="utf-8")
        self._append_aim_history(
            history_file=history_file,
            run_id=run_id,
            perspective=perspective,
            models_used=models_used,
            queries_log=queries_log,
            verified_count=len(verified_claims),
        )

        return DiscoverySubmission(
            aim_id=aim.aim_id,
            run_id=run_id,
            perspective=perspective,
            models_used=models_used,
            queries_executed=queries_log,
            sources=all_sources,
            qualities=list(qualities.values()),
            claims=verified_claims,
            sequences=sequences,
            structures=structures,
            proposed_artifacts=proposed_artifacts,
            open_questions=open_questions,
            summary_markdown=summary_md,
        )

    def _render_aim_summary(
        self,
        aim: AimNode,
        run_id: str,
        perspective: str,
        models_used: dict[str, str],
        claims: list[ClaimRecord],
        sources_by_id: dict[str, SourceRecord],
        qualities: dict[str, SourceQuality],
        open_questions: list[str],
    ) -> str:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines = [
            "---",
            f"aim_id: {aim.aim_id}",
            f"slug: {aim.slug}",
            f"run_id: {run_id}",
            f"perspective: {perspective}",
            f"models_used: {json.dumps(models_used)}",
            f"updated_at: {stamp}",
            "---",
            f"# {aim.aim_id} — {aim.title}",
            "",
        ]
        if aim.question:
            lines.extend([f"**Question:** {aim.question}", ""])

        lines.extend(["## Verified Findings", ""])
        if not claims:
            lines.append("*No mechanically verified claims extracted in this run.*")
        else:
            footnotes: list[str] = []
            for c in claims:
                ev = c.evidence[0]
                src = sources_by_id[ev.source_id]
                q = qualities[ev.source_id]
                ev_basename = Path(ev.evidence_file).name if ev.evidence_file else ""
                ev_link = f" ([evidence card]({ev_basename}))" if ev_basename else ""
                is_abs = is_abstract_only_evidence(src, ev.locator)
                abs_tag = " [abstract-only]" if is_abs and "abstract-only" not in c.statement.lower() else ""
                lines.append(
                    f"- {c.evidence_tier.badge}{abs_tag} {c.statement}{ev_link} [^{ev.evidence_id}]"
                )
                rcr_str = f", RCR={q.nih_rcr:.2f}" if q.nih_rcr is not None else ""
                access_str = "abstract-only" if is_abs else "full-text"
                footnotes.append(
                    f"[^{ev.evidence_id}]: `{src.source_id}` ({src.title}; cites={q.citation_count}{rcr_str}, "
                    f"citing_groups={q.independent_citing_groups}, access={access_str}) — \"{ev.quote}\" ({ev.locator})"
                )
            lines.extend(["", "## Open Questions", ""])
            for oq in open_questions or ["Evaluate cross-group reproducibility on single-group findings."]:
                lines.append(f"- {oq}")
            lines.extend(["", "## Verifiable References", "", *footnotes])
        lines.append("")
        return "\n".join(lines)

    def _append_aim_history(
        self,
        history_file: Path,
        run_id: str,
        perspective: str,
        models_used: dict[str, str],
        queries_log: list[dict[str, Any]],
        verified_count: int,
    ) -> None:
        stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        q_lines = [
            f"  - `{q['connector']}`: `{q['query']}` → {q['hits']} hits"
            + (f" (error: {q['error']})" if q.get("error") else "")
            for q in queries_log
        ]
        entry = (
            f"\n## [{stamp}] Run `{run_id}` (perspective: `{perspective}`)\n"
            f"- **Models:** `{json.dumps(models_used)}`\n"
            f"- **Verified claims recorded:** {verified_count}\n"
            f"- **Queries executed:**\n" + ("\n".join(q_lines) if q_lines else "  - (none)") + "\n"
        )
        with history_file.open("a", encoding="utf-8") as fh:
            fh.write(entry)
