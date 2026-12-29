---
name: aristotle
description: >-
  AI-native scientific co-scientist for multi-project research workspaces. Activate when the user
  wants to initialize an Aristotle research workspace, discover biomedical literature and sequences/structures
  from Research Aims (`aims.md`), run recursive Aim/Sub-Aim sub-agents, compile or update `/wiki` from `/raw`,
  query `kb.duckdb`, curate artifacts, or run a cross-model-family Internal_critic KB quality check.
---

# Aristotle Co-Scientist Skill

Aristotle maintains a structured, verifiable research workspace inside **any** project folder containing `aristotle.toml` and `aims.md`.

## Core Principles to Honor

1. **Workspace Isolation:** Each scientific project has its own directory (`aristotle.toml`, `aims.md`, `errors.md`, `raw/aims/`, `wiki/`, `artifacts/`, `kb.duckdb`). Never mix files between project workspaces.
2. **Recursive `/raw/aims/` vs. Researcher `/wiki/`:**
   - `raw/aims/<Aim>/<SubAim>/` holds `<slug>_summary.md`, `<slug>_history.md`, and `{specific_evidence}.md` cards managed by Aristotle sub-agents. Do **not** hand-edit `raw/` files.
   - `wiki/` holds the living synthesis (`wiki/index.md`, `wiki/aims/A1.md`, `wiki/artifacts-review.md`). Human edits to `wiki/` and `> [!feedback]` callouts are protected across recompiles.
3. **Evidence Quality, Independent Replication & Footnote Contract (`WIKI.md` §1–§2):** Always distinguish `[Tier 1: Independently Verified]` (verified claim-level replication by author/institution-disjoint primary studies on full text, or curated Swiss-Prot/high-res PDB — **never** citation counts alone or abstract-only claims) from `[Tier 2A: Single-Group Primary]`, `[Tier 2B: Unfollowed Primary]`, `[Tier 3: Preliminary / Unreviewed]` (reviews, preprints, computational models, Discussion hypotheses, and secondary citations), and `[Contested]`. Every factual claim across all `wiki/` pages (including parent roll-ups and custom thematic syntheses) must carry verified `[^ev_...]` footnotes resolving to `kb.duckdb`, never bare PMIDs alone, and every parameter in a claim statement must be entailed by its attached quote.
4. **Internal_critic Authorship Seam:** When running `aristotle critique`, Aristotle's `Internal_critic` diagnoses *where* and *why* an artifact fails (`[WRONG]`, `[UNSUPPORTED]`, `[UNDERSPECIFIED]`) on a **disjoint LLM family** without rewriting the summary. Confirm with the researcher before promoting traps to `errors.md`.

## Standard Workflows

### 1. Initialize a New Project Workspace
```bash
aristotle init <project-dir> --name "<Project Name>"
# Or import an existing aims file:
aristotle init <project-dir> --aims ./my_aims.md
```

### 2. Author or Refine `aims.md`
Use Markdown headings (`##` for Aims, `###` for Sub-Aims) with stable `{#A1}`, `{#A1.1}` IDs and optional scope directives:
```markdown
## Aim 1 — Mechanism of X {#A1}
Question: Which structural features govern X?
Organisms: Homo sapiens
Exclude: Plant homologs
Databases: pubmed, ncbi, europepmc, openalex, icite, uniprot, pdb
```

### 3. Run Scoped Sub-Agent Discovery & Roll-Up
```bash
# Run all leaf sub-aims under A1, roll up to A1, and compile wiki/:
aristotle run --workspace <project-dir> --aim A1 --profile gemini_neon

# Run with a specific runtime LLM perspective and compare:
aristotle run --workspace <project-dir> --aim A1.1 --model gemini/gemini-4-neon --perspective gemini
aristotle run --workspace <project-dir> --aim A1.1 --model openai/gpt-6.3-astra --perspective openai
aristotle run --workspace <project-dir> --aim A1.1 --model anthropic/claude-opus-5-6 --perspective claude
aristotle compare --workspace <project-dir> --aim A1.1 --perspectives gemini,openai
```

### 4. Run Internal_critic Cross-Model-Family KB QC
```bash
# Critique a compiled wiki page, a raw Aim summary, or aims.md itself:
aristotle critique run wiki/aims/A1.md --workspace <project-dir> --effort high

# Promote a researcher-confirmed blind spot into errors.md:
aristotle critique promote wiki/aims/A1.review-openai_gpt-6.3-astra.md --workspace <project-dir> \
  --note "Do not infer protease inhibition from serpin clade membership without cleavage/complex assay evidence."
```

### 5. Curate Artifacts, Collect Feedback & Query DuckDB
```bash
aristotle feedback add --workspace <project-dir> --aim A1.1 "Prioritize X-ray/cryo-EM structures <= 2.5 A"
aristotle feedback collect --workspace <project-dir>
aristotle artifact add ./paper.pdf --workspace <project-dir> --aim A1.1 --note "Key primary paper"
aristotle artifact list --workspace <project-dir>
aristotle sql "SELECT claim_id, evidence_tier, independent_replications, statement FROM claims" --workspace <project-dir>
aristotle lint --workspace <project-dir>
```
