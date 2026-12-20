"""AimSubAgent: Isolated sub-agent discovering literature & DB records for a single Aim/Sub-Aim."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from aristotle.artifacts.store import ArtifactStore, serialize_evidence_card
from aristotle.config import ModelProfile, WorkspaceConfig
from aristotle.connectors import (
    ICiteConnector,
    OpenAlexConnector,
    SourceConnector,
)
from aristotle.domain.models import (
    AimNode,
    ArtifactRecord,
    ClaimRecord,
    DiscoverySubmission,
    EvidenceItem,
    EvidenceStance,
    FeedbackRecord,
    SequenceRecord,
    SourceQuality,
    SourceRecord,
    StructureRecord,
)
from aristotle.models.gateway import ModelGateway
from aristotle.quality import (
    assign_evidence_tier,
    evaluate_source_quality,
    verify_quote_against_source,
)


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


class ExtractionOutput(BaseModel):
    claims: list[RawClaimExtraction] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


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
    ) -> None:
        self.cfg = cfg
        self.gateway = gateway
        self.connectors = connectors
        self.artifact_store = artifact_store
        self.icite = icite or ICiteConnector()
        self.openalex = openalex or OpenAlexConnector()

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
    ) -> DiscoverySubmission:
        planner_model = profile.model_for_role("planner", override=model_override)
        extractor_model = profile.model_for_role("extractor", override=model_override)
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
            f"STANDING_ERRORS_TO_AVOID:\n{errors_ledger_text[:2000]}\n\n"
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

        all_sources = list(sources_by_id.values())

        # 3. Assess citation metrics & independent-group replication
        pmids = [s.pmid for s in all_sources if s.pmid]
        icite_map = await self.icite.fetch_metrics([p for p in pmids if p]) if pmids and not planner_model.startswith("mock") else {}

        qualities: dict[str, SourceQuality] = {}
        for idx, src in enumerate(all_sources):
            citing_works: list[SourceRecord] = []
            if (
                idx < 5
                and src.is_peer_reviewed
                and (src.openalex_id or src.doi)
                and not planner_model.startswith("mock")
            ):
                ref = src.openalex_id or src.doi or ""
                citing_works = await self.openalex.fetch_citing_works(
                    ref,
                    max_citing=self.cfg.quality.max_citing_papers_inspected,
                )
            ic_row = icite_map.get(src.pmid or "")
            qualities[src.source_id] = evaluate_source_quality(
                source=src,
                citing_works=citing_works,
                icite_row=ic_row,
            )

        # 4. Extract atomic claims with exact quotes & mechanically verify them
        verified_claims: list[ClaimRecord] = []
        open_questions: list[str] = []
        candidate_sources = [s for s in all_sources if not s.is_retracted][: self.cfg.discovery.max_extract_per_aim]

        if candidate_sources:
            sources_payload = [
                {
                    "source_id": s.source_id,
                    "title": s.title,
                    "abstract": s.abstract[:2500],
                    "full_text": s.full_text[:2000],
                }
                for s in candidate_sources
            ]
            ext_sys = (
                "You are an Aristotle scientific evidence extractor. "
                "Extract concise, atomic scientific statements strictly supported by exact verbatim quotes from SOURCES_JSON. "
                "Never extrapolate beyond what the quote explicitly states. Honor exclusions and standing errors."
            )
            ext_user = (
                f"AIM: {aim.aim_id} — {aim.title}\n"
                f"QUESTION: {aim.question}\n"
                f"EXCLUDE: {', '.join(aim.scope_hints.exclude)}\n"
                f"FEEDBACK:\n{fb_txt}\n\n"
                f"SOURCES_JSON:\n{json.dumps(sources_payload, ensure_ascii=False)}"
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
            open_questions = ext_out.open_questions

            for raw_c in ext_out.claims:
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
                qual = qualities[src.source_id]
                tier = assign_evidence_tier(
                    primary_source=src,
                    quality=qual,
                    independent_replications=qual.independent_citing_groups,
                    cfg=self.cfg.quality,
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
                    author_disjoint=qual.independent_citing_groups > 0,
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
                        independent_replications=qual.independent_citing_groups,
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
                lines.append(
                    f"- {c.evidence_tier.badge} {c.statement}{ev_link} [^{ev.evidence_id}]"
                )
                rcr_str = f", RCR={q.nih_rcr:.2f}" if q.nih_rcr is not None else ""
                footnotes.append(
                    f"[^{ev.evidence_id}]: `{src.source_id}` ({src.title}; cites={q.citation_count}{rcr_str}, "
                    f"indep_groups={q.independent_citing_groups}) — \"{ev.quote}\" ({ev.locator})"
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
