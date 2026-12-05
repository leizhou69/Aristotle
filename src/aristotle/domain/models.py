"""Core Pydantic v2 domain models for Aristotle."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(UTC)


class AimDiffType(StrEnum):
    UNCHANGED = "unchanged"
    WORDING_ONLY = "wording_only"
    SCOPE_EXPANDED = "scope_expanded"
    SCOPE_NARROWED = "scope_narrowed"
    NEW_AIM = "new_aim"
    RETIRED_AIM = "retired_aim"


class AimScopeHints(BaseModel):
    organisms: list[str] = Field(default_factory=list)
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    databases: list[str] = Field(default_factory=list)


class AimNode(BaseModel):
    aim_id: str
    parent_id: str | None = None
    level: int = 2
    slug: str
    title: str
    question: str = ""
    body: str = ""
    scope_hints: AimScopeHints = Field(default_factory=AimScopeHints)
    children: list[str] = Field(default_factory=list)
    revision_hash: str = ""
    scope_hash: str = ""

    def rel_folder_parts(self, tree_map: dict[str, AimNode]) -> list[str]:
        parts = [self.slug]
        cur = self
        while cur.parent_id and cur.parent_id in tree_map:
            cur = tree_map[cur.parent_id]
            parts.append(cur.slug)
        parts.reverse()
        return parts


class AimDiffItem(BaseModel):
    aim_id: str
    diff_type: AimDiffType
    old_hash: str | None = None
    new_hash: str | None = None
    summary: str = ""


class SourceKind(StrEnum):
    PRIMARY_PAPER = "primary_paper"
    REVIEW = "review"
    PREPRINT = "preprint"
    NCBI_RECORD = "ncbi_record"
    UNIPROT = "uniprot"
    PDB = "pdb"
    LOCAL_FILE = "local_file"
    MCP_RECORD = "mcp_record"


class InstitutionRef(BaseModel):
    name: str
    ror_id: str | None = None


class AuthorRef(BaseModel):
    name: str
    orcid: str | None = None
    institutions: list[InstitutionRef] = Field(default_factory=list)


class SourceRecord(BaseModel):
    source_id: str
    work_group_id: str
    kind: SourceKind = SourceKind.PRIMARY_PAPER
    pmid: str | None = None
    doi: str | None = None
    pmcid: str | None = None
    openalex_id: str | None = None
    accession: str | None = None
    title: str
    abstract: str = ""
    full_text: str = ""
    venue: str = ""
    pub_year: int | None = None
    authors: list[AuthorRef] = Field(default_factory=list)
    is_peer_reviewed: bool = True
    is_retracted: bool = False
    url: str | None = None
    fulltext_artifact_id: str | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)
    first_seen_at: datetime = Field(default_factory=utc_now)
    last_checked_at: datetime = Field(default_factory=utc_now)

    def searchable_text(self) -> str:
        chunks = [self.title, self.abstract, self.full_text]
        return "\n\n".join(c for c in chunks if c)


class SourceQuality(BaseModel):
    source_id: str
    citation_count: int = 0
    citations_per_year: float = 0.0
    nih_rcr: float | None = None
    nih_percentile: float | None = None
    independent_citing_groups: int = 0
    self_followup_count: int = 0
    contradicting_citing_groups: int = 0
    db_quality: dict[str, Any] = Field(default_factory=dict)
    assessed_at: datetime = Field(default_factory=utc_now)


class EvidenceTier(StrEnum):
    TIER_1 = "Tier_1"
    TIER_2A = "Tier_2A"
    TIER_2B = "Tier_2B"
    TIER_3 = "Tier_3"
    CONTESTED = "Contested"
    RETRACTED = "Retracted"

    @property
    def badge(self) -> str:
        labels = {
            EvidenceTier.TIER_1: "[Tier 1: Independently Verified]",
            EvidenceTier.TIER_2A: "[Tier 2A: Single-Group Primary]",
            EvidenceTier.TIER_2B: "[Tier 2B: Unfollowed Primary]",
            EvidenceTier.TIER_3: "[Tier 3: Preliminary / Unreviewed]",
            EvidenceTier.CONTESTED: "[Contested / Conflicting]",
            EvidenceTier.RETRACTED: "[Retracted / Excluded]",
        }
        return labels[self]


class EvidenceStance(StrEnum):
    PRIMARY_ORIGIN = "primary_origin"
    INDEPENDENT_REPLICATION = "independent_replication"
    SELF_FOLLOWUP = "self_followup"
    CONTRADICTS = "contradicts"
    QUALIFIES = "qualifies"


class EvidenceItem(BaseModel):
    evidence_id: str
    claim_id: str
    source_id: str
    stance: EvidenceStance = EvidenceStance.PRIMARY_ORIGIN
    author_disjoint: bool = False
    quote: str
    locator: str = "abstract"
    match_score: float = 1.0
    evidence_file: str | None = None


class ClaimRecord(BaseModel):
    claim_id: str
    aim_id: str
    run_id: str
    perspective: str = "default"
    statement: str
    evidence_tier: EvidenceTier = EvidenceTier.TIER_2A
    independent_replications: int = 0
    contradicting_groups: int = 0
    status: str = "active"
    supersedes_claim_id: str | None = None
    evidence: list[EvidenceItem] = Field(default_factory=list)


class ArtifactRecord(BaseModel):
    artifact_id: str
    kind: str
    filename: str
    media_type: str = "application/octet-stream"
    size_bytes: int = 0
    rel_path: str
    source_id: str | None = None
    curation_status: str = "proposed"
    proposed_by: str = "human"
    reason: str = ""
    aim_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)


class SequenceRecord(BaseModel):
    seq_id: str
    artifact_id: str | None = None
    aim_id: str | None = None
    accession: str
    reviewed: bool = False
    name: str = ""
    organism: str = ""
    taxid: int | None = None
    alphabet: str = "protein"
    length: int = 0
    residues: str = ""
    features: dict[str, Any] = Field(default_factory=dict)


class StructureRecord(BaseModel):
    pdb_id: str
    artifact_id: str | None = None
    method: str = ""
    resolution_angstrom: float | None = None
    uniprot_ids: list[str] = Field(default_factory=list)
    ligands: list[str] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class FeedbackRecord(BaseModel):
    feedback_id: str
    aim_id: str | None = None
    target_kind: str = "aim"
    target_id: str | None = None
    intent: str = "scope_shift"
    rating: int | None = None
    raw_text: str
    origin: str = "cli"
    created_at: datetime = Field(default_factory=utc_now)
    consumed_by_run: str | None = None


class RunRecord(BaseModel):
    run_id: str
    parent_run_id: str | None = None
    aim_id: str | None = None
    run_kind: str = "discovery"
    perspective: str = "default"
    models_used: dict[str, str] = Field(default_factory=dict)
    status: str = "running"
    started_at: datetime = Field(default_factory=utc_now)
    ended_at: datetime | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)


class CritiqueRecord(BaseModel):
    critique_id: str
    run_id: str
    target_path: str
    aim_id: str | None = None
    author_models: list[str] = Field(default_factory=list)
    critic_model: str
    effort: str = "high"
    verdict: str = "sound"
    review_path: str
    promoted_to_errors: bool = False
    created_at: datetime = Field(default_factory=utc_now)


class DiscoverySubmission(BaseModel):
    aim_id: str
    run_id: str
    perspective: str
    models_used: dict[str, str] = Field(default_factory=dict)
    queries_executed: list[dict[str, Any]] = Field(default_factory=list)
    sources: list[SourceRecord] = Field(default_factory=list)
    qualities: list[SourceQuality] = Field(default_factory=list)
    claims: list[ClaimRecord] = Field(default_factory=list)
    sequences: list[SequenceRecord] = Field(default_factory=list)
    structures: list[StructureRecord] = Field(default_factory=list)
    proposed_artifacts: list[ArtifactRecord] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    proposed_sub_aims: list[dict[str, str]] = Field(default_factory=list)
    summary_markdown: str = ""
