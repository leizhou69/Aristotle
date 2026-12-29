"""Mechanical quote verification, claim-to-quote entailment, secondary-citation guards, and evidence tiering."""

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
_QUOTE_SEGMENT_SPLIT_RE = re.compile(r"\s*\[\s*(?:\.\.\.|…)\s*\]\s*")

_REVIEW_VENUE_RE = re.compile(
    r"\b(?:"
    r"annual\s+review\s+of|"
    r"nature\s+reviews|"
    r"trends\s+in|"
    r"current\s+opinion\s+in|"
    r"ageing\s+research\s+reviews|"
    r"aging\s+research\s+reviews|"
    r"pharmacological\s+reviews|"
    r"physiological\s+reviews|"
    r"chemical\s+reviews|"
    r"microbiology\s+and\s+molecular\s+biology\s+reviews|"
    r"endocrine\s+reviews|"
    r"immunological\s+reviews|"
    r"critical\s+reviews\s+in|"
    r"expert\s+reviews?\s+(?:in|of)|"
    r"cold\s+spring\s+harbor\s+perspectives"
    r")\b",
    re.IGNORECASE,
)

_ABSTRACT_LOCATOR_RE = re.compile(
    r"^(?:page\s+\d+\s*\|\s*)?(?:section:\s*)?(?:abstract|summary|title)$",
    re.IGNORECASE,
)

_INTRO_LOCATOR_RE = re.compile(
    r"(?:^|[:>|])\s*(?:\d+(?:\.\d+)*\.?\s*)?(?:introduction|background)\b",
    re.IGNORECASE,
)
_DISCUSSION_ONLY_LOCATOR_RE = re.compile(
    r"(?:^|[:>|])\s*(?:\d+(?:\.\d+)*\.?\s*)?(?:discussion|conclusions?)\b",
    re.IGNORECASE,
)
_RESULTS_AND_DISCUSSION_RE = re.compile(r"\bresults\s+and\s+discussion\b", re.IGNORECASE)
_CONCLUSION_SUB_LOCATOR_RE = re.compile(r">\s*(?:\d+(?:\.\d+)*\.?\s*)?conclusions?\b", re.IGNORECASE)

_REPRODUCED_FROM_RE = re.compile(r"\breproduced\s+from\b", re.IGNORECASE)
_STMT_SECONDARY_FRAMING_RE = re.compile(
    r"\b(?:"
    r"citing\s+prior\s+(?:literature|work|studies|experiments)|"
    r"prior\s+literature\s+summarized|"
    r"in\s+a\s+review\s+of\s+prior|"
    r"as\s+summarized\s+by\b[^.]{0,80}\b(?:citing|ref)|"
    r"reproduced\s+from"
    r")\b",
    re.IGNORECASE,
)
_THIRD_PARTY_CITE_RE = re.compile(
    r"(?:"
    r"\b[A-Z][A-Za-z-]+\s+et\s+al\.?|"
    r"\(\s*[A-Z][A-Za-z-]+(?:\s+(?:&|and)\s+[A-Z][A-Za-z-]+|\s+et\s+al\.?)?,?\s*(?:19|20)\d{2}[a-z]?\s*\)|"
    r"(?<=[\s,;:.])\[\s*\d+(?:\s*[-–,]\s*\d+)*\s*\]|"
    r"\b[a-z]{5,}(?:1[0-9]|[2-9]\d)(?=[.,;:])"
    r")"
)
_PASSIVE_PRIOR_WORK_RE = re.compile(
    r"\b(?:"
    r"it\s+has\s+been\s+(?:previously\s+)?(?:demonstrated|shown|reported|observed|found|proposed|suggested)|"
    r"previously\s+(?:demonstrated|shown|showed|reported|observed|found|described)|"
    r"recently,\s+(?:new\s+data\s+have\s+been\s+published|we\s+reported)|"
    r"the\s+authors\s+also\s+(?:note|report|show|found)|"
    r"(?:earlier|prior|previous)\s+(?:studies|work|experiments|reports|findings)\s+(?:showed|demonstrated|reported|found|indicated|suggested)"
    r")\b",
    re.IGNORECASE,
)
_HERE_WE_PRIMARY_RE = re.compile(
    r"\b(?:"
    r"here,?\s+we\b|"
    r"in\s+this\s+study,?\s+we\b|"
    r"in\s+the\s+present\s+study,?\s+we\b|"
    r"we\s+(?:here\s+)?(?:show|demonstrate|report|found|find|observed|identify|present)\s+that\b"
    r")",
    re.IGNORECASE,
)
_FIRST_PERSON_PRIMARY_DATA_RE = re.compile(
    r"\b(?:"
    r"we\s+(?:found|observed|measured|tested|assayed|performed|collected|examined|evaluated|analyzed|analysed|"
    r"detected|quantified|monitored|compared|determined|identified|discovered|demonstrated|showed|"
    r"generated|constructed|fed|treated|injected|exposed|recovered|saw|used|seeded|reared|incubated|maintained)|"
    r"our\s+(?:data|results|findings|experiments|measurements|analysis|analyses|assay|assays|study)|"
    r"fig(?:ure|\.)?\s*s?\d+[a-z]?|"
    r"table\s+s?\d+[a-z]?|"
    r"supplementary\s+(?:fig|table)|"
    r"s\d+\s+fig"
    r")\b",
    re.IGNORECASE,
)

