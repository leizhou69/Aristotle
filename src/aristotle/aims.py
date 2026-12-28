"""Parser, ID normalizer, folder slug builder, and structured differ for `aims.md`."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from aristotle.domain.models import AimDiffItem, AimDiffType, AimNode, AimScopeHints

_HEADING_RE = re.compile(r"^(#{2,6})\s+(.+?)(?:\s*\{#([A-Za-z0-9._-]+)\})?\s*$")
_AIM_PREFIX_RE = re.compile(
    r"^(?:Aim|Sub-?Aim)\s+[0-9A-Za-z._-]+\s*(?:[—–:\-]\s*)?",
    re.IGNORECASE,
)
_DIRECTIVE_RE = re.compile(
    r"^(Question|Organisms?|Include|Exclude|Databases?)\s*:\s*(.+)$",
    re.IGNORECASE,
)


def _slugify(aim_id: str, title: str, max_words: int = 5) -> str:
    clean_title = _AIM_PREFIX_RE.sub("", title).strip()
    words = re.findall(r"[a-z0-9]+", clean_title.lower())[:max_words]
    suffix = "_".join(words) if words else "aim"
    return f"{aim_id}_{suffix}"


def _split_csv(raw: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,;]", raw) if item.strip()]


def _compute_hashes(node: AimNode) -> tuple[str, str]:
    scope_payload = json.dumps(
        {
            "question": node.question.strip().lower(),
            "organisms": sorted(s.lower() for s in node.scope_hints.organisms),
            "include": sorted(s.lower() for s in node.scope_hints.include),
            "exclude": sorted(s.lower() for s in node.scope_hints.exclude),
            "databases": sorted(s.lower() for s in node.scope_hints.databases),
        },
        sort_keys=True,
    )
    scope_hash = hashlib.sha256(scope_payload.encode("utf-8")).hexdigest()[:16]
    full_payload = json.dumps(
        {
            "title": node.title.strip(),
            "body": node.body.strip(),
            "scope_hash": scope_hash,
            "parent_id": node.parent_id,
        },
        sort_keys=True,
    )
    rev_hash = hashlib.sha256(full_payload.encode("utf-8")).hexdigest()[:16]
    return rev_hash, scope_hash


def parse_aims_markdown(
    text: str,
) -> tuple[list[AimNode], dict[str, AimNode], str]:
    """Parse `aims.md` into an ordered AimNode list, ID lookup dict, and normalized Markdown with `{#ID}` tags."""
    lines = text.splitlines()
    nodes: list[AimNode] = []
    node_map: dict[str, AimNode] = {}
    stack: list[tuple[int, str]] = []
    counters: dict[str | None, int] = {}
    rewritten_lines: list[str] = []

    current_node: AimNode | None = None
    body_lines: list[str] = []

    def _finalize_current() -> None:
        nonlocal current_node, body_lines
        if current_node is None:
            return
        free_lines: list[str] = []
        hints = AimScopeHints()
        question = ""
        for raw_line in body_lines:
            m = _DIRECTIVE_RE.match(raw_line.strip())
            if m:
                key = m.group(1).lower()
                val = m.group(2).strip()
                if key == "question":
                    question = val
                elif key.startswith("organism"):
                    hints.organisms.extend(_split_csv(val))
                elif key == "include":
                    hints.include.extend(_split_csv(val))
                elif key == "exclude":
                    hints.exclude.extend(_split_csv(val))
                elif key.startswith("database"):
                    hints.databases.extend([d.lower() for d in _split_csv(val)])
            else:
                free_lines.append(raw_line)
        current_node.question = question
        current_node.scope_hints = hints
        current_node.body = "\n".join(free_lines).strip()
        rev_hash, scope_hash = _compute_hashes(current_node)
        current_node.revision_hash = rev_hash
        current_node.scope_hash = scope_hash
        body_lines = []

    for line in lines:
        m = _HEADING_RE.match(line)
        if m:
            _finalize_current()
            hashes, raw_title, explicit_id = m.group(1), m.group(2).strip(), m.group(3)
            level = len(hashes)

            while stack and stack[-1][0] >= level:
                stack.pop()
            parent_id = stack[-1][1] if stack else None

            counters[parent_id] = counters.get(parent_id, 0) + 1
            idx = counters[parent_id]
            if explicit_id:
                aim_id = explicit_id
            else:
                aim_id = f"A{idx}" if parent_id is None else f"{parent_id}.{idx}"
                while aim_id in node_map:
                    idx += 1
                    aim_id = f"A{idx}" if parent_id is None else f"{parent_id}.{idx}"

            slug = _slugify(aim_id, raw_title)
            node = AimNode(
                aim_id=aim_id,
                parent_id=parent_id,
                level=level,
                slug=slug,
                title=raw_title,
            )
            nodes.append(node)
            node_map[aim_id] = node
            if parent_id and parent_id in node_map:
                node_map[parent_id].children.append(aim_id)
            stack.append((level, aim_id))
            current_node = node
            rewritten_lines.append(f"{hashes} {raw_title} {{#{aim_id}}}")
        else:
            if current_node is not None:
                body_lines.append(line)
            rewritten_lines.append(line)

    _finalize_current()
    normalized_md = "\n".join(rewritten_lines) + ("\n" if text.endswith("\n") else "")
    return nodes, node_map, normalized_md


def load_aims_file(path: Path, write_missing_ids: bool = True) -> tuple[list[AimNode], dict[str, AimNode]]:
    raw = path.read_text(encoding="utf-8")
    nodes, node_map, normalized = parse_aims_markdown(raw)
    if write_missing_ids and normalized != raw:
        path.write_text(normalized, encoding="utf-8")
    return nodes, node_map


def diff_aim_trees(
    old_map: dict[str, AimNode],
    new_map: dict[str, AimNode],
) -> list[AimDiffItem]:
    """Classify structured differences between a previous aim map and the current `aims.md`."""
    diffs: list[AimDiffItem] = []
    all_ids = list(dict.fromkeys([*old_map.keys(), *new_map.keys()]))

    for aim_id in all_ids:
        old = old_map.get(aim_id)
        new = new_map.get(aim_id)
        if old is None and new is not None:
            diffs.append(
                AimDiffItem(
                    aim_id=aim_id,
                    diff_type=AimDiffType.NEW_AIM,
                    new_hash=new.revision_hash,
                    summary=f"Added aim '{new.title}'",
                )
            )
        elif old is not None and new is None:
            diffs.append(
                AimDiffItem(
                    aim_id=aim_id,
                    diff_type=AimDiffType.RETIRED_AIM,
                    old_hash=old.revision_hash,
                    summary=f"Retired aim '{old.title}'",
                )
            )
        elif old is not None and new is not None:
            if old.revision_hash == new.revision_hash:
                diffs.append(
                    AimDiffItem(
                        aim_id=aim_id,
                        diff_type=AimDiffType.UNCHANGED,
                        old_hash=old.revision_hash,
                        new_hash=new.revision_hash,
                        summary="Unchanged",
                    )
                )
            elif old.scope_hash == new.scope_hash and old.body.strip() == new.body.strip():
                diffs.append(
                    AimDiffItem(
                        aim_id=aim_id,
                        diff_type=AimDiffType.WORDING_ONLY,
                        old_hash=old.revision_hash,
                        new_hash=new.revision_hash,
                        summary="Heading wording updated without scope change",
                    )
                )
            else:
                old_excl = {x.lower() for x in old.scope_hints.exclude}
                new_excl = {x.lower() for x in new.scope_hints.exclude}
                old_org = {x.lower() for x in old.scope_hints.organisms}
                new_org = {x.lower() for x in new.scope_hints.organisms}
                narrowed = (new_excl > old_excl) or (bool(old_org) and bool(new_org) and new_org < old_org)
                dtype = AimDiffType.SCOPE_NARROWED if narrowed else AimDiffType.SCOPE_EXPANDED
                diffs.append(
                    AimDiffItem(
                        aim_id=aim_id,
                        diff_type=dtype,
                        old_hash=old.revision_hash,
                        new_hash=new.revision_hash,
                        summary="Scope/question/body updated",
                    )
                )
    return diffs


def ensure_aim_folder_tree(raw_aims_dir: Path, nodes: list[AimNode], node_map: dict[str, AimNode]) -> dict[str, Path]:
    """Materialize recursive `raw/aims/<Aim>/<SubAim>/` directories and initialize key files if absent."""
    folder_paths: dict[str, Path] = {}
    for node in nodes:
        rel_parts = node.rel_folder_parts(node_map)
        folder = raw_aims_dir.joinpath(*rel_parts)
        folder.mkdir(parents=True, exist_ok=True)
        folder_paths[node.aim_id] = folder

        summary_file = folder / f"{node.slug}_summary.md"
        history_file = folder / f"{node.slug}_history.md"
        if not summary_file.exists():
            summary_file.write_text(
                f"---\naim_id: {node.aim_id}\nslug: {node.slug}\nstatus: initialized\n---\n"
                f"# {node.aim_id} — {node.title}\n\n"
                f"{('_Question:_ ' + node.question + chr(10) + chr(10)) if node.question else ''}"
                "*No discovery runs recorded yet. Run `aristotle run --aim "
                f"{node.aim_id}` to populate.*\n",
                encoding="utf-8",
            )
        if not history_file.exists():
            history_file.write_text(
                f"# History — {node.aim_id} ({node.title})\n\n"
                "- Initialized folder structure from `aims.md`.\n",
                encoding="utf-8",
            )
    return folder_paths


def _is_stub_only_aim_dir(dir_path: Path) -> bool:
    """Return True iff `dir_path` contains only empty/initialized pre-revision stub files."""
    for p in dir_path.rglob("*"):
        if p.is_dir():
            continue
        name = p.name
        if name.endswith("_evidence.md"):
            return False
        if name.endswith("_summary.md"):
            txt = p.read_text(encoding="utf-8", errors="replace")
            if "status: initialized" not in txt and "No discovery runs recorded yet" not in txt:
                return False
        elif name.endswith("_history.md"):
            txt = p.read_text(encoding="utf-8", errors="replace")
            if "## [" in txt:
                return False
        else:
            return False
    return True


def find_orphaned_aim_dirs(raw_aims_dir: Path, folder_paths: dict[str, Path]) -> list[Path]:
    """Identify directories under `raw/aims/` that no longer correspond to any active Aim in `aims.md`."""
    if not raw_aims_dir.is_dir():
        return []
    root_resolved = raw_aims_dir.resolve()
    expected: set[Path] = {root_resolved}
    for fpath in folder_paths.values():
        cur = fpath.resolve()
        while True:
            expected.add(cur)
            if cur == root_resolved or cur.parent == cur:
                break
            cur = cur.parent

    orphans: list[Path] = []

    def _walk(cur_dir: Path) -> None:
        for child in sorted(cur_dir.iterdir()):
            if not child.is_dir():
                continue
            if child.name.startswith("_"):
                continue
            if child.resolve() not in expected:
                orphans.append(child)
            else:
                _walk(child)

    _walk(raw_aims_dir)
    return orphans


def prune_orphaned_aim_dirs(
    raw_aims_dir: Path,
    folder_paths: dict[str, Path],
    archive_dir: Path | None = None,
) -> dict[str, list[str]]:
    """Prune empty pre-revision stub directories and archive any populated orphaned Aim directories."""
    pruned: list[str] = []
    archived: list[str] = []
    orphans = find_orphaned_aim_dirs(raw_aims_dir, folder_paths)
    if not orphans:
        return {"pruned": pruned, "archived": archived}

    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    arch_root = archive_dir or (raw_aims_dir.parent / "archived_aims")

    for orphan in orphans:
        rel_str = str(orphan.relative_to(raw_aims_dir))
        if _is_stub_only_aim_dir(orphan):
            shutil.rmtree(orphan)
            pruned.append(rel_str)
        else:
            arch_root.mkdir(parents=True, exist_ok=True)
            safe_rel = rel_str.replace("/", "__")
            dest = arch_root / f"{stamp}_{safe_rel}"
            shutil.move(str(orphan), str(dest))
            archived.append(rel_str)

    return {"pruned": pruned, "archived": archived}


def postorder_aim_ids(
    root_aim_id: str | None,
    nodes: list[AimNode],
    node_map: dict[str, AimNode],
) -> tuple[list[str], list[str]]:
    """Return `(leaf_ids, parent_rollup_ids_bottom_up)` for the whole tree or a scoped subtree."""
    visited_leaves: list[str] = []
    visited_parents: list[str] = []

    def _visit(aid: str) -> None:
        node = node_map[aid]
        if not node.children:
            visited_leaves.append(aid)
        else:
            for cid in node.children:
                if cid in node_map:
                    _visit(cid)
            visited_parents.append(aid)

    if root_aim_id:
        if root_aim_id not in node_map:
            raise KeyError(f"Unknown aim_id '{root_aim_id}'. Available: {', '.join(node_map)}")
        _visit(root_aim_id)
    else:
        for n in nodes:
            if n.parent_id is None:
                _visit(n.aim_id)

    return visited_leaves, visited_parents
