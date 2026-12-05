"""Single-writer DuckDB RepositoryBroker with JSONL state export and deterministic rebuild."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from aristotle.domain.models import (
    AimNode,
    ArtifactRecord,
    ClaimRecord,
    CritiqueRecord,
    DiscoverySubmission,
    EvidenceItem,
    FeedbackRecord,
    RunRecord,
    SequenceRecord,
    SourceQuality,
    SourceRecord,
    StructureRecord,
)

_FORBIDDEN_READONLY_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|COPY|ATTACH|DETACH|INSTALL|LOAD|EXPORT|IMPORT|PRAGMA|CALL)\b",
    re.IGNORECASE,
)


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
            for claim in sub.claims:
                self._upsert_claim(conn, claim)
            for seq in sub.sequences:
                self._upsert_sequence(conn, seq)
            for st in sub.structures:
                self._upsert_structure(conn, st)
            for art in sub.proposed_artifacts:
                self._upsert_artifact(conn, art)
        self.export_state_jsonl()

    def _upsert_source(self, conn: duckdb.DuckDBPyConnection, src: SourceRecord) -> None:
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
                src.kind.value,
                src.pmid,
                src.doi,
                src.pmcid,
                src.openalex_id,
                src.accession,
                src.title,
                src.abstract,
                src.full_text,
                src.venue,
                src.pub_year,
                json.dumps([a.model_dump() for a in src.authors]),
                src.is_peer_reviewed,
                src.is_retracted,
                src.url,
                src.fulltext_artifact_id,
                json.dumps(src.raw_metadata),
                src.first_seen_at,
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
                a.curation_status,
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
                       q.citation_count, q.nih_rcr, q.independent_citing_groups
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