_COMPUTATIONAL_MODEL_RE = re.compile(
    r"\b(?:"
    r"structural\s+model|"
    r"alphafold(?:\s*[23]|-multimer)?\s+(?:model|predict)|"
    r"in\s+silico\s+(?:model|predict)|"
    r"homology\s+model|"
    r"docking\s+model"
    r")\b",
    re.IGNORECASE,
)
_EXPT_STRUCTURE_RE = re.compile(
    r"\b(?:crystal\s+structure|co-?crystal|cryo-?em|x-ray|nmr\s+structure|pdb\s+[0-9][a-z0-9]{3})\b",
    re.IGNORECASE,
)
_STMT_HYPOTHESIS_RE = re.compile(
    r"\b(?:"
    r"discussion\s+hypothesis|"
    r"propose[sd]?\s+as\s+a\s+hypothesis|"
    r"working\s+hypothesis|"
    r"speculates?\s+that|"
    r"hypothesizes?\s+that"
    r")\b",
    re.IGNORECASE,
)
_SPECULATIVE_QUOTE_RE = re.compile(
    r"\b(?:"
    r"we\s+(?:suggest|hypothesize|hypothesise|speculate|propose)\s+that|"
    r"could\s+be\s+(?:confined|driven|explained|due|mediated)|"
    r"may\s+(?:be\s+driven|be\s+enhanced|exhibit|contribute|reflect|explain|serve\s+as)|"
    r"might\s+(?:be|explain|contribute|mediate)|"
    r"suggesting\s+a\s+possible|"
    r"is\s+suggestive\s+of|"
    r"remains?\s+to\s+be\s+(?:tested|determined|established)"
    r")\b",
    re.IGNORECASE,
)
_PROVISIONAL_STMT_RE = re.compile(
    r"\b(?:"
    r"single-group|single-study|single-lineage|"
    r"provisional\s+(?:until|single-study|finding)|"
    r"pending\s+(?:full-text|independent\s+replication)|"
    r"abstract-only"
    r")\b",
    re.IGNORECASE,
)

