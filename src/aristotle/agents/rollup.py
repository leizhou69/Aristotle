"""RollUpAgent: Bottom-up parent Aim synthesizer with on-demand child evidence inspection."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from aristotle.config import ModelProfile, WorkspaceConfig
from aristotle.domain.models import AimNode
from aristotle.models.gateway import ModelGateway


class RollUpInspectionRequest(BaseModel):
    evidence_files_to_inspect: list[str] = Field(default_factory=list)
    reason: str = ""


class RollUpOutput(BaseModel):
    executive_synthesis: str
    cross_aim_contradictions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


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
        eff = effort if effort is not None else profile.effort
        max_tok = profile.structured_max_tokens
        parent_folder = folder_paths[parent.aim_id]
        summary_path = parent_folder / f"{parent.slug}_summary.md"
        history_path = parent_folder / f"{parent.slug}_history.md"

        child_blocks: list[str] = []
        available_child_evidence: dict[str, Path] = {}
        child_citations: list[str] = []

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
                if line.startswith("[^ev_"):
                    child_citations.append(line)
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

        # Step 2: Synthesize parent roll-up summary preserving verified citations and tiers
        roll_sys = (
            "You are an Aristotle Parent RollUpAgent. Synthesize child Sub-Aim summaries into a concise, "
            "high-signal parent Aim summary. Preserve evidence tier distinctions (Tier 1 vs single-group vs preliminary) "
            "and surface contradictions explicitly rather than averaging them away."
        )
        roll_user = (
            f"PARENT_AIM: {parent.aim_id} — {parent.title}\n"
            f"QUESTION: {parent.question}\n"
            f"STANDING_ERRORS_TO_AVOID:\n{errors_ledger_text[-6000:]}\n\n"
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
