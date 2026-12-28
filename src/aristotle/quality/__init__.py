"""Mechanical quote verification and independent-group replication quality engine."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from difflib import SequenceMatcher

from aristotle.config import QualityConfig
from aristotle.connectors.base import is_non_primary_publication_type
from aristotle.domain.models import (
    AuthorRef,
    EvidenceTier,
    SourceKind,
    SourceQuality,
    SourceRecord,
)

_WS_RE = re.compile(r"\s+")
_PUNCT_DASH_RE = re.compile(r"[‐‑‒–—―−]")
_INLINE_TAG_RE = re.compile(r"</?(?:i|b|em|strong|sub|sup|p|title|italic|bold|sc)\b[^>]*>", re.IGNORECASE)


def _normalize_text(s: str) -> str:
    s = _INLINE_TAG_RE.sub("", s)
    s = _PUNCT_DASH_RE.sub("-", s)
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return _WS_RE.sub(" ", s).strip().lower()


def verify_quote_against_source(
    quote: str,
    source: SourceRecord,
    threshold: float = 0.90,
) -> tuple[bool, float]:
    """Check mechanically whether `quote` appears in the stored text of `source` (and source is not retracted)."""
    if source.is_retracted:
        return False, 0.0
    norm_quote = _normalize_text(quote)
    if len(norm_quote) < 12:
        return False, 0.0
    corpus = _normalize_text(source.searchable_text())
    if not corpus:
        return False, 0.0

    if norm_quote in corpus:
        return True, 1.0

    # Sliding window fuzzy check for minor hyphenation/whitespace differences
    qlen = len(norm_quote)
    best = 0.0
    step = max(1, qlen // 6)
    for start in range(0, max(1, len(corpus) - qlen + 1), step):
        window = corpus[start : start + int(qlen * 1.15)]
        score = SequenceMatcher(None, norm_quote, window).ratio()
        if score > best:
            best = score
            if best >= threshold:
                return True, round(best, 4)

    # Also check longest contiguous matching block ratio
    matcher = SequenceMatcher(None, norm_quote, corpus)
    match = matcher.find_longest_match(0, len(norm_quote), 0, len(corpus))
    contig_ratio = match.size / len(norm_quote)
    best = max(best, contig_ratio)
    return best >= threshold, round(best, 4)


def _normalize_author_key(author: AuthorRef) -> tuple[str | None, str]:
    orcid = author.orcid.strip().lower() if author.orcid else None
    raw_tokens = re.findall(r"[A-Za-z]+", author.name)
    if not raw_tokens:
        return orcid, ""
    if len(raw_tokens) == 1:
        return orcid, raw_tokens[0].lower()
    # Handle Europe PMC / PubMed citation format "LastName Initials" (e.g. "Bryant P", "Kim PM")
    # vs standard "First Middle Last" (e.g. "Patrick Bryant", "A. Zhang").
    last_tok = raw_tokens[-1]
    first_tok = raw_tokens[0]
    if re.fullmatch(r"[A-Z]{1,3}", last_tok) and len(first_tok) > 1 and not first_tok.isupper():
        surname = raw_tokens[-2].lower()
        first_init = last_tok[0].lower()
        return orcid, f"{surname}:{first_init}"
    surname = last_tok.lower()
    first_init = first_tok[0].lower()
    return orcid, f"{surname}:{first_init}"


def is_review_or_editorial_source(
    source: SourceRecord,
    icite_row: dict[str, object] | None = None,
) -> bool:
    """Return True if a source is a review, systematic review, editorial, comment, or perspective."""
    if source.kind == SourceKind.REVIEW:
        return True
    meta = source.raw_metadata or {}
    candidates: list[str] = []
    pub_types = meta.get("publication_types")
    if isinstance(pub_types, list):
        candidates.extend(str(p) for p in pub_types if p)
    elif isinstance(pub_types, str) and pub_types:
        candidates.append(pub_types)
    for k in ("pub_type", "openalex_type", "type"):
        v = meta.get(k)
        if isinstance(v, str) and v:
            candidates.append(v)
    if is_non_primary_publication_type(candidates):
        return True
    if icite_row is not None and icite_row.get("is_research_article") is False:
        return True
    return False


def authors_are_disjoint(
    origin_authors: list[AuthorRef],
    citing_authors: list[AuthorRef],
) -> bool:
    """Return True iff `citing_authors` shares zero authors (and zero ROR institutions when present) with `origin_authors`."""
    if not origin_authors or not citing_authors:
        # Without author metadata, cannot claim independent-group replication
        return False

    origin_orcids = {a.orcid.strip().lower() for a in origin_authors if a.orcid}
    citing_orcids = {a.orcid.strip().lower() for a in citing_authors if a.orcid}
    if origin_orcids and citing_orcids and (origin_orcids & citing_orcids):
        return False

    origin_names = {_normalize_author_key(a)[1] for a in origin_authors if _normalize_author_key(a)[1]}
    citing_names = {_normalize_author_key(a)[1] for a in citing_authors if _normalize_author_key(a)[1]}
    if origin_names & citing_names:
        return False

    origin_rors = {
        inst.ror_id.lower()
        for a in origin_authors
        for inst in a.institutions
        if inst.ror_id
    }
    citing_rors = {
        inst.ror_id.lower()
        for a in citing_authors
        for inst in a.institutions
        if inst.ror_id
    }
    if origin_rors and citing_rors and (origin_rors & citing_rors):
        return False

    return True


def evaluate_source_quality(
    source: SourceRecord,
    citing_works: list[SourceRecord] | None = None,
    icite_row: dict[str, object] | None = None,
    current_year: int | None = None,
) -> SourceQuality:
    """Compute citation metrics and count disjoint citing primary research groups."""
    now_year = current_year or datetime.now(UTC).year
    oa_cites = int(source.raw_metadata.get("cited_by_count") or source.raw_metadata.get("citedByCount") or 0)
    icite_cites = int(icite_row.get("citation_count") or 0) if icite_row else 0
    citation_count = max(oa_cites, icite_cites)

    age = max(1, now_year - (source.pub_year or now_year))
    cites_per_year = (
        float(icite_row["citations_per_year"])
        if icite_row and icite_row.get("citations_per_year") is not None
        else round(citation_count / age, 2)
    )
    nih_rcr = (
        float(icite_row["nih_rcr"])
        if icite_row and isinstance(icite_row.get("nih_rcr"), (int, float))
        else None
    )
    nih_pct = (
        float(icite_row["nih_percentile"])
        if icite_row and isinstance(icite_row.get("nih_percentile"), (int, float))
        else None
    )

    indep_groups = 0
    self_followups = 0
    seen_work_groups: set[str] = {source.work_group_id}

    for cw in citing_works or []:
        if cw.is_retracted or cw.kind in (SourceKind.REVIEW, SourceKind.PREPRINT) or is_review_or_editorial_source(cw):
            continue
        if cw.work_group_id in seen_work_groups:
            continue
        seen_work_groups.add(cw.work_group_id)
        if authors_are_disjoint(source.authors, cw.authors):
            indep_groups += 1
        else:
            self_followups += 1

    db_quality: dict[str, object] = {}
    if source.kind == SourceKind.UNIPROT:
        db_quality["reviewed"] = bool(source.raw_metadata.get("reviewed", False))
    elif source.kind == SourceKind.PDB:
        db_quality["resolution_angstrom"] = source.raw_metadata.get("resolution_angstrom")
        db_quality["method"] = source.raw_metadata.get("method")
    if is_review_or_editorial_source(source, icite_row=icite_row):
        db_quality["is_review_or_editorial"] = True

    return SourceQuality(
        source_id=source.source_id,
        citation_count=citation_count,
        citations_per_year=cites_per_year,
        nih_rcr=nih_rcr,
        nih_percentile=nih_pct,
        independent_citing_groups=indep_groups,
        self_followup_count=self_followups,
        db_quality=db_quality,
    )


def assign_evidence_tier(
    primary_source: SourceRecord,
    quality: SourceQuality,
    independent_replications: int = 0,
    contradicting_groups: int = 0,
    cfg: QualityConfig | None = None,
    current_year: int | None = None,
) -> EvidenceTier:
    """Assign an explicit scientific EvidenceTier combining peer review, DB curation, citations, and independent replication."""
    qcfg = cfg or QualityConfig()
    now_year = current_year or datetime.now(UTC).year

    if primary_source.is_retracted:
        return EvidenceTier.RETRACTED

    if is_review_or_editorial_source(primary_source) or quality.db_quality.get("is_review_or_editorial"):
        return EvidenceTier.TIER_3

    if contradicting_groups >= 1:
        return EvidenceTier.CONTESTED

    eff_indep = max(independent_replications, quality.independent_citing_groups)

    if primary_source.kind == SourceKind.UNIPROT:
        return EvidenceTier.TIER_1 if quality.db_quality.get("reviewed") else EvidenceTier.TIER_3

    if primary_source.kind == SourceKind.PDB:
        res = quality.db_quality.get("resolution_angstrom")
        if isinstance(res, (int, float)) and res <= qcfg.pdb_high_res_angstrom:
            return EvidenceTier.TIER_1
        return EvidenceTier.TIER_2A

    if primary_source.kind == SourceKind.NCBI_RECORD:
        return EvidenceTier.TIER_2A if primary_source.is_peer_reviewed else EvidenceTier.TIER_3

    if not primary_source.is_peer_reviewed or primary_source.kind in (SourceKind.PREPRINT, SourceKind.REVIEW):
        return EvidenceTier.TIER_3

    if eff_indep >= 1:
        return EvidenceTier.TIER_1

    age = now_year - (primary_source.pub_year or now_year)
    if age <= qcfg.unfollowed_grace_years:
        return EvidenceTier.TIER_2A

    if (quality.nih_rcr is not None and quality.nih_rcr >= 1.0) or quality.citation_count >= 15:
        return EvidenceTier.TIER_2A

    return EvidenceTier.TIER_2B