_WORD_TO_NUM: dict[str, str] = {
    "zero": "0",
    "one": "1",
    "single": "1",
    "first": "1",
    "once": "1",
    "two": "2",
    "twice": "2",
    "double": "2",
    "both": "2",
    "second": "2",
    "pair": "2",
    "twofold": "2",
    "three": "3",
    "thrice": "3",
    "triple": "3",
    "third": "3",
    "threefold": "3",
    "four": "4",
    "fourth": "4",
    "fourfold": "4",
    "five": "5",
    "fifth": "5",
    "fivefold": "5",
    "six": "6",
    "sixth": "6",
    "seven": "7",
    "seventh": "7",
    "eight": "8",
    "eighth": "8",
    "nine": "9",
    "ninth": "9",
    "ten": "10",
    "tenth": "10",
    "eleven": "11",
    "twelve": "12",
    "dozen": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "twenty": "20",
    "thirty": "30",
    "forty": "40",
    "fifty": "50",
    "sixty": "60",
    "seventy": "70",
    "eighty": "80",
    "ninety": "90",
    "hundred": "100",
    "thousand": "1000",
    "half": "50",
    "halved": "50",
    "halves": "50",
}

_SOURCE_ID_RE = re.compile(r"\b(?:pmid|pmcid|doi|uniprot|pdb|local|ncbi):[A-Za-z0-9./_-]+", re.IGNORECASE)
_AIM_REF_RE = re.compile(r"\b(?:aim\s+\d+(?:\.\d+)*|a\d+(?:\.\d+)+)\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_STANDALONE_NUM_RE = re.compile(r"(?<![a-z0-9_])(\d+(?:\.\d+)?)(?![a-z0-9_])")
_UNIT_NUM_RE = re.compile(
    r"(?<![a-z0-9_])(\d+(?:\.\d+)?)"
    r"(?=(?:%|x|fold|nm|um|mm|mg|ug|ng|ml|ul|l|h|hr|hrs|d|day|days|min|s|sec|wk|w|c|kda|da|bp|kb|rpm|gy|v|a)\b|%|°)"
)
_BIO_ID_RE = re.compile(r"\b(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z][A-Za-z0-9_-]{2,}\b")
_COMMON_NON_BIO_ALNUM = {
    "1st", "2nd", "3rd", "4th", "5th", "10x", "24h", "48h", "72h", "12h",
    "day1", "day2", "day3", "day5", "day6", "day7", "day10", "day14", "day20",
    "day21", "day25", "day30", "day35", "day42", "day45", "day50", "day60",
    "fig1", "fig2", "fig3", "fig4", "fig5", "fig6", "fig7", "fig8",
    "s1a", "s1b", "s1c", "s2a", "s2b", "s3a", "s3b",
}


def _normalize_text(s: str) -> str:
    s = _INLINE_TAG_RE.sub("", s)
    s = _PUNCT_DASH_RE.sub("-", s)
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return _WS_RE.sub(" ", s).strip().lower()


def _verify_single_segment(norm_seg: str, corpus: str, threshold: float) -> tuple[bool, float]:
    if len(norm_seg) < 12:
        return False, 0.0
    if norm_seg in corpus:
        return True, 1.0

    qlen = len(norm_seg)
    best = 0.0
    step = max(1, qlen // 6)
    for start in range(0, max(1, len(corpus) - qlen + 1), step):
        window = corpus[start : start + int(qlen * 1.15)]
        score = SequenceMatcher(None, norm_seg, window).ratio()
        if score > best:
            best = score
            if best >= threshold:
                return True, round(best, 4)

    matcher = SequenceMatcher(None, norm_seg, corpus)
    match = matcher.find_longest_match(0, len(norm_seg), 0, len(corpus))
    contig_ratio = match.size / len(norm_seg)
    best = max(best, contig_ratio)
    return best >= threshold, round(best, 4)


def verify_quote_against_source(
    quote: str,
    source: SourceRecord,
    threshold: float = 0.90,
) -> tuple[bool, float]:
    """Check mechanically whether `quote` (or every ` [...] `-delimited segment) appears verbatim in `source`."""
    if source.is_retracted:
        return False, 0.0
    corpus = _normalize_text(source.searchable_text())
    if not corpus:
        return False, 0.0

    segments = [seg.strip() for seg in _QUOTE_SEGMENT_SPLIT_RE.split(quote) if seg.strip()]
    if not segments:
        return False, 0.0

    min_score = 1.0
    for seg in segments:
        ok, score = _verify_single_segment(_normalize_text(seg), corpus, threshold)
        min_score = min(min_score, score)
        if not ok:
            return False, round(min_score, 4)
    return True, round(min_score, 4)


def is_abstract_only_evidence(source: SourceRecord, locator: str = "") -> bool:
    """Return True when a claim from a paper/preprint is backed only by an abstract (no verified full-text passage)."""
    if source.kind in (SourceKind.UNIPROT, SourceKind.PDB, SourceKind.NCBI_RECORD):
        return False
    if not (source.full_text or "").strip():
        return True
    loc = (locator or "").strip()
    if not loc or _ABSTRACT_LOCATOR_RE.match(loc):
        return True
    return False


def is_secondary_citation_evidence(
    quote: str,
    locator: str = "",
    statement: str = "",
) -> tuple[bool, str]:
    """Detect secondary-citation laundering where a primary paper merely cites another publication's result."""
    if _REPRODUCED_FROM_RE.search(quote) or _STMT_SECONDARY_FRAMING_RE.search(statement):
        return True, "quote/statement explicitly relays an earlier publication's result"

    loc = (locator or "").strip()
    is_intro = bool(_INTRO_LOCATOR_RE.search(loc))
    is_disc_only = bool(_DISCUSSION_ONLY_LOCATOR_RE.search(loc)) and not bool(_RESULTS_AND_DISCUSSION_RE.search(loc))
    is_concl_sub = bool(_CONCLUSION_SUB_LOCATOR_RE.search(loc))

    has_third_party = bool(_THIRD_PARTY_CITE_RE.search(quote))
    has_passive_prior = bool(_PASSIVE_PRIOR_WORK_RE.search(quote))
    has_here_we = bool(_HERE_WE_PRIMARY_RE.search(quote))
    has_primary_data = bool(_FIRST_PERSON_PRIMARY_DATA_RE.search(quote))

    if is_intro:
        if has_third_party or has_passive_prior or (not has_here_we and not has_primary_data):
            return True, "secondary/background citation extracted from Introduction"

    if is_disc_only or is_concl_sub:
        if (has_third_party or has_passive_prior) and not has_primary_data:
            return True, "secondary citation extracted from Discussion/Conclusion"

    if (has_third_party or has_passive_prior) and not has_primary_data and not has_here_we:
        return True, "secondary citation attributing findings to an external publication"

    return False, ""


def is_hypothesis_or_speculative_evidence(
    quote: str,
    locator: str = "",
    statement: str = "",
) -> tuple[bool, str]:
    """Detect computational models or Discussion-only hypotheses that must not be promoted as primary experimental facts."""
    combined = f"{statement} {quote}"
    if _COMPUTATIONAL_MODEL_RE.search(combined) and not _EXPT_STRUCTURE_RE.search(quote):
        return True, "computational/structural model without experimental structure verification"

    if _STMT_HYPOTHESIS_RE.search(statement):
        return True, "statement explicitly reports a hypothesis or speculation"

    loc = (locator or "").strip()
    is_disc_only = bool(_DISCUSSION_ONLY_LOCATOR_RE.search(loc)) and not bool(_RESULTS_AND_DISCUSSION_RE.search(loc))
    if is_disc_only and _SPECULATIVE_QUOTE_RE.search(quote):
        has_direct_result = bool(
            re.search(
                r"\b(?:we\s+(?:found|observed|measured|tested|detected|quantified)|"
                r"fig(?:ure|\.)?\s*s?\d|table\s+s?\d|p\s*[<≤=]\s*0\.\d)\b",
                quote,
                re.IGNORECASE,
            )
        )
        if not has_direct_result:
            return True, "speculative hypothesis from Discussion without direct experimental measurement"

    return False, ""


def is_provisional_or_single_group_statement(statement: str) -> bool:
    """Return True if a claim's own wording declares it provisional, abstract-only, or single-group."""
    return bool(_PROVISIONAL_STMT_RE.search(statement or ""))


def _norm_for_entailment(text: str) -> str:
    s = _INLINE_TAG_RE.sub("", text)
    s = _PUNCT_DASH_RE.sub("-", s)
    s = (
        s.replace("µ", "u")
        .replace("μ", "u")
        .replace("α", "alpha")
        .replace("β", "beta")
        .replace("γ", "gamma")
        .replace("×", "x")
        .replace("\u2019", "'")
        .replace("\u2018", "'")
    )
    # Normalize scientific notation exponents like `10^-6`, `10−6`, `10-6` -> `10e-6`
    s = re.sub(r"10\s*\^\s*([+-]?\d+)", r"10e\1", s)
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    return s.lower()


def _canon_num(raw: str) -> str:
    if "." in raw:
        val = raw.rstrip("0").rstrip(".")
        return val if val else "0"
    return raw.lstrip("0") or "0"


def _extract_statement_numbers(statement: str) -> set[str]:
    # Preserve uppercase ribosomal subunit tags (16S, 18S, 28S) so they aren't parsed as seconds (`16 s`)
    pre_cleaned = re.sub(r"\b(?:16|18|23|28|30|40|50|60|70|80)S\b", " ", statement)
    norm = _norm_for_entailment(pre_cleaned)
    norm = _SOURCE_ID_RE.sub(" ", norm)
    norm = _AIM_REF_RE.sub(" ", norm)
    # Remove standalone 4-digit years unless immediately attached to a non-year unit
    norm = re.sub(
        r"\b(?:19|20)\d{2}\b(?!\s*(?:nm|um|mm|mg|ug|ng|ml|ul|rpm|gy|kda|da|bp|kb|%|fold|x))",
        " ",
        norm,
    )
    nums: set[str] = set()
    for pat in (_STANDALONE_NUM_RE, _UNIT_NUM_RE):
        for m in pat.finditer(norm):
            nums.add(_canon_num(m.group(1)))
    return nums


def _extract_quote_number_bag(quote: str) -> set[str]:
    norm = _norm_for_entailment(quote)
    bag: set[str] = set()
    for m in re.finditer(r"\d+(?:\.\d+)?", norm):
        bag.add(_canon_num(m.group(0)))
    for word, digit in _WORD_TO_NUM.items():
        if re.search(rf"\b{word}\b", norm):
            bag.add(digit)
    if "two-third" in norm or "two third" in norm:
        bag.update({"2", "3", "67", "66"})
    if "one-third" in norm or "one third" in norm:
        bag.update({"1", "3", "33"})
    return bag


def _extract_distinctive_bio_ids(statement: str) -> set[str]:
    cleaned = _SOURCE_ID_RE.sub(" ", statement)
    cleaned = _AIM_REF_RE.sub(" ", cleaned)
    ids: set[str] = set()
    for m in _BIO_ID_RE.finditer(cleaned):
        tok = m.group(0)
        low = tok.lower()
        compact = re.sub(r"[^a-z0-9]", "", low)
        if compact in _COMMON_NON_BIO_ALNUM:
            continue
        # Skip pure measurement-unit words like `200uM`, `50mg`, `10d`, `5ml` (handled by numeric check)
        if re.fullmatch(r"(?:day|fig|table|exp|p)\d+[a-z]?", compact):
            continue
        # Only check distinctive alphanumeric symbols (mixed-case or 4+ chars with letters & digits, e.g., Thr172, A630, TiGS2, Drsl3, Socs36E, GC363, SP600125, ND-75, GstD2, attP3B)
        has_upper = any(ch.isupper() for ch in tok)
        if has_upper and len(compact) >= 3:
            ids.add(tok)
    return ids


def check_claim_quote_entailment(statement: str, quote: str) -> tuple[bool, list[str]]:
    """Mechanically check that quantitative parameters and distinctive identifiers in `statement` appear in `quote`."""
    issues: list[str] = []
    if not statement.strip() or not quote.strip():
        return False, ["empty statement or quote"]

    stmt_nums = _extract_statement_numbers(statement)
    quote_nums = _extract_quote_number_bag(quote)
    missing_nums = sorted(stmt_nums - quote_nums)
    for num in missing_nums:
        issues.append(f"ungrounded number '{num}' absent from quote")

    quote_compact = re.sub(r"[^a-z0-9]", "", _norm_for_entailment(quote))
    for tok in sorted(_extract_distinctive_bio_ids(statement)):
        tok_compact = re.sub(r"[^a-z0-9]", "", _norm_for_entailment(tok))
        if tok_compact and tok_compact not in quote_compact:
            # Allow faithful hyphenated morphological forms like `phospho-S6K` matching `phosphorylation of S6K`
            parts = [p for p in re.split(r"[-_]", _norm_for_entailment(tok)) if p]
            if len(parts) == 2 and parts[0].isalpha() and len(parts[0]) >= 4 and any(ch.isdigit() for ch in parts[1]):
                if parts[1] in quote_compact and parts[0][:4] in quote_compact:
                    continue
            issues.append(f"ungrounded identifier '{tok}' absent from quote")

    return len(issues) == 0, issues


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
    if source.venue and _REVIEW_VENUE_RE.search(source.venue):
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
    *,
    is_abstract_only: bool = False,
    is_secondary_citation: bool = False,
    is_hypothesis_or_model: bool = False,
    is_provisional_statement: bool = False,
) -> EvidenceTier:
    """Assign an explicit scientific EvidenceTier without inflating citation counts into independent replication.

    Rules:
    - Retracted sources -> `RETRACTED`.
    - Reviews, editorials, secondary citations (Intro/Discussion attributing prior work), computational models,
      and speculative Discussion hypotheses -> capped at `TIER_3`.
    - Explicitly contradicted claims (`contradicting_groups >= 1`) -> `CONTESTED`.
    - Curated DB records: Swiss-Prot reviewed UniProt or high-res PDB (`<= pdb_high_res_angstrom`) -> `TIER_1`.
    - Primary peer-reviewed papers earn `TIER_1` ONLY with verified claim-level `independent_replications >= 1`
      backed by full-text evidence (never solely from publication citation count / `independent_citing_groups`,
      never when `is_abstract_only=True`, and never when self-declared provisional/single-group).
    - Single-group primary papers (including well-cited papers with `independent_citing_groups >= 1`,
      `citation_count >= 15`, `nih_rcr >= 1.0`, or within `unfollowed_grace_years`) -> `TIER_2A`.
    - Older low-citation primary papers with zero independent citing groups -> `TIER_2B`.
    """
    qcfg = cfg or QualityConfig()
    now_year = current_year or datetime.now(UTC).year

    if primary_source.is_retracted:
        return EvidenceTier.RETRACTED

    if is_review_or_editorial_source(primary_source) or quality.db_quality.get("is_review_or_editorial"):
        return EvidenceTier.TIER_3

    if is_secondary_citation or is_hypothesis_or_model:
        return EvidenceTier.TIER_3

    if contradicting_groups >= 1:
        return EvidenceTier.CONTESTED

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

    if independent_replications >= 1 and not is_abstract_only and not is_provisional_statement:
        return EvidenceTier.TIER_1

    age = now_year - (primary_source.pub_year or now_year)
    if age <= qcfg.unfollowed_grace_years:
        return EvidenceTier.TIER_2A

    if (
        quality.independent_citing_groups >= 1
        or (quality.nih_rcr is not None and quality.nih_rcr >= 1.0)
        or quality.citation_count >= 15
    ):
        return EvidenceTier.TIER_2A

    return EvidenceTier.TIER_2B
