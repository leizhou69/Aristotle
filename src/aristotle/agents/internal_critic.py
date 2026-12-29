"""Internal_critic: Automated cross-model-family KB epistemic QC critic for Aristotle."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from aristotle.config import WorkspaceConfig, infer_model_family
from aristotle.domain.models import CritiqueRecord, RunRecord
from aristotle.models.gateway import ModelGateway, create_gateway
from aristotle.store.repository import RepositoryBroker

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_EVIDENCE_LINK_RE = re.compile(
    r"([A-Za-z0-9._/-]+_evidence\.md|pmid_[A-Za-z0-9_.-]+\.md|uniprot_[A-Za-z0-9_.-]+\.md|pdb_[A-Za-z0-9_.-]+\.md|claim_[A-Za-z0-9_.-]+\.md)"
)


def _bundled_charter_path() -> Path:
    return Path(__file__).parent / "prompts" / "charter_internal_critic.md"


def load_internal_critic_charter(cfg: WorkspaceConfig) -> tuple[str, str]:
    """Load project-local `charter_internal_critic.md` (or legacy `charter_diogenes.md`) if present, else bundled charter."""
    for fname in ("charter_internal_critic.md", "charter_diogenes.md"):
        local_override = cfg.root / fname
        if local_override.is_file():
            return local_override.read_text(encoding="utf-8"), str(local_override.relative_to(cfg.root))
    bundled = _bundled_charter_path()
    return bundled.read_text(encoding="utf-8"), "builtin:charter_internal_critic.md"


def assert_outside_plumbing(path: Path, cfg: WorkspaceConfig) -> Path:
    """Enforce the mechanical insulation seam: Internal_critic never reads internal run logs, caches, or binary stores."""
    resolved = path.resolve()
    forbidden_roots = [
        (cfg.raw_runs_dir).resolve(),
        (cfg.artifacts_dir).resolve(),
        (cfg.state_dir).resolve(),
        (cfg.root / ".git").resolve(),
        (cfg.root / ".venv").resolve(),
    ]
    for froot in forbidden_roots:
        if resolved == froot or froot in resolved.parents:
            raise PermissionError(
                f"Insulation seam violation: refusing to expose internal plumbing path '{resolved}' to Internal_critic. "
                "Internal_critic critiques scientific artifacts (`aims.md`, `raw/aims/*_summary.md`, `wiki/*.md`), never run logs or state plumbing."
            )
    return resolved


def detect_author_models(artifact_text: str) -> list[str]:
    """Extract `models_used` or `model` from YAML frontmatter of an Aristotle summary or wiki page."""
    m = _FRONTMATTER_RE.match(artifact_text)
    if not m:
        return []
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except Exception:
        return []
    if not isinstance(meta, dict):
        return []
    models: list[str] = []
    mu = meta.get("models_used") or meta.get("models")
    if isinstance(mu, dict):
        models.extend(str(v) for v in mu.values() if v)
    elif isinstance(mu, list):
        models.extend(str(v) for v in mu if v)
    if meta.get("model"):
        models.append(str(meta["model"]))
    return sorted(set(models))


def select_disjoint_critic_model(
    requested_model: str | None,
    profile_critic_model: str | None = None,
    author_models: list[str] | None = None,
    fallback_models: list[str] | None = None,
    enforce_disjoint: bool = True,
    allow_same_family: bool = False,
    *,
    profile_diogenes_model: str | None = None,
) -> str:
    """Ensure Internal_critic runs on a different weight family from the models that authored the target artifact."""
    resolved_profile_model = profile_critic_model or profile_diogenes_model or "openai/gpt-6.3-astra"
    author_list = author_models or []
    fallbacks = fallback_models or []
    author_families = {infer_model_family(m) for m in author_list if m}

    if requested_model:
        req_fam = infer_model_family(requested_model)
        if enforce_disjoint and not allow_same_family and req_fam in author_families:
            raise ValueError(
                f"Cross-family critique rule: artifact was authored by {author_list} (family={sorted(author_families)}), "
                f"so Internal_critic refuses to run on '{requested_model}' (family='{req_fam}'). "
                "Choose a different model family or pass `--allow-same-family`."
            )
        return requested_model

    if not enforce_disjoint or allow_same_family or not author_families:
        return resolved_profile_model

    if infer_model_family(resolved_profile_model) not in author_families:
        return resolved_profile_model

    for cand in fallbacks:
        if infer_model_family(cand) not in author_families:
            return cand

    raise ValueError(
        f"Could not find a fallback Internal_critic model disjoint from author families {sorted(author_families)}. "
        "Pass `--model <provider/model>` explicitly."
    )


class InternalCritic:
    """Single-shot, cross-model-family internal KB QC critic with sidecar output and `errors.md` promotion."""

    def __init__(
        self,
        cfg: WorkspaceConfig,
        broker: RepositoryBroker,
        gateway: ModelGateway | None = None,
    ) -> None:
        self.cfg = cfg
        self.broker = broker
        self.gateway = gateway

    async def critique(
        self,
        target_path: Path,
        profile_name: str | None = None,
        requested_model: str | None = None,
        effort: str | None = None,
        extra_context_paths: list[Path] | None = None,
        allow_same_family: bool = False,
        out_path: Path | None = None,
    ) -> CritiqueRecord:
        checked_target = assert_outside_plumbing(target_path, self.cfg)
        if not checked_target.is_file():
            raise FileNotFoundError(f"Artifact to critique not found: {checked_target}")

        target_text = checked_target.read_text(encoding="utf-8")
        author_models = detect_author_models(target_text)
        profile = self.cfg.get_profile(profile_name)
        profile_critic = profile.model_for_role("Internal_critic")

        critic_model = select_disjoint_critic_model(
            requested_model=requested_model,
            profile_critic_model=profile_critic,
            author_models=author_models,
            fallback_models=self.cfg.internal_critic.fallback_models,
            enforce_disjoint=self.cfg.internal_critic.enforce_disjoint_family,
            allow_same_family=allow_same_family,
        )
        eff = effort or self.cfg.internal_critic.default_effort
        charter_text, charter_ref = load_internal_critic_charter(self.cfg)

        # Assemble reading-order context: aims.md -> WIKI.md -> errors.md -> cited evidence -> target
        parts: list[str] = []
        included_files: list[str] = []

        for ctx_file in (self.cfg.aims_path, self.cfg.wiki_conventions_path, self.cfg.errors_path):
            if ctx_file.is_file():
                assert_outside_plumbing(ctx_file, self.cfg)
                rel = str(ctx_file.relative_to(self.cfg.root))
                parts.append(f"# === {rel} ===\n\n{ctx_file.read_text(encoding='utf-8')}")
                included_files.append(rel)

        # Auto-include up to 8 cited `{specific_evidence}.md` files sitting alongside a summary
        for ev_name in dict.fromkeys(_EVIDENCE_LINK_RE.findall(target_text)):
            ev_cand = (checked_target.parent / ev_name).resolve()
            if not ev_cand.is_file():
                ev_cand = (self.cfg.root / ev_name).resolve()
            if ev_cand.is_file() and len(included_files) < 12:
                assert_outside_plumbing(ev_cand, self.cfg)
                rel_ev = str(ev_cand.relative_to(self.cfg.root))
                if rel_ev not in included_files:
                    parts.append(f"# === {rel_ev} ===\n\n{ev_cand.read_text(encoding='utf-8')}")
                    included_files.append(rel_ev)

        for extra in extra_context_paths or []:
            checked_extra = assert_outside_plumbing(extra, self.cfg)
            if checked_extra.is_file():
                rel_ex = str(checked_extra.relative_to(self.cfg.root))
                parts.append(f"# === {rel_ex} ===\n\n{checked_extra.read_text(encoding='utf-8')}")
                included_files.append(rel_ex)

        try:
            rel_target = str(checked_target.relative_to(self.cfg.root))
        except ValueError:
            rel_target = str(checked_target)

        parts.append(
            "# === THE ARTIFACT UNDER REVIEW ===\n"
            f"# {rel_target}\n"
            "# Everything above is project context. Review this artifact strictly as written.\n\n"
            f"{target_text}"
        )
        included_files.append(rel_target)

        parts.append(
            "---\n\n"
            f"Review `{rel_target}`, as written, against your charter.\n"
            "Say precisely where and why it fails (`[WRONG]`, `[UNSUPPORTED]`, or `[UNDERSPECIFIED]`). "
            "Do NOT propose replacement text or specify the fix — naming the fix makes you its co-author. "
            "If it is sound, output `VERDICT: SOUND` with a brief justification and stop."
        )
        user_prompt = "\n\n".join(parts)

        gw = self.gateway or create_gateway(critic_model)
        run_id = f"run_critic_{uuid.uuid4().hex[:10]}"
        run_rec = RunRecord(
            run_id=run_id,
            run_kind="critique",
            perspective=f"Internal_critic:{critic_model}",
            models_used={"Internal_critic": critic_model},
            status="running",
        )
        self.broker.upsert_run(run_rec)

        resp = await gw.complete_text(
            system=charter_text,
            user=user_prompt,
            model=critic_model,
            effort=eff,
            max_tokens=16384,
            api_base=profile.api_base if infer_model_family(critic_model) == infer_model_family(profile.model_for_role("*")) else None,
        )

        model_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", critic_model)
        review_file = out_path or checked_target.with_name(f"{checked_target.stem}.review-{model_slug}.md")
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        verdict = "sound" if "VERDICT: SOUND" in resp.text.upper() else "objections_raised"

        header = (
            f"# Internal_critic Review — `{rel_target}`\n\n"
            f"- **Critic role:** `Aristotle Internal_critic` (automated internal KB QC only)\n"
            f"- **Critic model:** `{resp.model}` (effort: `{eff}`)\n"
            f"- **Author models on artifact:** `{author_models or ['unspecified']}`\n"
            f"- **Timestamp:** `{stamp}`\n"
            f"- **Verdict:** `{verdict}`\n\n"
            "> Sidecar critique generated by Aristotle's `Internal_critic`. The reviewed file was not modified in place. "
            "Use `aristotle critique promote <review-file> --note \"...\"` to record confirmed traps in `errors.md`.\n\n"
            "---\n\n"
        )
        review_file.write_text(header + resp.text.strip() + "\n", encoding="utf-8")

        meta: dict[str, Any] = {
            "critique_run_id": run_id,
            "critic_role": "Internal_critic",
            "artifact": rel_target,
            "author_models": author_models,
            "requested_critic_model": critic_model,
            "resolved_critic_model": resp.model,
            "effort": eff,
            "verdict": verdict,
            "charter": charter_ref,
            "context_files": included_files,
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "latency_s": resp.latency_s,
            "timestamp": stamp,
        }
        meta_path = review_file.with_suffix(".run_meta.json")
        meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        run_rec.status = "completed"
        run_rec.ended_at = datetime.now(UTC)
        run_rec.metrics = {
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "verdict": verdict,
        }
        self.broker.upsert_run(run_rec)

        try:
            rel_review = str(review_file.relative_to(self.cfg.root))
        except ValueError:
            rel_review = str(review_file)

        crit_rec = CritiqueRecord(
            critique_id=f"crit_{uuid.uuid4().hex[:10]}",
            run_id=run_id,
            target_path=rel_target,
            author_models=author_models,
            critic_model=resp.model,
            effort=eff,
            verdict=verdict,
            review_path=rel_review,
        )
        self.broker.record_critique(crit_rec)
        return crit_rec


def promote_to_errors_ledger(
    cfg: WorkspaceConfig,
    broker: RepositoryBroker,
    review_path: Path,
    summary_note: str,
) -> Path:
    """Append a researcher-confirmed epistemic error from an Internal_critic review into `<workspace>/errors.md`."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    try:
        rel_rev = str(review_path.resolve().relative_to(cfg.root))
    except ValueError:
        rel_rev = str(review_path)

    entry = (
        f"\n## [{stamp}] Confirmed Critique Finding (`{rel_rev}`)\n"
        f"- **Source review:** `{rel_rev}`\n"
        f"- **Standing rule / trap to avoid:** {summary_note.strip()}\n"
    )
    if not cfg.errors_path.exists():
        cfg.errors_path.write_text("# Internal KB Search-Trap & Error Ledger (`errors.md`)\n", encoding="utf-8")
    with cfg.errors_path.open("a", encoding="utf-8") as fh:
        fh.write(entry)

    with broker._writer_conn() as conn:
        conn.execute(
            "UPDATE critiques SET promoted_to_errors = TRUE WHERE review_path = ?",
            [rel_rev],
        )
    broker.export_state_jsonl()
    return cfg.errors_path
