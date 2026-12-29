"""Single-writer DuckDB RepositoryBroker with JSONL state export and deterministic rebuild."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import duckdb

from aristotle.config import QualityConfig
from aristotle.domain.models import (
    AimNode,
    ArtifactRecord,
    AuthorRef,
    ClaimRecord,
    CritiqueRecord,
    DiscoverySubmission,
    EvidenceItem,
    EvidenceStance,
    EvidenceTier,
    FeedbackRecord,
    RunRecord,
    SequenceRecord,
    SourceKind,
    SourceQuality,
    SourceRecord,
    StructureRecord,
)
from aristotle.quality import (
    assign_evidence_tier,
    is_abstract_only_evidence,
    is_hypothesis_or_speculative_evidence,
    is_provisional_or_single_group_statement,
    is_review_or_editorial_source,
    is_secondary_citation_evidence,
)

_FORBIDDEN_READONLY_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|COPY|ATTACH|DETACH|INSTALL|LOAD|EXPORT|IMPORT|PRAGMA|CALL)\b",
    re.IGNORECASE,
)

_NORM_DASH_RE = re.compile(r"[‐‑‒–—―−]")
_NORM_WS_RE = re.compile(r"\s+")


def _norm_dedup_text(text: str) -> str:
    s = _NORM_DASH_RE.sub("-", text.lower())
    s = (
        s.replace("α", "alpha")
        .replace("β", "beta")
        .replace("γ", "gamma")
        .replace("μ", "u")
        .replace("µ", "u")
        .replace("c-alpha", "calpha")
        .replace("c alpha", "calpha")
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    return _NORM_WS_RE.sub(" ", s).strip()


def claims_are_near_duplicate(
    stmt_a: str,
    quote_a: str,
    stmt_b: str,
    quote_b: str,
) -> bool:
    """Return True when two claims from the same `(aim_id, source_id)` are near-identical duplicates."""
    nq_a = _norm_dedup_text(quote_a)
    nq_b = _norm_dedup_text(quote_b)
    if nq_a and nq_b:
        if nq_a == nq_b:
            return True
        if min(len(nq_a), len(nq_b)) >= 25 and (nq_a in nq_b or nq_b in nq_a):
            return True
        if SequenceMatcher(None, nq_a, nq_b).ratio() >= 0.80:
            return True

    ns_a = _norm_dedup_text(stmt_a)
    ns_b = _norm_dedup_text(stmt_b)
    if ns_a and ns_b:
        if ns_a == ns_b:
            return True
        if SequenceMatcher(None, ns_a, ns_b).ratio() >= 0.78:
            return True
        toks_a = {t for t in re.findall(r"[a-z0-9]+", ns_a) if len(t) >= 3}
        toks_b = {t for t in re.findall(r"[a-z0-9]+", ns_b) if len(t) >= 3}
        if toks_a and toks_b:
            jaccard = len(toks_a & toks_b) / len(toks_a | toks_b)
            if jaccard >= 0.72:
                return True
    return False


def _schema_sql() -> str:
    return (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")


class RepositoryBroker:
    """Serializes all canonical writes to `kb.duckdb` across concurrent sub-agents."""

    def __init__(self, db_path: Path, state_dir: Path) -> None:
        self.db_path = db_path
        self.state_dir = state_dir
        self.lock_path = db_path.parent / ".aristotle.lock"
        self._async_lock = asyncio.Lock()

    @contextmanager
    def _writer_conn(self) -> Iterator[duckdb.DuckDBPyConnection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text(
            f"locked_at={datetime.now(UTC).isoformat()}\n",
            encoding="utf-8",
        )
        conn = duckdb.connect(str(self.db_path))
        try:
            conn.execute(_schema_sql())
            yield conn
        finally:
            conn.close()
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    def initialize(self) -> None:
        with self._writer_conn():
            pass

    def record_aim_tree(self, nodes: list[AimNode]) -> dict[str, AimNode]:
        """Load previous latest aim map, store any new revisions, and return previous map."""
        prev_map: dict[str, AimNode] = {}
        now = datetime.now(UTC)
        with self._writer_conn() as conn:
            rows = conn.execute(
                """
                SELECT aim_id, revision_hash, parent_id, slug, title, question, body, scope_hints
                FROM (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY aim_id ORDER BY created_at DESC) AS rn
                    FROM aim_revisions
                    WHERE status = 'active'
                ) WHERE rn = 1
                """
            ).fetchall()
            for r in rows:
                hints_raw = json.loads(r[7]) if isinstance(r[7], str) else (r[7] or {})
                prev_map[r[0]] = AimNode(
                    aim_id=r[0],
                    revision_hash=r[1],
                    parent_id=r[2],
                    slug=r[3],
                    title=r[4],
                    question=r[5] or "",
                    body=r[6] or "",
                    scope_hints=hints_raw,
                )

            active_ids = {n.aim_id for n in nodes}
            for old_id in set(prev_map) - active_ids:
                conn.execute(
                    "UPDATE aim_revisions SET status = 'retired' WHERE aim_id = ?",
                    [old_id],
                )

            for n in nodes:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO aim_revisions
                    (aim_id, revision_hash, parent_id, slug, title, question, body, scope_hints, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                    """,
                    [
                        n.aim_id,
                        n.revision_hash,
                        n.parent_id,
                        n.slug,
                        n.title,
                        n.question,
                        n.body,
                        n.scope_hints.model_dump_json(),
                        now,
                    ],
                )
        return prev_map

    def upsert_run(self, run: RunRecord) -> None:
        with self._writer_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO agent_runs
                (run_id, parent_run_id, aim_id, run_kind, perspective, models_used, status, started_at, ended_at, metrics)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    run.run_id,
                    run.parent_run_id,
                    run.aim_id,
                    run.run_kind,
                    run.perspective,
                    json.dumps(run.models_used),
                    run.status,
                    run.started_at,
                    run.ended_at,
                    json.dumps(run.metrics),
                ],
            )

    async def submit_discovery(self, sub: DiscoverySubmission) -> None:
        async with self._async_lock:
            self.commit_discovery_sync(sub)

    def commit_discovery_sync(self, sub: DiscoverySubmission) -> None:
        with self._writer_conn() as conn:
            for src in sub.sources:
                self._upsert_source(conn, src)
            for qual in sub.qualities:
                self._upsert_quality(conn, qual)

            # Deduplicate incoming claims within the same (aim_id, source_id, perspective)
            # and supersede prior active claims from earlier runs for the same (aim_id, source_id, perspective)
            # so back-to-back re-runs never double-insert near-identical claims.
            deduped_claims: list[ClaimRecord] = []
            incoming_by_key: dict[tuple[str, str, str], list[ClaimRecord]] = {}
            for claim in sub.claims:
                src_id = claim.evidence[0].source_id if claim.evidence else ""
                quote = claim.evidence[0].quote if claim.evidence else ""
                key = (claim.aim_id, src_id, claim.perspective)
                bucket = incoming_by_key.setdefault(key, [])
                if any(
                    claims_are_near_duplicate(
                        claim.statement,
                        quote,
                        prev.statement,
                        prev.evidence[0].quote if prev.evidence else "",
                    )
                    for prev in bucket
                ):
                    continue
                bucket.append(claim)
                deduped_claims.append(claim)

            for (aim_id, src_id, persp), batch in incoming_by_key.items():
                if not src_id:
                    continue
                existing_rows = conn.execute(
                    """
                    SELECT DISTINCT c.claim_id, c.run_id, c.statement, ce.quote
                    FROM claims c
                    JOIN claim_evidence ce ON c.claim_id = ce.claim_id
                    WHERE c.aim_id = ? AND ce.source_id = ? AND c.perspective = ? AND c.status = 'active'
                    """,
                    [aim_id, src_id, persp],
                ).fetchall()
                if not existing_rows:
                    continue

                prior_run_ids_to_supersede: list[tuple[str, str, str]] = []
                for ex_cid, ex_run_id, ex_stmt, ex_quote in existing_rows:
                    if ex_run_id != sub.run_id:
                        prior_run_ids_to_supersede.append((ex_cid, ex_stmt or "", ex_quote or ""))
                    else:
                        # Same run: suppress duplicates in batch
                        batch[:] = [
                            c
                            for c in batch
                            if not claims_are_near_duplicate(
                                c.statement,
                                c.evidence[0].quote if c.evidence else "",
                                ex_stmt or "",
                                ex_quote or "",
                            )
                        ]

                for ex_cid, ex_stmt, ex_quote in prior_run_ids_to_supersede:
                    conn.execute(
                        "UPDATE claims SET status = 'superseded' WHERE claim_id = ?",
                        [ex_cid],
                    )
                    for c in batch:
                        if c.supersedes_claim_id is None and claims_are_near_duplicate(
                            c.statement,
                            c.evidence[0].quote if c.evidence else "",
                            ex_stmt,
                            ex_quote,
                        ):
                            c.supersedes_claim_id = ex_cid
                            break

            final_ids = {id(c) for grp in incoming_by_key.values() for c in grp}
            for claim in deduped_claims:
                if id(claim) in final_ids:
                    self._upsert_claim(conn, claim)

            for seq in sub.sequences:
                self._upsert_sequence(conn, seq)
            for st in sub.structures:
                self._upsert_structure(conn, st)
            for art in sub.proposed_artifacts:
                self._upsert_artifact(conn, art)
            self._enforce_review_tier_cap(conn)
            self._sync_evidence_tiers_conn(conn)
        self.export_state_jsonl()

    def _enforce_review_tier_cap(self, conn: duckdb.DuckDBPyConnection) -> int:
        """Ensure any active claim grounded in a review/editorial source is capped at `Tier_3`."""
        rows = conn.execute(
            """
            SELECT DISTINCT c.claim_id
            FROM claims c
            JOIN claim_evidence ce ON c.claim_id = ce.claim_id
            JOIN sources s ON ce.source_id = s.source_id
            WHERE c.status = 'active'
              AND s.kind = 'review'
              AND c.evidence_tier NOT IN ('Tier_3', 'Retracted')
            """
        ).fetchall()
        for (cid,) in rows:
            conn.execute(
                "UPDATE claims SET evidence_tier = 'Tier_3', independent_replications = 0 WHERE claim_id = ?",
                [cid],
            )
        return len(rows)

    def _sync_evidence_tiers_conn(
        self,
        conn: duckdb.DuckDBPyConnection,
        cfg: QualityConfig | None = None,
    ) -> int:
        """Re-evaluate active claim tiers honestly against source metadata, full-text access, and claim-level replication."""
        claim_rows = conn.execute(
            """
            SELECT claim_id, statement, evidence_tier, independent_replications, contradicting_groups
            FROM claims
            WHERE status = 'active'
            """
        ).fetchall()
        if not claim_rows:
            return 0

        ev_rows = conn.execute(
            """
            SELECT ce.claim_id, ce.evidence_id, ce.source_id, ce.stance, ce.author_disjoint, ce.quote, ce.locator,
                   s.work_group_id, s.kind, s.title, s.abstract, s.full_text, s.venue, s.pub_year,
                   s.is_peer_reviewed, s.is_retracted, s.raw_metadata,
                   q.citation_count, q.citations_per_year, q.nih_rcr, q.nih_percentile,
                   q.independent_citing_groups, q.self_followup_count, q.contradicting_citing_groups, q.db_quality
            FROM claim_evidence ce
            JOIN sources s ON ce.source_id = s.source_id
            LEFT JOIN source_quality q ON ce.source_id = q.source_id
            """
        ).fetchall()

        ev_by_claim: dict[str, list[tuple[Any, ...]]] = {}
        for er in ev_rows:
            ev_by_claim.setdefault(str(er[0]), []).append(er)

        updated = 0
        for cid, stmt, cur_tier, cur_indep, cur_contra in claim_rows:
            items = ev_by_claim.get(str(cid), [])
            if not items:
                continue

            # Select primary origin evidence item (fallback to first)
            primary_row = next((r for r in items if r[3] == EvidenceStance.PRIMARY_ORIGIN.value), items[0])
            (
                _cid,
                _ev_id,
                src_id,
                _stance,
                _au_disj,
                quote,
                locator,
                wg_id,
                s_kind,
                title,
                abstract,
                full_text,
                venue,
                pub_year,
                is_pr,
                is_ret,
                raw_meta_raw,
                cites,
                cpy,
                rcr,
                pct,
                citing_grps,
                self_fup,
                contra_grps,
                db_q_raw,
            ) = primary_row

            raw_meta = json.loads(raw_meta_raw) if isinstance(raw_meta_raw, str) else (raw_meta_raw or {})
            db_q = json.loads(db_q_raw) if isinstance(db_q_raw, str) else (db_q_raw or {})
            if not isinstance(raw_meta, dict):
                raw_meta = {}
            if not isinstance(db_q, dict):
                db_q = {}

            src = SourceRecord(
                source_id=str(src_id),
                work_group_id=str(wg_id or f"work:{src_id}"),
                kind=SourceKind(s_kind) if s_kind else SourceKind.PRIMARY_PAPER,
                title=str(title or ""),
                abstract=str(abstract or ""),
                full_text=str(full_text or ""),
                venue=str(venue or ""),
                pub_year=int(pub_year) if pub_year is not None else None,
                is_peer_reviewed=bool(is_pr) if is_pr is not None else True,
                is_retracted=bool(is_ret),
                raw_metadata=raw_meta,
            )

            # Promote mis-indexed review-only venues to `review` kind in DB too
            if src.kind != SourceKind.REVIEW and is_review_or_editorial_source(src):
                conn.execute("UPDATE sources SET kind = 'review' WHERE source_id = ?", [src.source_id])
                src = src.model_copy(update={"kind": SourceKind.REVIEW})

            qual = SourceQuality(
                source_id=src.source_id,
                citation_count=int(cites or 0),
                citations_per_year=float(cpy or 0.0),
                nih_rcr=float(rcr) if rcr is not None else None,
                nih_percentile=float(pct) if pct is not None else None,
                independent_citing_groups=int(citing_grps or 0),
                self_followup_count=int(self_fup or 0),
                contradicting_citing_groups=int(contra_grps or 0),
                db_quality=db_q,
            )

            # True claim-level independent replications require distinct author-disjoint corroborating sources
            rep_sources = {
                str(r[2])
                for r in items
                if r[3] == EvidenceStance.INDEPENDENT_REPLICATION.value
                and bool(r[4])
                and str(r[2]) != str(src_id)
            }
            true_indep = len(rep_sources)
            contra_sources = {
                str(r[2])
                for r in items
                if r[3] == EvidenceStance.CONTRADICTS.value
            }
            eff_contra = max(
                int(cur_contra or 0),
                len(contra_sources),
                1 if str(cur_tier) == EvidenceTier.CONTESTED.value else 0,
            )

            is_abs_only = is_abstract_only_evidence(src, str(locator or ""))
            is_sec, _ = is_secondary_citation_evidence(str(quote or ""), str(locator or ""), str(stmt or ""))
            is_hyp, _ = is_hypothesis_or_speculative_evidence(str(quote or ""), str(locator or ""), str(stmt or ""))
            is_prov = is_provisional_or_single_group_statement(str(stmt or ""))

            expected_tier = assign_evidence_tier(
                primary_source=src,
                quality=qual,
                independent_replications=true_indep,
                contradicting_groups=eff_contra,
                cfg=cfg,
                is_abstract_only=is_abs_only,
                is_secondary_citation=is_sec,
                is_hypothesis_or_model=is_hyp,
                is_provisional_statement=is_prov,
            )

            if str(cur_tier) != expected_tier.value or int(cur_indep or 0) != true_indep:
                conn.execute(
                    "UPDATE claims SET evidence_tier = ?, independent_replications = ? WHERE claim_id = ?",
                    [expected_tier.value, true_indep, cid],
                )
                updated += 1
        return updated

    def sync_evidence_tiers(self, cfg: QualityConfig | None = None) -> int:
        """Re-evaluate all active claim tiers honestly (preventing citation-count/abstract-only/secondary Tier 1 inflation)."""
        with self._writer_conn() as conn:
            updated = self._enforce_review_tier_cap(conn)
            updated += self._sync_evidence_tiers_conn(conn, cfg=cfg)
        if updated > 0:
            self.export_state_jsonl()
        return updated

    def sync_review_tiers(self) -> int:
        """Enforce the Tier 3 cap on review/editorial sources and sync all evidence tiers."""
        return self.sync_evidence_tiers()

    def deduplicate_active_claims(self, aim_id: str | None = None) -> int:
        """Deduplicate already-stored active claims for the same `(aim_id, source_id, perspective)`."""
        superseded_count = 0
        with self._writer_conn() as conn:
            if aim_id:
                rows = conn.execute(
                    """
                    SELECT c.claim_id, c.aim_id, ce.source_id, c.perspective, c.run_id, c.statement, ce.quote
                    FROM claims c
                    JOIN claim_evidence ce ON c.claim_id = ce.claim_id
                    WHERE c.status = 'active' AND c.aim_id = ?
                    ORDER BY c.run_id DESC, c.claim_id DESC
                    """,
                    [aim_id],
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT c.claim_id, c.aim_id, ce.source_id, c.perspective, c.run_id, c.statement, ce.quote
                    FROM claims c
                    JOIN claim_evidence ce ON c.claim_id = ce.claim_id
                    WHERE c.status = 'active'
                    ORDER BY c.run_id DESC, c.claim_id DESC
                    """
                ).fetchall()

            kept_by_key: dict[tuple[str, str, str], list[tuple[str, str, str]]] = {}
            for cid, aid, sid, persp, _rid, stmt, quote in rows:
                key = (aid, sid, persp or "default")
                kept_list = kept_by_key.setdefault(key, [])
                matched_keeper: str | None = None
                for k_cid, k_stmt, k_quote in kept_list:
                    if claims_are_near_duplicate(stmt or "", quote or "", k_stmt, k_quote):
                        matched_keeper = k_cid
                        break
                if matched_keeper is not None:
                    conn.execute("UPDATE claims SET status = 'superseded' WHERE claim_id = ?", [cid])
                    conn.execute(
                        "UPDATE claims SET supersedes_claim_id = COALESCE(supersedes_claim_id, ?) WHERE claim_id = ?",
                        [cid, matched_keeper],
                    )
                    superseded_count += 1
                else:
                    kept_list.append((cid, stmt or "", quote or ""))

        if superseded_count > 0:
            self.export_state_jsonl()
        return superseded_count

    def get_kept_local_sources_for_aim(self, aim_id: str) -> list[SourceRecord]:
        """Return `SourceRecord` objects for all kept local artifacts tagged to `aim_id`."""
        with self._writer_conn() as conn:
            rows = conn.execute(
                """
                SELECT a.artifact_id, a.kind, a.filename, a.rel_path, a.reason,
                       s.source_id, s.work_group_id, s.kind, s.pmid, s.doi, s.pmcid,
                       s.openalex_id, s.accession, s.title, s.abstract, s.full_text,
                       s.venue, s.pub_year, s.authors, s.is_peer_reviewed, s.is_retracted,
                       s.url, s.fulltext_artifact_id, s.raw_metadata
                FROM artifacts a
                JOIN artifact_aims aa ON a.artifact_id = aa.artifact_id
                LEFT JOIN sources s ON a.source_id = s.source_id
                WHERE aa.aim_id = ? AND a.curation_status = 'kept'
                ORDER BY a.created_at ASC
                """,
                [aim_id],
            ).fetchall()

        records: list[SourceRecord] = []
        for r in rows:
            (
                art_id,
                art_kind,
                art_filename,
                art_rel_path,
                art_reason,
                s_id,
                wg_id,
                s_kind,
                pmid,
                doi,
                pmcid,
                oa_id,
                acc,
                title,
                abstract,
                full_text,
                venue,
                pub_year,
                authors_raw,
                is_pr,
                is_ret,
                url,
                ft_art_id,
                raw_meta_raw,
            ) = r
            if art_kind not in ("pdf", "note", "table", "xml"):
                continue
            authors_data = json.loads(authors_raw) if isinstance(authors_raw, str) else (authors_raw or [])
            authors = [AuthorRef.model_validate(a) for a in authors_data] if isinstance(authors_data, list) else []
            meta = json.loads(raw_meta_raw) if isinstance(raw_meta_raw, str) else (raw_meta_raw or {})
            if not isinstance(meta, dict):
                meta = {}
            meta = {
                **meta,
                "artifact_rel_path": art_rel_path,
                "artifact_kind": art_kind,
                "artifact_filename": art_filename,
            }
            sid = s_id or f"local:{art_id[:12]}"
            records.append(
                SourceRecord(
                    source_id=sid,
                    work_group_id=wg_id or f"work:{sid}",
                    kind=SourceKind(s_kind) if s_kind else SourceKind.LOCAL_FILE,
                    pmid=pmid,
                    doi=doi,
                    pmcid=pmcid,
                    openalex_id=oa_id,
                    accession=acc,
                    title=title or art_filename or sid,
                    abstract=abstract or art_reason or "",
                    full_text=full_text or "",
                    venue=venue or "Local Workspace Artifact",
                    pub_year=pub_year,
                    authors=authors,
                    is_peer_reviewed=bool(is_pr) if is_pr is not None else False,
                    is_retracted=bool(is_ret) if is_ret is not None else False,
                    url=url,
                    fulltext_artifact_id=ft_art_id or art_id,
                    raw_metadata=meta,
                )
            )
        return records

    def _upsert_source(self, conn: duckdb.DuckDBPyConnection, src: SourceRecord) -> None:
        # Preserve already-stored richer fields (especially `full_text`, `fulltext_artifact_id`, `abstract`,
        # `pmcid`, `doi`, `openalex_id`, and conservative `review`/`retracted` flags) so concurrent Sub-Aims
        # discovering the same paper without fetching full text never clobber an existing full_text.
        existing = conn.execute(
            """
            SELECT kind, pmid, doi, pmcid, openalex_id, accession, title, abstract, full_text,
                   venue, pub_year, authors, is_peer_reviewed, is_retracted, url,
                   fulltext_artifact_id, raw_metadata, first_seen_at
            FROM sources WHERE source_id = ?
            """,
            [src.source_id],
        ).fetchone()

        kind_val = src.kind.value
        pmid = src.pmid
        doi = src.doi
        pmcid = src.pmcid
        openalex_id = src.openalex_id
        accession = src.accession
        title = src.title
        abstract = src.abstract
        full_text = src.full_text
        venue = src.venue
        pub_year = src.pub_year
        authors_json = json.dumps([a.model_dump() for a in src.authors])
        is_peer_reviewed = src.is_peer_reviewed
        is_retracted = src.is_retracted
        url = src.url
        fulltext_artifact_id = src.fulltext_artifact_id
        raw_metadata = dict(src.raw_metadata)
        first_seen_at = src.first_seen_at

        if existing is not None:
            (
                ex_kind,
                ex_pmid,
                ex_doi,
                ex_pmcid,
                ex_oa,
                ex_acc,
                ex_title,
                ex_abs,
                ex_ft,
                ex_venue,
                ex_year,
                ex_authors,
                ex_pr,
                ex_ret,
                ex_url,
                ex_ft_art,
                ex_meta_raw,
                ex_first_seen,
            ) = existing
            if ex_kind == SourceKind.REVIEW.value or kind_val == SourceKind.REVIEW.value:
                kind_val = SourceKind.REVIEW.value
            pmid = pmid or ex_pmid
            doi = doi or ex_doi
            pmcid = pmcid or ex_pmcid
            openalex_id = openalex_id or ex_oa
            accession = accession or ex_acc
            title = title or ex_title or ""
            if len(ex_abs or "") > len(abstract or ""):
                abstract = ex_abs or ""
            ex_ft_str = ex_ft or ""
            new_ft_str = full_text or ""
            if ex_ft_str and new_ft_str:
                ex_is_pdf = "[Page " in ex_ft_str[:200]
                new_is_pdf = "[Page " in new_ft_str[:200]
                ex_is_jats = "[Section:" in ex_ft_str[:200]
                new_is_jats = "[Section:" in new_ft_str[:200]
                if (ex_is_pdf and new_is_jats and "[Section:" not in ex_ft_str) or (
                    ex_is_jats and new_is_pdf and "[Page " not in ex_ft_str
                ):
                    full_text = f"{ex_ft_str}\n\n{new_ft_str}"
                elif len(ex_ft_str) > len(new_ft_str):
                    full_text = ex_ft_str
            elif len(ex_ft_str) > len(new_ft_str):
                full_text = ex_ft_str
            venue = venue or ex_venue or ""
            pub_year = pub_year or ex_year
            if not src.authors and ex_authors:
                authors_json = ex_authors if isinstance(ex_authors, str) else json.dumps(ex_authors)
            is_retracted = bool(is_retracted or ex_ret)
            url = url or ex_url
            fulltext_artifact_id = fulltext_artifact_id or ex_ft_art
            ex_meta = json.loads(ex_meta_raw) if isinstance(ex_meta_raw, str) else (ex_meta_raw or {})
            if isinstance(ex_meta, dict):
                raw_metadata = {**ex_meta, **raw_metadata}
            if ex_first_seen is not None:
                first_seen_at = ex_first_seen

        conn.execute(
            """
            INSERT OR REPLACE INTO sources
            (source_id, work_group_id, kind, pmid, doi, pmcid, openalex_id, accession,
             title, abstract, full_text, venue, pub_year, authors, is_peer_reviewed,
             is_retracted, url, fulltext_artifact_id, raw_metadata, first_seen_at, last_checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                src.source_id,
                src.work_group_id,
                kind_val,
                pmid,
                doi,
                pmcid,
                openalex_id,
                accession,
                title,
                abstract,
                full_text,
                venue,
                pub_year,
                authors_json,
                is_peer_reviewed,
                is_retracted,
                url,
                fulltext_artifact_id,
                json.dumps(raw_metadata),
                first_seen_at,
                src.last_checked_at,
            ],
        )

    def _upsert_quality(self, conn: duckdb.DuckDBPyConnection, q: SourceQuality) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO source_quality
            (source_id, citation_count, citations_per_year, nih_rcr, nih_percentile,
             independent_citing_groups, self_followup_count, contradicting_citing_groups,
             db_quality, assessed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                q.source_id,
                q.citation_count,
                q.citations_per_year,
                q.nih_rcr,
                q.nih_percentile,
                q.independent_citing_groups,
                q.self_followup_count,
                q.contradicting_citing_groups,
                json.dumps(q.db_quality),
                q.assessed_at,
            ],
        )

    def _upsert_claim(self, conn: duckdb.DuckDBPyConnection, c: ClaimRecord) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO claims
            (claim_id, aim_id, run_id, perspective, statement, evidence_tier,
             independent_replications, contradicting_groups, status, supersedes_claim_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                c.claim_id,
                c.aim_id,
                c.run_id,
                c.perspective,
                c.statement,
                c.evidence_tier.value,
                c.independent_replications,
                c.contradicting_groups,
                c.status,
                c.supersedes_claim_id,
            ],
        )
        for ev in c.evidence:
            conn.execute(
                """
                INSERT OR REPLACE INTO claim_evidence
                (evidence_id, claim_id, source_id, stance, author_disjoint, quote, locator, match_score, evidence_file)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    ev.evidence_id,
                    ev.claim_id,
                    ev.source_id,
                    ev.stance.value,
                    ev.author_disjoint,
                    ev.quote,
                    ev.locator,
                    ev.match_score,
                    ev.evidence_file,
                ],
            )

    def _upsert_artifact(self, conn: duckdb.DuckDBPyConnection, a: ArtifactRecord) -> None:
        # Preserve prior human curation decision (`kept` or `dropped`) when a discovery run re-proposes the same SHA-256
        cur_status = a.curation_status
        if cur_status == "proposed":
            row = conn.execute(
                "SELECT curation_status FROM artifacts WHERE artifact_id = ?",
                [a.artifact_id],
            ).fetchone()
            if row and row[0] in ("kept", "dropped"):
                cur_status = str(row[0])
        conn.execute(
            """
            INSERT OR REPLACE INTO artifacts
            (artifact_id, kind, filename, media_type, size_bytes, rel_path,
             source_id, curation_status, proposed_by, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                a.artifact_id,
                a.kind,
                a.filename,
                a.media_type,
                a.size_bytes,
                a.rel_path,
                a.source_id,
                cur_status,
                a.proposed_by,
                a.reason,
                a.created_at,
            ],
        )
        for aid in a.aim_ids:
            conn.execute(
                "INSERT OR IGNORE INTO artifact_aims (artifact_id, aim_id) VALUES (?, ?)",
                [a.artifact_id, aid],
            )

    def _upsert_sequence(self, conn: duckdb.DuckDBPyConnection, s: SequenceRecord) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO sequences
            (seq_id, artifact_id, aim_id, accession, reviewed, name, organism, taxid, alphabet, length, residues, features)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                s.seq_id,
                s.artifact_id,
                s.aim_id,
                s.accession,
                s.reviewed,
                s.name,
                s.organism,
                s.taxid,
                s.alphabet,
                s.length,
                s.residues,
                json.dumps(s.features),
            ],
        )

    def _upsert_structure(self, conn: duckdb.DuckDBPyConnection, st: StructureRecord) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO structures
            (pdb_id, artifact_id, method, resolution_angstrom, uniprot_ids, ligands, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                st.pdb_id,
                st.artifact_id,
                st.method,
                st.resolution_angstrom,
                json.dumps(st.uniprot_ids),
                json.dumps(st.ligands),
                json.dumps(st.meta),
            ],
        )

    def record_artifact(
        self,
        art: ArtifactRecord,
        sequences: list[SequenceRecord] | None = None,
        structures: list[StructureRecord] | None = None,
    ) -> None:
        with self._writer_conn() as conn:
            self._upsert_artifact(conn, art)
            for s in sequences or []:
                self._upsert_sequence(conn, s)
            for st in structures or []:
                self._upsert_structure(conn, st)
        self.export_state_jsonl()

    def update_artifact_status(self, artifact_prefix: str, status: str) -> int:
        if status not in ("proposed", "kept", "dropped"):
            raise ValueError(f"Invalid artifact curation status: {status}")
        with self._writer_conn() as conn:
            matches = conn.execute(
                "SELECT artifact_id FROM artifacts WHERE artifact_id LIKE ?",
                [f"{artifact_prefix}%"],
            ).fetchall()
            for (aid,) in matches:
                conn.execute(
                    "UPDATE artifacts SET curation_status = ? WHERE artifact_id = ?",
                    [status, aid],
                )
        if matches:
            self.export_state_jsonl()
        return len(matches)

    def record_feedback(self, fb: FeedbackRecord) -> None:
        with self._writer_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO feedback
                (feedback_id, aim_id, target_kind, target_id, intent, rating, raw_text, origin, created_at, consumed_by_run)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    fb.feedback_id,
                    fb.aim_id,
                    fb.target_kind,
                    fb.target_id,
                    fb.intent,
                    fb.rating,
                    fb.raw_text,
                    fb.origin,
                    fb.created_at,
                    fb.consumed_by_run,
                ],
            )
        self.export_state_jsonl()

    def get_unconsumed_feedback(self, aim_id: str | None = None) -> list[FeedbackRecord]:
        with self._writer_conn() as conn:
            if aim_id:
                rows = conn.execute(
                    """
                    SELECT feedback_id, aim_id, target_kind, target_id, intent, rating, raw_text, origin, created_at, consumed_by_run
                    FROM feedback
                    WHERE consumed_by_run IS NULL AND (aim_id = ? OR aim_id IS NULL)
                    ORDER BY created_at ASC
                    """,
                    [aim_id],
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT feedback_id, aim_id, target_kind, target_id, intent, rating, raw_text, origin, created_at, consumed_by_run
                    FROM feedback
                    WHERE consumed_by_run IS NULL
                    ORDER BY created_at ASC
                    """
                ).fetchall()
        return [
            FeedbackRecord(
                feedback_id=r[0],
                aim_id=r[1],
                target_kind=r[2],
                target_id=r[3],
                intent=r[4],
                rating=r[5],
                raw_text=r[6],
                origin=r[7],
                created_at=r[8],
                consumed_by_run=r[9],
            )
            for r in rows
        ]

    def mark_feedback_consumed(self, feedback_ids: list[str], run_id: str) -> None:
        if not feedback_ids:
            return
        with self._writer_conn() as conn:
            for fid in feedback_ids:
                conn.execute(
                    "UPDATE feedback SET consumed_by_run = ? WHERE feedback_id = ?",
                    [run_id, fid],
                )
        self.export_state_jsonl()

    def record_wiki_page(
        self,
        page_path: str,
        aim_id: str | None,
        compiled_hash: str,
        compiled_content: str,
        protected_spans: list[str],
        run_id: str,
    ) -> None:
        with self._writer_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO wiki_pages
                (page_path, aim_id, compiled_hash, compiled_content, protected_spans, compiled_by_run, compiled_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    page_path,
                    aim_id,
                    compiled_hash,
                    compiled_content,
                    json.dumps(protected_spans),
                    run_id,
                    datetime.now(UTC),
                ],
            )

    def get_wiki_page_state(self, page_path: str) -> dict[str, Any] | None:
        with self._writer_conn() as conn:
            row = conn.execute(
                "SELECT compiled_hash, compiled_content, protected_spans, compiled_by_run FROM wiki_pages WHERE page_path = ?",
                [page_path],
            ).fetchone()
        if not row:
            return None
        spans = json.loads(row[2]) if isinstance(row[2], str) else (row[2] or [])
        return {
            "compiled_hash": row[0],
            "compiled_content": row[1] or "",
            "protected_spans": spans,
            "compiled_by_run": row[3],
        }

    def record_critique(self, rec: CritiqueRecord) -> None:
        with self._writer_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO critiques
                (critique_id, run_id, target_path, aim_id, author_models, critic_model,
                 effort, verdict, review_path, promoted_to_errors, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    rec.critique_id,
                    rec.run_id,
                    rec.target_path,
                    rec.aim_id,
                    json.dumps(rec.author_models),
                    rec.critic_model,
                    rec.effort,
                    rec.verdict,
                    rec.review_path,
                    rec.promoted_to_errors,
                    rec.created_at,
                ],
            )
        self.export_state_jsonl()

    def get_claims_for_aim(self, aim_id: str, perspective: str | None = None) -> list[ClaimRecord]:
        with self._writer_conn() as conn:
            if perspective:
                c_rows = conn.execute(
                    """
                    SELECT claim_id, aim_id, run_id, perspective, statement, evidence_tier,
                           independent_replications, contradicting_groups, status, supersedes_claim_id
                    FROM claims WHERE aim_id = ? AND perspective = ? AND status = 'active'
                    """,
                    [aim_id, perspective],
                ).fetchall()
            else:
                c_rows = conn.execute(
                    """
                    SELECT claim_id, aim_id, run_id, perspective, statement, evidence_tier,
                           independent_replications, contradicting_groups, status, supersedes_claim_id
                    FROM claims WHERE aim_id = ? AND status = 'active'
                    """,
                    [aim_id],
                ).fetchall()

            claims: list[ClaimRecord] = []
            for cr in c_rows:
                ev_rows = conn.execute(
                    """
                    SELECT evidence_id, claim_id, source_id, stance, author_disjoint,
                           quote, locator, match_score, evidence_file
                    FROM claim_evidence WHERE claim_id = ?
                    """,
                    [cr[0]],
                ).fetchall()
                ev_items = [
                    EvidenceItem(
                        evidence_id=er[0],
                        claim_id=er[1],
                        source_id=er[2],
                        stance=er[3],
                        author_disjoint=bool(er[4]),
                        quote=er[5],
                        locator=er[6],
                        match_score=float(er[7]),
                        evidence_file=er[8],
                    )
                    for er in ev_rows
                ]
                claims.append(
                    ClaimRecord(
                        claim_id=cr[0],
                        aim_id=cr[1],
                        run_id=cr[2] or "",
                        perspective=cr[3] or "default",
                        statement=cr[4],
                        evidence_tier=cr[5],
                        independent_replications=int(cr[6] or 0),
                        contradicting_groups=int(cr[7] or 0),
                        status=cr[8] or "active",
                        supersedes_claim_id=cr[9],
                        evidence=ev_items,
                    )
                )
        return claims

    def get_sources_map(self) -> dict[str, dict[str, Any]]:
        with self._writer_conn() as conn:
            rows = conn.execute(
                """
                SELECT s.source_id, s.title, s.venue, s.pub_year, s.is_retracted,
                       s.abstract, s.full_text,
                       q.citation_count, q.nih_rcr, q.independent_citing_groups,
                       s.kind, s.is_peer_reviewed, s.raw_metadata
                FROM sources s
                LEFT JOIN source_quality q ON s.source_id = q.source_id
                """
            ).fetchall()
        return {
            r[0]: {
                "source_id": r[0],
                "title": r[1],
                "venue": r[2],
                "pub_year": r[3],
                "is_retracted": bool(r[4]),
                "abstract": r[5] or "",
                "full_text": r[6] or "",
                "citation_count": r[7] or 0,
                "nih_rcr": r[8],
                "independent_citing_groups": r[9] or 0,
                "kind": r[10] or SourceKind.PRIMARY_PAPER.value,
                "is_peer_reviewed": bool(r[11]) if r[11] is not None else True,
                "raw_metadata": json.loads(r[12]) if isinstance(r[12], str) else (r[12] or {}),
            }
            for r in rows
        }

    def get_all_active_evidence_map(self) -> dict[str, dict[str, Any]]:
        """Return `{evidence_id: {...}}` for all evidence rows linked to active claims."""
        with self._writer_conn() as conn:
            rows = conn.execute(
                """
                SELECT ce.evidence_id, ce.claim_id, c.aim_id, c.statement, c.evidence_tier,
                       c.independent_replications, ce.source_id, ce.stance, ce.author_disjoint,
                       ce.quote, ce.locator, ce.match_score, ce.evidence_file
                FROM claim_evidence ce
                JOIN claims c ON ce.claim_id = c.claim_id
                WHERE c.status = 'active'
                """
            ).fetchall()
        return {
            str(r[0]): {
                "evidence_id": str(r[0]),
                "claim_id": str(r[1]),
                "aim_id": str(r[2]),
                "statement": str(r[3]),
                "evidence_tier": str(r[4]),
                "independent_replications": int(r[5] or 0),
                "source_id": str(r[6]),
                "stance": str(r[7]),
                "author_disjoint": bool(r[8]),
                "quote": str(r[9]),
                "locator": str(r[10]),
                "match_score": float(r[11]),
                "evidence_file": r[12],
            }
            for r in rows
        }

    def list_artifacts(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._writer_conn() as conn:
            if status:
                rows = conn.execute(
                    "SELECT artifact_id, kind, filename, curation_status, source_id, reason, rel_path FROM artifacts WHERE curation_status = ? ORDER BY created_at DESC",
                    [status],
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT artifact_id, kind, filename, curation_status, source_id, reason, rel_path FROM artifacts ORDER BY created_at DESC"
                ).fetchall()
        return [
            {
                "artifact_id": r[0],
                "kind": r[1],
                "filename": r[2],
                "curation_status": r[3],
                "source_id": r[4],
                "reason": r[5],
                "rel_path": r[6],
            }
            for r in rows
        ]

    def query_readonly(self, sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        if _FORBIDDEN_READONLY_SQL.search(sql):
            raise PermissionError("`aristotle sql` accepts read-only SELECT/WITH/DESCRIBE queries only.")
        if not self.db_path.exists():
            self.initialize()
        conn = duckdb.connect(str(self.db_path), read_only=True)
        try:
            cur = conn.execute(sql)
            cols = [d[0] for d in (cur.description or [])]
            rows = cur.fetchall()
            return cols, rows
        finally:
            conn.close()

    def export_state_jsonl(self) -> None:
        """Export canonical tables to deterministic `state/*.jsonl` files so git tracks full DB state."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tables = [
            ("sources", "ORDER BY source_id"),
            ("source_quality", "ORDER BY source_id"),
            ("claims", "ORDER BY claim_id"),
            ("claim_evidence", "ORDER BY evidence_id"),
            ("artifacts", "ORDER BY artifact_id"),
            ("artifact_aims", "ORDER BY artifact_id, aim_id"),
            ("sequences", "ORDER BY seq_id"),
            ("structures", "ORDER BY pdb_id"),
            ("feedback", "ORDER BY feedback_id"),
            ("critiques", "ORDER BY critique_id"),
        ]
        with self._writer_conn() as conn:
            for tbl, order_clause in tables:
                cur = conn.execute(f"SELECT * FROM {tbl} {order_clause}")
                cols = [d[0] for d in (cur.description or [])]
                out_file = self.state_dir / f"{tbl}.jsonl"
                lines: list[str] = []
                for row in cur.fetchall():
                    obj = {}
                    for col, val in zip(cols, row):
                        if isinstance(val, datetime):
                            obj[col] = val.isoformat()
                        else:
                            obj[col] = val
                    lines.append(json.dumps(obj, sort_keys=True))
                out_file.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    def rebuild_from_state(self) -> dict[str, int]:
        """Reconstruct `kb.duckdb` cleanly from `state/*.jsonl`."""
        if self.db_path.exists():
            self.db_path.unlink()
        counts: dict[str, int] = {}
        with self._writer_conn() as conn:
            for jsonl_path in sorted(self.state_dir.glob("*.jsonl")):
                tbl = jsonl_path.stem
                raw_lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
                counts[tbl] = len(raw_lines)
                if not raw_lines:
                    continue
                records = [json.loads(ln) for ln in raw_lines]
                cols = list(records[0].keys())
                placeholders = ", ".join(["?"] * len(cols))
                col_list = ", ".join(cols)
                for rec in records:
                    conn.execute(
                        f"INSERT OR REPLACE INTO {tbl} ({col_list}) VALUES ({placeholders})",
                        [rec[c] for c in cols],
                    )
        return counts
