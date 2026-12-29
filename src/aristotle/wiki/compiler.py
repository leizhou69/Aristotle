"""Karpathy-style `/raw` -> `/wiki` compiler with callout harvesting, human-edit protection, and perspective comparison."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from aristotle.aims import ensure_aim_folder_tree, load_aims_file, prune_orphaned_aim_dirs
from aristotle.config import WorkspaceConfig
from aristotle.domain.models import AimNode, ClaimRecord, EvidenceTier, FeedbackRecord, RunRecord, SourceKind, SourceRecord
from aristotle.models.gateway import ModelGateway
from aristotle.quality import is_abstract_only_evidence
from aristotle.store.repository import RepositoryBroker

_FOOTNOTE_REF_RE = re.compile(r"\[\^((?:ev|clm)_[A-Za-z0-9_-]+)\]")

_CALLOUT_RE = re.compile(
    r"^>\s*\[!feedback\]([^\n]*)\n((?:^>.*\n?)*)",
    re.IGNORECASE | re.MULTILINE,
)
_ARTIFACT_CB_RE = re.compile(
    r"^\s*-\s*\[([xX])\]\s*(Keep|Drop)\s+`([0-9a-f]{8,64})`",
    re.MULTILINE,
)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def extract_human_edited_lines(compiled_text: str, current_text: str) -> list[str]:
    """Identify substantive lines added or modified by the researcher in a `wiki/` page."""
    old_lines = {ln.strip() for ln in compiled_text.splitlines() if ln.strip()}
    added: list[str] = []
    for raw_ln in current_text.splitlines():
        s = raw_ln.strip()
        if not s or s.startswith(("---", "compiled_at:", "run_id:", "> [!feedback]")):
            continue
        if s not in old_lines and len(s) >= 12:
            added.append(raw_ln)
    return added


def collect_workspace_feedback(cfg: WorkspaceConfig, broker: RepositoryBroker) -> list[FeedbackRecord]:
    """Harvest `> [!feedback]` callouts, direct human edits in `wiki/`, and artifact curation checkboxes."""
    collected: list[FeedbackRecord] = []
    existing_unconsumed = {fb.raw_text.strip() for fb in broker.get_unconsumed_feedback()}

    # 1. Scan wiki/ and raw/aims/*_summary.md for Obsidian > [!feedback] callouts
    scan_files = list(cfg.wiki_dir.rglob("*.md")) + list(cfg.raw_aims_dir.rglob("*_summary.md"))
    for md_file in scan_files:
        if not md_file.is_file():
            continue
        txt = md_file.read_text(encoding="utf-8")
        aim_hint = _infer_aim_from_path(md_file)
        for m in _CALLOUT_RE.finditer(txt):
            meta_str = m.group(1).strip()
            body_lines = [re.sub(r"^>\s?", "", ln).strip() for ln in m.group(2).splitlines()]
            body = " ".join(ln for ln in body_lines if ln).strip()
            if not body or body in existing_unconsumed:
                continue
            rating_m = re.search(r"rating=(\d)", meta_str)
            rating = int(rating_m.group(1)) if rating_m else None
            fb = FeedbackRecord(
                feedback_id=f"fb_{uuid.uuid4().hex[:10]}",
                aim_id=aim_hint,
                target_kind="wiki_page" if cfg.wiki_dir in md_file.parents else "summary",
                target_id=str(md_file.relative_to(cfg.root)),
                intent="callout_feedback",
                rating=rating,
                raw_text=body,
                origin="callout",
            )
            broker.record_feedback(fb)
            existing_unconsumed.add(body)
            collected.append(fb)

    # 2. Detect direct human edits in wiki/*.md against compiled_hash
    for wiki_md in cfg.wiki_dir.rglob("*.md"):
        if not wiki_md.is_file() or wiki_md.name == "artifacts-review.md":
            continue
        rel = str(wiki_md.relative_to(cfg.root))
        state = broker.get_wiki_page_state(rel)
        if not state:
            continue
        cur_txt = wiki_md.read_text(encoding="utf-8")
        if _sha256_text(cur_txt) != state["compiled_hash"]:
            edited_lines = extract_human_edited_lines(state["compiled_content"], cur_txt)
            if edited_lines:
                joined = "\n".join(edited_lines)
                if joined not in existing_unconsumed:
                    fb = FeedbackRecord(
                        feedback_id=f"fb_{uuid.uuid4().hex[:10]}",
                        aim_id=_infer_aim_from_path(wiki_md),
                        target_kind="wiki_page",
                        target_id=rel,
                        intent="keep_phrasing",
                        raw_text=joined,
                        origin="wiki_diff",
                    )
                    broker.record_feedback(fb)
                    existing_unconsumed.add(joined)
                    collected.append(fb)
                merged_spans = list(dict.fromkeys([*state["protected_spans"], *edited_lines]))
                broker.record_wiki_page(
                    page_path=rel,
                    aim_id=_infer_aim_from_path(wiki_md),
                    compiled_hash=_sha256_text(cur_txt),
                    compiled_content=cur_txt,
                    protected_spans=merged_spans,
                    run_id=state["compiled_by_run"] or "human_edit",
                )

    # 3. Sync artifact keep/drop checkboxes from wiki/artifacts-review.md
    art_rev = cfg.wiki_dir / "artifacts-review.md"
    if art_rev.is_file():
        rev_txt = art_rev.read_text(encoding="utf-8")
        for m in _ARTIFACT_CB_RE.finditer(rev_txt):
            action = m.group(2).lower()
            art_prefix = m.group(3)
            new_status = "kept" if action == "keep" else "dropped"
            broker.update_artifact_status(art_prefix, new_status)

    return collected


def _extract_rollup_sections(summary_path: Path) -> dict[str, str]:
    """Extract parent roll-up narrative sections from a `raw/aims/.../*_summary.md` file."""
    if not summary_path.is_file():
        return {}
    raw = summary_path.read_text(encoding="utf-8")
    # Strip YAML frontmatter if present
    body = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", raw, count=1, flags=re.DOTALL)

    target_headings = (
        "Synthesis Across Sub-Aims",
        "Cross-Aim Contradictions",
        "Open Questions",
    )
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    def _flush() -> None:
        if current in target_headings:
            content = "\n".join(buf).strip()
            if content:
                sections[current] = content

    for line in body.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            _flush()
            current = m.group(1).strip()
            buf = []
        elif current is not None:
            buf.append(line)
    _flush()

    if "Synthesis Across Sub-Aims" not in sections:
        return {}
    return sections


def _infer_aim_from_path(path: Path) -> str | None:
    stem = path.stem.replace("_summary", "")
    m = re.match(r"^(A\d+(?:\.\d+)*)", stem)
    return m.group(1) if m else None


class WikiCompiler:
    """Compiles `/raw/aims/` discovery summaries and verified DuckDB claims into `/wiki/`, preserving human edits."""

    def __init__(
        self,
        cfg: WorkspaceConfig,
        broker: RepositoryBroker,
        gateway: ModelGateway | None = None,
    ) -> None:
        self.cfg = cfg
        self.broker = broker
        self.gateway = gateway

    async def compile_workspace(
        self,
        scope_aim_id: str | None = None,
        profile_name: str | None = None,
        model_override: str | None = None,
    ) -> list[Path]:
        collect_workspace_feedback(self.cfg, self.broker)
        self.broker.deduplicate_active_claims(aim_id=scope_aim_id)
        self.broker.sync_evidence_tiers(cfg=self.cfg.quality)
        nodes, node_map = load_aims_file(self.cfg.aims_path, write_missing_ids=False)
        if self.cfg.raw_aims_dir.is_dir():
            folder_paths = ensure_aim_folder_tree(self.cfg.raw_aims_dir, nodes, node_map)
            prune_orphaned_aim_dirs(self.cfg.raw_aims_dir, folder_paths)
        profile = self.cfg.get_profile(profile_name)
        wiki_model = profile.model_for_role("wiki_compiler", override=model_override)

        run_id = f"run_wiki_{uuid.uuid4().hex[:10]}"
        run_rec = RunRecord(
            run_id=run_id,
            aim_id=scope_aim_id,
            run_kind="compile",
            perspective=wiki_model,
            models_used={"wiki_compiler": wiki_model},
            status="running",
        )
        self.broker.upsert_run(run_rec)

        sources_map = self.broker.get_sources_map()
        all_evidence_map = self.broker.get_all_active_evidence_map()
        written_pages: list[Path] = []
        aims_wiki_dir = self.cfg.wiki_dir / "aims"
        aims_wiki_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg.wiki_dir / "entities").mkdir(parents=True, exist_ok=True)

        top_aims = [n for n in nodes if n.parent_id is None]
        if scope_aim_id:
            root_id = scope_aim_id.split(".")[0]
            top_aims = [n for n in top_aims if n.aim_id == root_id or n.aim_id == scope_aim_id]

        for top in top_aims:
            page_path = aims_wiki_dir / f"{top.aim_id}.md"
            rel_page = str(page_path.relative_to(self.cfg.root))
            prev_state = self.broker.get_wiki_page_state(rel_page)
            protected_spans: list[str] = list(prev_state["protected_spans"]) if prev_state else []

            subtree_nodes = self._collect_subtree(top.aim_id, node_map)
            rendered = self._render_verified_wiki_page(
                top=top,
                subtree_nodes=subtree_nodes,
                node_map=node_map,
                sources_map=sources_map,
                all_evidence_map=all_evidence_map,
                protected_spans=protected_spans,
                wiki_model=wiki_model,
                run_id=run_id,
            )
            page_path.write_text(rendered, encoding="utf-8")
            self.broker.record_wiki_page(
                page_path=rel_page,
                aim_id=top.aim_id,
                compiled_hash=_sha256_text(rendered),
                compiled_content=rendered,
                protected_spans=protected_spans,
                run_id=run_id,
            )
            written_pages.append(page_path)

        index_path = self._write_index_page(nodes, wiki_model, run_id)
        written_pages.append(index_path)
        art_rev_path = self._write_artifacts_review_page()
        written_pages.append(art_rev_path)

        run_rec.status = "completed"
        run_rec.ended_at = datetime.now(UTC)
        self.broker.upsert_run(run_rec)
        return written_pages

    def _collect_subtree(self, root_id: str, node_map: dict[str, AimNode]) -> list[AimNode]:
        out = [node_map[root_id]]
        for cid in node_map[root_id].children:
            if cid in node_map:
                out.extend(self._collect_subtree(cid, node_map))
        return out

    def _format_evidence_footnote(
        self,
        fn_id: str,
        source_id: str,
        quote: str,
        locator: str,
        sources_map: dict[str, dict[str, object]],
    ) -> tuple[str, bool]:
        smeta = sources_map.get(source_id, {})
        kind_val = str(smeta.get("kind") or SourceKind.PRIMARY_PAPER.value)
        try:
            kind_enum = SourceKind(kind_val)
        except ValueError:
            kind_enum = SourceKind.PRIMARY_PAPER
        temp_src = SourceRecord(
            source_id=source_id,
            work_group_id=f"work:{source_id}",
            kind=kind_enum,
            title=str(smeta.get("title") or ""),
            abstract=str(smeta.get("abstract") or ""),
            full_text=str(smeta.get("full_text") or ""),
        )
        is_abs = is_abstract_only_evidence(temp_src, locator)
        cites = smeta.get("citation_count", 0)
        rcr = smeta.get("nih_rcr")
        citing_groups = smeta.get("independent_citing_groups", 0)
        rcr_txt = f", RCR={rcr:.2f}" if isinstance(rcr, (int, float)) else ""
        access_txt = (
            "curated-db"
            if kind_enum in (SourceKind.UNIPROT, SourceKind.PDB, SourceKind.NCBI_RECORD)
            else ("abstract-only" if is_abs else "full-text")
        )
        fn_line = (
            f"[^{fn_id}]: `{source_id}` ({smeta.get('title', '')}; cites={cites}{rcr_txt}, "
            f"citing_groups={citing_groups}, access={access_txt}) — "
            f'"{quote}" ({locator})'
        )
        return fn_line, is_abs

    def _render_verified_wiki_page(
        self,
        top: AimNode,
        subtree_nodes: list[AimNode],
        node_map: dict[str, AimNode],
        sources_map: dict[str, dict[str, object]],
        all_evidence_map: dict[str, dict[str, object]],
        protected_spans: list[str],
        wiki_model: str,
        run_id: str,
    ) -> str:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines: list[str] = [
            "---",
            f"aim_id: {top.aim_id}",
            f"run_id: {run_id}",
            f"model: {wiki_model}",
            f"models_used: {{wiki_compiler: {wiki_model}}}",
            f"compiled_at: {stamp}",
            "---",
            f"# {top.aim_id} — {top.title}",
            "",
        ]
        if top.question:
            lines.extend([f"**Core Question:** {top.question}", ""])

        footnotes: list[str] = []
        emitted_fn_ids: set[str] = set()
        referenced_parent_fns: list[str] = []

        for node in subtree_nodes:
            heading_prefix = "##" if node.aim_id == top.aim_id else "###"
            if node.aim_id != top.aim_id:
                lines.extend([f"{heading_prefix} {node.aim_id} — {node.title}", ""])

            has_rollup = False
            if node.children:
                summary_path = (
                    self.cfg.raw_aims_dir.joinpath(*node.rel_folder_parts(node_map))
                    / f"{node.slug}_summary.md"
                )
                rollup_sections = _extract_rollup_sections(summary_path)
                if rollup_sections:
                    has_rollup = True
                    sec_prefix = "##" if node.aim_id == top.aim_id else "####"
                    for sec_name in (
                        "Synthesis Across Sub-Aims",
                        "Cross-Aim Contradictions",
                        "Open Questions",
                    ):
                        sec_body = rollup_sections.get(sec_name)
                        if sec_body:
                            lines.extend([f"{sec_prefix} {sec_name}", "", sec_body, ""])
                            referenced_parent_fns.extend(_FOOTNOTE_REF_RE.findall(sec_body))

            claims = self.broker.get_claims_for_aim(node.aim_id)
            if not claims:
                if not has_rollup:
                    lines.extend(["*No verified claims recorded yet for this scope.*", ""])
                continue

            by_tier: dict[EvidenceTier, list[ClaimRecord]] = {}
            for c in claims:
                if c.evidence_tier == EvidenceTier.RETRACTED:
                    continue
                by_tier.setdefault(c.evidence_tier, []).append(c)

            for tier in (
                EvidenceTier.TIER_1,
                EvidenceTier.CONTESTED,
                EvidenceTier.TIER_2A,
                EvidenceTier.TIER_2B,
                EvidenceTier.TIER_3,
            ):
                t_claims = by_tier.get(tier, [])
                if not t_claims:
                    continue
                lines.append(f"#### {tier.badge}")
                for c in t_claims:
                    fn_tags: list[str] = []
                    claim_is_abs = bool(c.evidence)
                    for ev in c.evidence:
                        fn_id = ev.evidence_id
                        fn_tags.append(f"[^{fn_id}]")
                        fn_line, is_abs = self._format_evidence_footnote(
                            fn_id=fn_id,
                            source_id=ev.source_id,
                            quote=ev.quote,
                            locator=ev.locator,
                            sources_map=sources_map,
                        )
                        if not is_abs:
                            claim_is_abs = False
                        if fn_id not in emitted_fn_ids:
                            emitted_fn_ids.add(fn_id)
                            footnotes.append(fn_line)
                    cite_str = " ".join(fn_tags)
                    abs_prefix = (
                        "[abstract-only] "
                        if claim_is_abs and "abstract-only" not in c.statement.lower()
                        else ""
                    )
                    lines.append(f"- {abs_prefix}{c.statement} {cite_str}".strip())
                lines.append("")

        # Resolve any `[^ev_...]` referenced in parent roll-up sections that were not already emitted by child lists
        for ref_id in dict.fromkeys(referenced_parent_fns):
            if ref_id in emitted_fn_ids:
                continue
            ev_meta = all_evidence_map.get(ref_id)
            if ev_meta:
                fn_line, _ = self._format_evidence_footnote(
                    fn_id=ref_id,
                    source_id=str(ev_meta["source_id"]),
                    quote=str(ev_meta["quote"]),
                    locator=str(ev_meta["locator"]),
                    sources_map=sources_map,
                )
                emitted_fn_ids.add(ref_id)
                footnotes.append(fn_line)

        if protected_spans:
            lines.extend(
                [
                    "## Researcher Notes & Protected Edits",
                    "",
                    *protected_spans,
                    "",
                ]
            )

        if footnotes:
            lines.extend(["## Verified Source References", "", *dict.fromkeys(footnotes), ""])

        return "\n".join(lines)

    def _write_index_page(self, nodes: list[AimNode], wiki_model: str, run_id: str) -> Path:
        idx_path = self.cfg.wiki_dir / "index.md"
        lines = [
            "---",
            f"project: {self.cfg.project_name}",
            f"run_id: {run_id}",
            f"model: {wiki_model}",
            "---",
            f"# {self.cfg.project_name} — Research Wiki",
            "",
            "## Research Aims Map",
            "",
        ]
        for n in nodes:
            indent = "  " * max(0, n.level - 2)
            top_id = n.aim_id.split(".")[0]
            claims = self.broker.get_claims_for_aim(n.aim_id)
            t1 = sum(1 for c in claims if c.evidence_tier == EvidenceTier.TIER_1)
            lines.append(
                f"{indent}- **[{n.aim_id} — {n.title}](aims/{top_id}.md)** "
                f"({len(claims)} active claims, {t1} Tier-1 independently verified)"
            )
        lines.extend(
            [
                "",
                "## Governance & Review Files",
                "- [Research Aims (`aims.md`)](../aims.md)",
                "- [Epistemic Error Ledger (`errors.md`)](../errors.md)",
                "- [Artifact Curation Queue (`artifacts-review.md`)](artifacts-review.md)",
                "",
            ]
        )
        idx_path.write_text("\n".join(lines), encoding="utf-8")
        return idx_path

    def _write_artifacts_review_page(self) -> Path:
        art_path = self.cfg.wiki_dir / "artifacts-review.md"
        proposed = self.broker.list_artifacts(status="proposed")
        kept = self.broker.list_artifacts(status="kept")
        lines = [
            "# Artifact Curation Queue",
            "",
            "Check `[x] Keep` or `[x] Drop` below and run `aristotle feedback collect` (or `aristotle compile`) to apply.",
            "",
            "## Proposed Artifacts",
            "",
        ]
        if not proposed:
            lines.append("*No pending proposed artifacts.*")
        for a in proposed:
            aid_short = str(a["artifact_id"])[:12]
            lines.append(
                f"- [ ] Keep `{aid_short}` | [ ] Drop `{aid_short}` — **{a['filename']}** (`{a['kind']}`) — {a['reason']}"
            )
        lines.extend(["", "## Kept Artifacts", ""])
        if not kept:
            lines.append("*No kept artifacts yet.*")
        for a in kept:
            aid_short = str(a["artifact_id"])[:12]
            lines.append(f"- `{aid_short}` — **{a['filename']}** (`{a['kind']}`) → `{a['rel_path']}`")
        lines.append("")
        art_path.write_text("\n".join(lines), encoding="utf-8")
        return art_path


def compare_perspectives(
    cfg: WorkspaceConfig,
    broker: RepositoryBroker,
    aim_id: str,
    perspective_a: str,
    perspective_b: str,
) -> Path:
    """Compare verified claims and evidence tiers produced by two LLM perspectives on the same Aim."""
    claims_a = broker.get_claims_for_aim(aim_id, perspective=perspective_a)
    claims_b = broker.get_claims_for_aim(aim_id, perspective=perspective_b)

    srcs_a = {ev.source_id for c in claims_a for ev in c.evidence}
    srcs_b = {ev.source_id for c in claims_b for ev in c.evidence}
    shared_srcs = sorted(srcs_a & srcs_b)
    only_a = sorted(srcs_a - srcs_b)
    only_b = sorted(srcs_b - srcs_a)

    cfg.raw_compare_dir.mkdir(parents=True, exist_ok=True)
    out = cfg.raw_compare_dir / f"{aim_id}_{perspective_a}_vs_{perspective_b}.md"
    lines = [
        f"# Perspective Comparison — `{aim_id}` (`{perspective_a}` vs. `{perspective_b}`)",
        "",
        f"- **`{perspective_a}` active claims:** {len(claims_a)} (citing {len(srcs_a)} unique sources)",
        f"- **`{perspective_b}` active claims:** {len(claims_b)} (citing {len(srcs_b)} unique sources)",
        f"- **Shared sources cited by both perspectives:** {len(shared_srcs)} ({', '.join(shared_srcs) or 'none'})",
        f"- **Sources cited only by `{perspective_a}`:** {', '.join(only_a) or 'none'}",
        f"- **Sources cited only by `{perspective_b}`:** {', '.join(only_b) or 'none'}",
        "",
        f"## Claims from `{perspective_a}`",
        *[f"- {c.evidence_tier.badge} {c.statement}" for c in claims_a],
        "",
        f"## Claims from `{perspective_b}`",
        *[f"- {c.evidence_tier.badge} {c.statement}" for c in claims_b],
        "",
    ]
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
