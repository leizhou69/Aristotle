"""RollUpAgent: Bottom-up parent Aim synthesizer with on-demand child evidence inspection and footnote enforcement."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from aristotle.config import ModelProfile, WorkspaceConfig
from aristotle.domain.models import AimNode
from aristotle.models.gateway import ModelGateway

_FOOTNOTE_DEF_RE = re.compile(
    r"^\[\^((?:ev|clm)_[A-Za-z0-9_-]+)\]:\s*`([^`]+)`\s*(.*)$"
)
_FOOTNOTE_REF_RE = re.compile(r"\[\^((?:ev|clm)_[A-Za-z0-9_-]+)\]")
_BARE_SOURCE_REF_RE = re.compile(
    r"\b(?:pmid:\s*(\d+)|PMID[:\s]+(\d+)|doi:\s*(10\.\d{4,9}/[^\s,;)\]]+))\b",
    re.IGNORECASE,
)


class RollUpInspectionRequest(BaseModel):
    evidence_files_to_inspect: list[str] = Field(default_factory=list)
    reason: str = ""


class RollUpOutput(BaseModel):
    executive_synthesis: str
    cross_aim_contradictions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


def _extract_source_id_from_match(m: re.Match[str]) -> str:
    if m.group(1):
        return f"pmid:{m.group(1)}"
    if m.group(2):
        return f"pmid:{m.group(2)}"
    return f"doi:{m.group(3).rstrip('.,;:')}"


def find_rollup_citation_issues(
    roll_out: RollUpOutput,
    valid_ev_ids: set[str],
    ev_to_source: dict[str, str] | None = None,
) -> dict[str, list[str]]:
    """Audit a `RollUpOutput` for unknown/dangling footnote IDs and bare PMID/DOI citations lacking `[^ev_...]`."""
    unknown_footnotes: list[str] = []
    bare_source_refs: list[str] = []

    texts = [
        ("executive_synthesis", roll_out.executive_synthesis),
        *((f"cross_aim_contradictions[{i}]", t) for i, t in enumerate(roll_out.cross_aim_contradictions)),
        *((f"open_questions[{i}]", t) for i, t in enumerate(roll_out.open_questions)),
    ]

    for loc_label, text in texts:
        if not text:
            continue
        for fn_id in _FOOTNOTE_REF_RE.findall(text):
            if fn_id not in valid_ev_ids:
                unknown_footnotes.append(f"{loc_label}: [^{fn_id}]")

        for line in text.splitlines():
            for sent in re.split(r"(?<=[.!?])\s+(?!\[\^)", line):
                if not sent.strip():
                    continue
                sent_fns = _FOOTNOTE_REF_RE.findall(sent)
                sent_fn_sources = {
                    ev_to_source[fid].lower()
                    for fid in sent_fns
                    if ev_to_source and fid in ev_to_source
                }
                for m in _BARE_SOURCE_REF_RE.finditer(sent):
                    sid = _extract_source_id_from_match(m).lower()
                    if not sent_fns or (ev_to_source is not None and sid not in sent_fn_sources):
                        bare_source_refs.append(f"{loc_label}: bare `{m.group(0)}` without matching [^ev_...]")

    return {
        "unknown_footnotes": sorted(set(unknown_footnotes)),
        "bare_source_refs": sorted(set(bare_source_refs)),
    }


def sanitize_rollup_citations(
    roll_out: RollUpOutput,
    valid_ev_ids: set[str],
    source_to_ev_ids: dict[str, list[str]],
) -> RollUpOutput:
    """Deterministically drop hallucinated footnote tokens and resolve unambiguous bare PMID/DOI refs when possible."""

    def _clean_text(text: str) -> str:
        # 1. Strip any hallucinated `[^ev_...]` / `[^clm_...]` not present in valid child evidence
        def _keep_valid_fn(m: re.Match[str]) -> str:
            return m.group(0) if m.group(1) in valid_ev_ids else ""

        cleaned = _FOOTNOTE_REF_RE.sub(_keep_valid_fn, text)

        # 2. If a bare `pmid:XXXX` has a single unambiguous child `ev_id` and no `[^ev_...]` immediately follows, attach it
        def _attach_unique_ev(m: re.Match[str]) -> str:
            sid = _extract_source_id_from_match(m).lower()
            candidates = source_to_ev_ids.get(sid, [])
            if len(candidates) == 1:
                ev_id = candidates[0]
                after = cleaned[m.end() : m.end() + 40]
                if f"[^{ev_id}]" not in after:
                    return f"{m.group(0)} [^{ev_id}]"
            return m.group(0)

        cleaned = _BARE_SOURCE_REF_RE.sub(_attach_unique_ev, cleaned)
        return re.sub(r" {2,}", " ", cleaned).strip()

    return RollUpOutput(
        executive_synthesis=_clean_text(roll_out.executive_synthesis),
        cross_aim_contradictions=[_clean_text(item) for item in roll_out.cross_aim_contradictions],
        open_questions=[_clean_text(q) for q in roll_out.open_questions],
    )


class RollUpAgent:
    """Regenerates a parent Aim's `<slug>_summary.md` & `<slug>_history.md` from child Sub-Aim summaries, escalating to child `{evidence}.md` only when needed."""

    def __init__(self, cfg: WorkspaceConfig, gateway: ModelGateway) -> None:
        self.cfg = cfg
        self.gateway = gateway

    async def rollup_parent(
        self,
        parent: AimNode,
        children: list[AimNode],
        folder_paths: dict[str, Path],
        run_id: str,
        profile: ModelProfile,
        perspective: str,
        errors_ledger_text: str,
        model_override: str | None = None,
        effort: str | None = None,
    ) -> Path:
        writer_model = profile.model_for_role("rollup_writer", override=model_override)
        is_mock = writer_model.startswith(("mock", "mock-alt"))
        eff = effort if effort is not None else profile.effort
        max_tok = profile.structured_max_tokens
        parent_folder = folder_paths[parent.aim_id]
        summary_path = parent_folder / f"{parent.slug}_summary.md"
        history_path = parent_folder / f"{parent.slug}_history.md"

        child_blocks: list[str] = []
        available_child_evidence: dict[str, Path] = {}
        child_citations: list[str] = []
        valid_ev_ids: set[str] = set()
        ev_to_source: dict[str, str] = {}
        source_to_ev_ids: dict[str, list[str]] = {}
        valid_footnote_catalog: list[str] = []

        for ch in children:
            cfolder = folder_paths[ch.aim_id]
            csum_file = cfolder / f"{ch.slug}_summary.md"
            chist_file = cfolder / f"{ch.slug}_history.md"
            csum_txt = csum_file.read_text(encoding="utf-8") if csum_file.exists() else ""
            chist_tail = "\n".join(chist_file.read_text(encoding="utf-8").splitlines()[-15:]) if chist_file.exists() else ""
            child_blocks.append(
                f"### Child {ch.aim_id} ({ch.title})\n"
                f"SUMMARY:\n{csum_txt}\n\nRECENT_HISTORY:\n{chist_tail}"
            )
            for line in csum_txt.splitlines():
                m_def = _FOOTNOTE_DEF_RE.match(line.strip())
                if m_def:
                    ev_id, src_id, rest = m_def.group(1), m_def.group(2).strip(), m_def.group(3).strip()
                    child_citations.append(line.strip())
                    valid_ev_ids.add(ev_id)
                    ev_to_source[ev_id] = src_id
                    src_key = src_id.lower()
                    if ev_id not in source_to_ev_ids.setdefault(src_key, []):
                        source_to_ev_ids[src_key].append(ev_id)
                    valid_footnote_catalog.append(f"- `[^{ev_id}]` -> `{src_id}` {rest[:180]}")
            for ev_f in cfolder.glob("*_evidence.md"):
                rel_key = f"{ch.aim_id}/{ev_f.name}"
                available_child_evidence[rel_key] = ev_f

        # Step 1: Check whether any child `{specific_evidence}.md` card must be read on demand
        inspect_sys = (
            "You are an Aristotle Parent RollUpAgent. Review child Sub-Aim summaries and decide "
            "whether any specific child evidence files must be opened to resolve contradictions or verify nuances. "
            "Keep `evidence_files_to_inspect` empty unless necessary."
        )
        inspect_user = (
            f"PARENT_AIM: {parent.aim_id} — {parent.title}\n"
            f"AVAILABLE_CHILD_EVIDENCE_FILES: {list(available_child_evidence.keys())}\n\n"
            + "\n\n".join(child_blocks)
        )
        inspect_req = await self.gateway.complete_structured(
            system=inspect_sys,
            user=inspect_user,
            schema=RollUpInspectionRequest,
            model=writer_model,
            effort=eff,
            max_tokens=max_tok,
            api_base=profile.api_base,
        )

        inspected_blobs: list[str] = []
        for req_key in inspect_req.evidence_files_to_inspect[:6]:
            ev_path = available_child_evidence.get(req_key)
            if ev_path and ev_path.is_file():
                inspected_blobs.append(f"#### Inspected `{req_key}`\n{ev_path.read_text(encoding='utf-8')}")

        # Step 2: Synthesize parent roll-up summary enforcing WIKI.md §1 claim-level footnotes & tier honesty
        roll_sys = (
            "You are an Aristotle Parent RollUpAgent. Synthesize child Sub-Aim summaries into a concise, "
            "high-signal parent Aim summary.\n"
            "MANDATORY CONTRACT RULES (`WIKI.md` §1–§2):\n"
            "1. VERIFIABLE FOOTNOTES ONLY: Every factual scientific claim in `executive_synthesis`, "
            "`cross_aim_contradictions`, and `open_questions` MUST carry at least one exact `[^ev_...]` footnote token "
            "copied verbatim from VALID_CHILD_FOOTNOTES.\n"
            "2. NO BARE PMIDs OR DOIs: NEVER cite a bare `pmid:12345678`, `PMID 12345678`, or `doi:10...` without an "
            "attached `[^ev_...]` footnote supporting that specific factual claim. Prefer citing `[^ev_...]` directly.\n"
            "3. HONEST EVIDENCE TIERS: Preserve exact evidence tiers from child summaries (`Tier 1` ONLY when genuinely "
            "replicated across independent primary groups; `Tier 2A` for single-group primary; `Tier 2B` for unfollowed primary; "
            "`Tier 3` for reviews/secondary citations/hypotheses/preliminary; `Contested` for conflicts). NEVER label "
            "single-group, citation-counted, or abstract-only claims as 'Tier 1' or 'independently verified'. Explicitly "
            "note `[abstract-only]` boundaries where applicable.\n"
            "4. NO UNGROUNDED DETAILS: Never introduce numbers, doses, strains, sexes, or causal claims absent from the "
            "cited child claims or inspected evidence cards. Surface experimental contradictions explicitly rather than averaging them away."
        )
        catalog_block = (
            "\n\nVALID_CHILD_FOOTNOTES (use ONLY these exact [^ev_...] tokens):\n"
            + "\n".join(dict.fromkeys(valid_footnote_catalog[:200]))
            if valid_footnote_catalog
            else ""
        )
        roll_user = (
            f"PARENT_AIM: {parent.aim_id} — {parent.title}\n"
            f"QUESTION: {parent.question}\n"
            f"STANDING_ERRORS_TO_AVOID:\n{errors_ledger_text[-6000:]}"
            f"{catalog_block}\n\n"
            + "\n\n".join(child_blocks)
            + ("\n\nINSPECTED_EVIDENCE:\n" + "\n\n".join(inspected_blobs) if inspected_blobs else "")
        )
        roll_out = await self.gateway.complete_structured(
            system=roll_sys,
            user=roll_user,
            schema=RollUpOutput,
            model=writer_model,
            effort=eff,
            max_tokens=max_tok,
            api_base=profile.api_base,
        )

        # Bounded 1-shot citation repair if live model emitted bare PMIDs or unknown footnotes
        if valid_ev_ids and not is_mock:
            issues = find_rollup_citation_issues(roll_out, valid_ev_ids, ev_to_source)
            if issues["unknown_footnotes"] or issues["bare_source_refs"]:
                repair_sys = (
                    "You are an Aristotle citation contract auditor (`WIKI.md` §1). "
                    "Fix EVERY bare PMID/DOI citation and EVERY unknown footnote in the draft RollUpOutput JSON below "
                    "by attaching exact valid `[^ev_...]` tokens from VALID_CHILD_FOOTNOTES (and removing any bare source "
                    "IDs that have no verified child claim). Preserve all scientific nuances and return valid RollUpOutput JSON."
                )
                repair_user = (
                    f"CITATION_ISSUES_FOUND:\n{json.dumps(issues, indent=2)}\n\n"
                    f"DRAFT_ROLLUP_JSON:\n{roll_out.model_dump_json(indent=2)}"
                    f"{catalog_block}"
                )
                try:
                    roll_out = await self.gateway.complete_structured(
                        system=repair_sys,
                        user=repair_user,
                        schema=RollUpOutput,
                        model=writer_model,
                        effort=eff,
                        max_tokens=max_tok,
                        api_base=profile.api_base,
                    )
                except Exception:
                    pass

        if valid_ev_ids:
            roll_out = sanitize_rollup_citations(roll_out, valid_ev_ids, source_to_ev_ids)

        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        models_used = {"rollup_writer": writer_model}
        if eff:
            models_used["effort"] = eff
        md_lines = [
            "---",
            f"aim_id: {parent.aim_id}",
            f"slug: {parent.slug}",
            f"run_id: {run_id}",
            f"perspective: {perspective}",
            f"models_used: {json.dumps(models_used)}",
            f"rolled_up_children: {json.dumps([c.aim_id for c in children])}",
            f"updated_at: {stamp}",
            "---",
            f"# {parent.aim_id} — {parent.title} (Parent Roll-Up)",
            "",
            "## Synthesis Across Sub-Aims",
            roll_out.executive_synthesis,
            "",
            "## Sub-Aim Pointers",
            *[
                f"- **{c.aim_id} — {c.title}:** [`{c.slug}_summary.md`]({c.slug}/{c.slug}_summary.md)"
                for c in children
            ],
            "",
        ]
        if roll_out.cross_aim_contradictions:
            md_lines.extend(
                [
                    "## Cross-Aim Contradictions",
                    *[f"- {item}" for item in roll_out.cross_aim_contradictions],
                    "",
                ]
            )
        if roll_out.open_questions:
            md_lines.extend(
                [
                    "## Open Questions",
                    *[f"- {q}" for q in roll_out.open_questions],
                    "",
                ]
            )
        if child_citations:
            md_lines.extend(
                [
                    "## Child Verifiable References",
                    *dict.fromkeys(child_citations),
                    "",
                ]
            )

        summary_path.write_text("\n".join(md_lines), encoding="utf-8")

        hist_entry = (
            f"\n## [{stamp}] Roll-Up `{run_id}` (perspective: `{perspective}`)\n"
            f"- **Model:** `{writer_model}`\n"
            f"- **Children synthesized:** {', '.join(c.aim_id for c in children)}\n"
            f"- **On-demand child evidence inspected:** {len(inspected_blobs)} file(s)\n"
        )
        with history_path.open("a", encoding="utf-8") as fh:
            fh.write(hist_entry)

        return summary_path
