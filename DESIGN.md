# Aristotle — Unified Architecture & Implementation Design (v0.3)

*An AI-native, multi-project co-scientist that dispatches independent sub-agents across hierarchical Research Aims, discovers knowledge across biomedical literature and structural/sequence databases, weighs evidence by citation impact and independent-group replication, curates artifacts in a local DuckDB, supports runtime LLM switching, and maintains both a recursive `/raw` Aim tree and a researcher-steered `/wiki`.*

| Metadata | Value |
|---|---|
| **Status** | Unified Design v0.4 (reconciles `Aristotle.md`, `Dev Notes.md`, Design A, Design O, and `Diogenes` critic) |
| **Date** | 2026-12-04 |
| **Packaging** | Hybrid: Standalone Python >= 3.11 package (`aristotle` CLI + Python API) + MCP server (`aristotle-mcp`) + Global Agent Skill (`SKILL.md` for Antigravity / Claude Code) |
| **Built-in Stack** | Biomedical-first: PubMed, NCBI (Gene/Protein/Nucleotide), Europe PMC, OpenAlex + NIH iCite, UniProt, RCSB PDB, Local File Importer, Generic MCP Client |
| **License** | MIT |

---

## 1. Requirements Traceability (All 8 Core Features)

| Feature (`Aristotle.md` & `Dev Notes.md`) | Unified Architectural Mechanism | Section |
|---|---|---|
| **1. Multi-project reusability** | Installable `aristotle` tool + global `SKILL.md` / `aristotle-mcp`; `aristotle init <dir>` creates isolated per-project workspaces anywhere on disk, optionally backed by a shared content-addressed download cache. | §2, §10 |
| **2. Automatic knowledge discovery** | Versioned `aims.md` hierarchy drives per-aim query planning across PubMed, Europe PMC, OpenAlex/iCite, UniProt, and PDB with deduplication and pagination watermarks. | §4, §6 |
| **3. Verifiable summaries organized by Aims** | Recursive `raw/aims/<Aim>/<SubAim>/` tree containing `<slug>_summary.md`, `<slug>_history.md`, and `{specific_evidence}.md`. Every claim requires a mechanically verified quote/locator in DuckDB. | §3, §6 |
| **4. Local DuckDB for important artifacts** | `kb.duckdb` catalogs sources, claims, sequences, structures, quality metrics, and content-addressed files (`artifacts/sha256/...`) via a propose → keep/drop workflow with the researcher. | §5, §8 |
| **5. Open LLM connection at runtime** | Provider-neutral `ModelGateway` (backed by LiteLLM + Pydantic JSON-schema enforcement & bounded repair) binds models per role or per sub-agent at runtime (`--profile`, `--model`, `--perspective`). | §9 |
| **6. Reiterative process with human input** | Scoped runs (`--aim A1.2`) start from bounded context packets built from `<slug>_summary.md`, `aims.md` diffs, and researcher feedback without treating old prose as primary evidence. | §6, §11 |
| **7. Independent sub-agents per Aim/Sub-Aim + bottom-up roll-up** | Coordinator spawns isolated async `AimSubAgent` workers per leaf Sub-Aim; updates trigger parent Roll-Up Agents that synthesize child `*_summary.md` + `*_history.md` and read child `{evidence}.md` only on demand. | §6 |
| **8. Wiki-style persistence (`/raw` → `/wiki`)** | `raw/` holds agent-maintained recursive Aim discovery folders, run manifests, and comparisons; `wiki/` holds compiled synthesis pages (`wiki/aims/`, `wiki/entities/`) with protected human edits and `> [!feedback]` callouts. | §3, §11 |
| **9. Discern quality of information** | Multi-dimensional `EvidenceQuality` engine combining publication status, retraction screening, NIH iCite RCR / OpenAlex citation velocity, and **author/institution-disjoint independent replication** scoring. | §7 |
| **10. Independent epistemic critique (`Diogenes`)** | Cross-model-family critic agent (`charter_diogenes.md`) enforcing a strict authorship seam (diagnoses *where/why* an artifact fails without proposing fixes), mechanical insulation from run logs, sidecar reviews, and a standing `errors.md` ledger. | §7.3, §9.3 |

---

## 2. Multi-Project Architecture (Core Engine vs. Project Workspaces)

Aristotle separates **the agent software** (installed once) from **research project workspaces** (one directory per scientific project, located anywhere—e.g., Dropbox, local SSD, HPC scratch, or inside an Obsidian vault).

```mermaid
flowchart TB
    subgraph Core["Aristotle Core (Installed Once)"]
        CLI["aristotle CLI & Python API"]
        MCP["aristotle-mcp Server"]
        Skill["Global SKILL.md\n(Antigravity & Claude Code)"]
        Coord["Coordinator & Sub-Agent Pool"]
        Diog["Diogenes Epistemic Critic\n(Cross-Model-Family)"]
        Gateway["ModelGateway (LiteLLM / Local vLLM)"]
        Conn["Biomedical Connectors\nPubMed · NCBI · EuropePMC · OpenAlex · iCite · UniProt · PDB"]
        Cache["Optional Shared Blob Cache\n~/.cache/aristotle/sha256/"]
    end

    subgraph ProjA["Project Workspace A (e.g. ~/Projects/Serpin-RCL/)"]
        AimsA["aims.md + errors.md + aristotle.toml"]
        RawA["raw/aims/<Aim>/<SubAim>/"]
        WikiA["wiki/"]
        DBA["kb.duckdb + artifacts/"]
    end

    subgraph ProjB["Project Workspace B (e.g. ~/Projects/Repeat-Expansion/)"]
        AimsB["aims.md + errors.md + aristotle.toml"]
        RawB["raw/aims/<Aim>/<SubAim>/"]
        WikiB["wiki/"]
        DBB["kb.duckdb + artifacts/"]
    end

    Skill --> CLI
    MCP --> Coord
    CLI --> Coord
    CLI --> Diog
    Coord --> Gateway
    Diog --> Gateway
    Coord --> Conn
    Conn <--> Cache
    Coord <--> ProjA
    Coord <--> ProjB
```

### How Different Projects Use Aristotle
1. **Terminal / CLI mode (Standalone):**
   ```bash
   cd ~/Projects/MyNewTopic
   aristotle init . --aims ./aims.md
   aristotle run --aim A1 --profile claude-sonnet
   ```
2. **Host-Agent mode (Antigravity / Claude Code / Cursor):**
   Running `aristotle install-skill` installs a lightweight global skill (`~/.gemini/config/skills/aristotle/SKILL.md` and `~/.claude/skills/aristotle/SKILL.md`) plus optional MCP registration (`aristotle-mcp`). When you open *any* project folder in Antigravity and say *"Ask Aristotle to investigate Aim 2.1 using Gemini and compare with OpenAI"*, the host agent automatically invokes Aristotle against that project's workspace.
3. **Cross-Project Efficiency without Cross-Contamination:**
   Each project workspace owns its own `kb.duckdb`, `aims.md`, `raw/`, `wiki/`, and `artifacts/` links—so projects are 100% portable and self-contained. An optional machine-local read-through cache (`~/.cache/aristotle/`) avoids re-downloading identical open-access PDFs, PDB structures, or OpenAlex citation graphs across projects (copied or hardlinked into the project's `artifacts/` with SHA-256 verification).

---

## 3. Project Workspace Layout & Recursive Folder Contract

Unifying `Aristotle.md` (`/raw` + `/wiki`) with `Dev Notes.md` (recursive `Aim -> SubAim` folders with `_summary.md`, `_history.md`, and `{specific_evidence}.md`):

```text
<project-workspace>/
├── aristotle.toml                          # Project config: default model profiles, connector caps, quality weights
├── aims.md                                 # Human-authored Research Aims hierarchy with stable {#A1}, {#A1.1} IDs
├── errors.md                               # Standing epistemic & inherited-bias error ledger (owned by Diogenes + researcher)
├── WIKI.md                                 # Wiki editorial & formatting conventions (shipped with sensible defaults)
│
├── raw/                                    # Agent-managed evidence & discovery layer (human reads, never hand-edits)
│   ├── aims/                               # Recursive tree mirroring Aims -> Sub-Aims
│   │   ├── A1_serpin_rcl_diversity/
│   │   │   ├── A1_serpin_rcl_diversity_summary.md      # Concise Aim-level roll-up summary (verifiable footnotes)
│   │   │   ├── A1_serpin_rcl_diversity_history.md      # Append-only log: runs, query diffs, roll-ups, superseded claims
│   │   │   ├── pmid_11058159_serpin_phylogeny.md       # {specific_evidence}.md relevant to A1 broadly
│   │   │   └── A1.1_non_inhibitory_serpins/
│   │   │       ├── A1.1_non_inhibitory_serpins_summary.md
│   │   │       ├── A1.1_non_inhibitory_serpins_history.md
│   │   │       ├── pmid_14525980_ovalbumin_rcl.md      # {specific_evidence}.md specific to A1.1
│   │   │       └── uniprot_P01012_ovalbumin_seq.md
│   │   └── A2_loop_insertion_kinetics/
│   │       ├── A2_loop_insertion_kinetics_summary.md
│   │       └── A2_loop_insertion_kinetics_history.md
│   ├── runs/<run_id>/manifest.json         # Frozen run snapshot (hashes of all raw files, queries, models, costs)
│   └── compare/<comp_id>.md                # Multi-LLM perspective comparison reports
│
├── wiki/                                   # Researcher-steered living synthesis (Obsidian-friendly)
│   ├── index.md                            # Executive project overview & Aim map
│   ├── aims/                               # Polished synthesis pages compiled from raw/aims/ + researcher feedback
│   │   ├── A1.md
│   │   └── A2.md
│   ├── entities/                           # Emergent pages for key proteins, loci, structures, or assays
│   ├── open-questions.md                   # Active unknowns, conflicting literature, proposed experiments
│   └── artifacts-review.md                 # Checkbox queue of proposed PDFs / FASTAs / PDBs to keep or drop
│
├── artifacts/                              # Content-addressed binary & text store (gitignored; backed up separately)
│   └── sha256/ab/cd/<sha256>.<ext>         # PDFs, XML full texts, FASTA, PDB/mmCIF, tables
│
├── state/                                  # Git-trackable JSONL exports for deterministic DuckDB rebuild
│   ├── sources.jsonl
│   ├── claims_evidence.jsonl
│   ├── quality_scores.jsonl
│   └── feedback.jsonl
│
└── kb.duckdb                               # Local analytical & provenance database (rebuildable via `aristotle rebuild`)
```

### Rules of the Recursive `raw/aims/` Tree
1. **Two Key Files per Folder:** Every `<slug>/` directory (where `<slug>` starts with the stable Aim ID, e.g., `A1.1_non_inhibitory_serpins`) maintains:
   - `<slug>_summary.md`: Current concise, verified discovery summary for this Aim/Sub-Aim, structured into *Established Findings (Tier 1)*, *Single-Group / Emerging Findings (Tier 2–3)*, *Contradictions*, *Key Artifacts*, and *Open Questions*.
   - `<slug>_history.md`: Chronological, append-only ledger recording each sub-agent run, search queries executed, newly added/retired `{specific_evidence}.md` files, model perspective used, and why key conclusions changed.
2. **Scoped Evidence Files (`{specific_evidence}.md`):** Structured Markdown cards (YAML frontmatter with `source_id`, `evidence_ids`, `quality_tier`, `citation_count`, `independent_replications` + exact verified quotes and extracted structured observations) stored directly inside the Sub-Aim folder where they matter. If one paper informs two Sub-Aims, `kb.duckdb` stores the `source` once while each Sub-Aim folder holds only the Aim-scoped `{specific_evidence}.md` extraction relevant to that Sub-Aim.
3. **Dynamic Sub-Aim Spawning:** During discovery, if a Sub-Aim accumulates dense, distinct clusters of evidence, the Sub-Aim agent can propose splitting out a child subfolder (e.g., `A1.1.1_avian_ovalbumin_clade/`). In interactive/default mode, Aristotle records the proposal for approval (or auto-creates up to `max_auto_depth` if enabled in `aristotle.toml`).

---

## 4. `aims.md` Specification & Diffing

Researchers author plain Markdown with stable heading IDs and optional lightweight directive lines:

```markdown
# Project: Serpin Reactive Center Loop (RCL) Evolution

## Aim 1 — Map RCL sequence diversity across serpin clades {#A1}
Question: How do RCL sequence motifs diverge between inhibitory and non-inhibitory serpins?
Organisms: Vertebrata, Arthropoda
Exclude: Plant serpins, viral serpins
Databases: pubmed, europepmc, uniprot, pdb

### Aim 1.1 — Non-inhibitory hormone-transport and storage serpins {#A1.1}
Focus on corticosteroid-binding globulin (SERPINA6), thyroxine-binding globulin (SERPINA7), and ovalbumin.
```

When `aims.md` is edited, Aristotle parses the tree, assigns `{#ID}` tags to any untagged headings, records a new `aim_revision` in DuckDB, and classifies each node diff (`unchanged`, `wording_only`, `scope_expanded`, `scope_narrowed`, `new_aim`, `retired_aim`) so only affected Sub-Aims are re-run.

---

## 5. Independent Sub-Agents & Bottom-Up Roll-Up Engine

```mermaid
sequenceDiagram
    participant R as Researcher / CLI
    participant C as Coordinator & DB Broker
    participant SA1 as Sub-Agent (A1.1)
    participant SA2 as Sub-Agent (A1.2)
    participant PA as Parent Roll-Up Agent (A1)
    participant W as Wiki Compiler

    R->>C: aristotle run --aim A1
    C->>C: Parse aims.md diff + load feedback + acquire .aristotle.lock
    par Independent Leaf Sub-Agents (Isolated Contexts)
        C->>SA1: Dispatch ContextPacket(A1.1)
        SA1->>SA1: Plan -> Search Connectors -> Screen -> Extract -> Score Quality
        SA1->>C: Submit Verified ChangeSet (sources, evidence, quality)
        C->>C: Validate quotes & commit to kb.duckdb + write A1.1_{evidence,history,summary}.md
    and
        C->>SA2: Dispatch ContextPacket(A1.2)
        SA2->>SA2: Plan -> Search Connectors -> Screen -> Extract -> Score Quality
        SA2->>C: Submit Verified ChangeSet
        C->>C: Validate quotes & commit to kb.duckdb + write A1.2_{evidence,history,summary}.md
    end
    C->>PA: Trigger Parent Roll-Up (A1) with [A1.1_summary, A1.2_summary, recent history diffs]
    PA-->>C: Optional tool call: read_child_evidence("A1.1/pmid_14525980...") if conflict/detail needed
    PA->>C: Submit Roll-Up Summary & History entry for A1
    C->>W: Compile affected wiki/aims/A1.md (honoring human edits & callouts)
```

### Sub-Agent Isolation & Coordination Rules
1. **One Sub-Agent per Aim/Sub-Aim:** Each `AimSubAgent` runs in its own clean context window containing only:
   - Its target Aim/Sub-Aim specification and a 1-paragraph parent Aim context header;
   - Its existing `<slug>_summary.md` and the tail of `<slug>_history.md`;
   - Unconsumed researcher feedback targeting that Aim;
   - Connector watermarks (so it doesn't repeat identical exhausted queries).
2. **Post-Order (Bottom-Up) Execution:**
   - Leaf Sub-Aims run concurrently (bounded by `max_concurrent_subagents`, default `4`).
   - Once any child folder's `<child>_summary.md` changes, its parent Aim folder is marked `dirty` and scheduled for a **Roll-Up Agent** pass.
3. **Selective Evidence Escalation during Roll-Up (`Dev Notes.md` rule):**
   - By default, the Parent Roll-Up Agent receives **only** its children's `<child>_summary.md`, recent delta entries from `<child>_history.md`, and any direct `{specific_evidence}.md` inside the parent folder itself.
   - It is given a bounded read tool `inspect_evidence(aim_id, evidence_file_or_id)` which it invokes **only** when two Sub-Aims report conflicting claims, when an unexpected cross-sub-aim synthesis requires checking exact experimental conditions, or when verifying a high-stakes claim.
4. **Single-Writer Repository Broker:**
   - Sub-agents never open writable DuckDB connections directly. They return typed `DiscoverySubmission` objects to the Coordinator's `RepositoryBroker`, which performs deterministic quote verification, deduplicates sources/artifacts, writes DuckDB rows inside a transaction, and atomically writes the Markdown files.

---

## 6. Biomedical-First Connector Suite

Built out of the box in `src/aristotle/connectors/`, implementing a unified async `SourceConnector` protocol with rate limiting, exponential backoff, API-key support (`NCBI_API_KEY`, `OPENALEX_MAILTO`), and raw response caching:

| Connector | Role in Aristotle | Key Retrieved Fields |
|---|---|---|
| **PubMed (NCBI E-utilities)** | Primary biomedical literature discovery (`esearch`, `esummary`, `efetch`) | PMID, DOI, PMCID, title, abstract, MeSH terms, publication types (e.g., *Clinical Trial*, *Review*, *Retracted Publication*), authors, affiliations |
| **NCBI Sequence & Gene (`nuccore`, `protein`, `gene`, `taxonomy`)** | RefSeq/GenBank nucleotide & protein records, gene summaries, orthologs, and TaxID resolution | RefSeq/GenBank accession + version, CDS/UTR features, gene symbol/ID, genomic locus, TaxID, FASTA |
| **Europe PMC** | Open-access full-text XML retrieval, preprint-to-peer-reviewed linking, citation contexts | JATS XML sections/paragraphs, figure/table captions, bioRxiv/medRxiv ↔ journal version links, citing sentences |
| **OpenAlex + NIH iCite** | Citation metrics, author/institution graphs, independent replication analysis | `cited_by_count`, NIH `relative_citation_ratio` (RCR), `nih_percentile`, citing work IDs, author ORCIDs, institution ROR IDs, `is_retracted` |
| **UniProt REST** | Curated protein knowledge & sequences | Accession + entry version, Swiss-Prot (reviewed) vs TrEMBL, organism/TaxID, FASTA sequence, domain/feature coordinates (e.g., active sites, RCL) |
| **RCSB PDB** | Experimental 3D structures & quality metadata | PDB ID, experimental method (X-ray, cryo-EM, NMR), resolution (Å), R-free, bound ligands, polymer entity ↔ UniProt mapping, mmCIF/PDB files |
| **Local File Importer** | Researcher-supplied PDFs, FASTA, TSV/CSV, AlphaFold models, notes | SHA-256 checksum, extracted PDF text (`pypdf`/`pdfminer.six` by default; optional `docling`/`pymupdf`), parsed sequences |
| **Generic MCP Client** | Zero-code extensibility to external tool servers (e.g., BioMCP, ClinicalTrials, ChEMBL) | Normalized `SourceRecord` + preserved raw JSON tool payload |

---

## 7. Discerning Information Quality & Independent Verification

To fulfill `Aristotle.md` Feature 8 (*"Experimental findings that have been independently verified by different group(s) should carry more weight than findings that were never followed up. One reference value is how many times the paper reporting the original finding was cited"*), Aristotle separates **mechanical quote verification** from **scientific evidence weight**.

### 7.1 Mechanical Grounding Gate (Pass/Fail)
Before *any* finding enters `<slug>_summary.md` or `wiki/`:
1. `source_id` must exist in `kb.duckdb` from a recorded connector fetch or local import.
2. `quote` must match the stored abstract, full-text XML/PDF text, or structured database record (normalized exact match or rapidfuzz token alignment >= `0.92`).
3. Retracted sources (`retracted = TRUE` in PubMed/OpenAlex) are blocked from supporting claims and isolated in a warning block if previously cited.

### 7.2 Scientific Quality & Independent Replication Scoring
For every primary paper supporting an extracted claim, the `QualityAssessor` pipeline queries **OpenAlex** and **NIH iCite** (plus Europe PMC citing contexts when available):

1. **Citation Impact Signals:**
   - `citation_count`: Total scholarly citations (OpenAlex / iCite).
   - `citations_per_year`: Age-adjusted velocity (`citation_count / max(1, current_year - pub_year)`).
   - `rcr` (Relative Citation Ratio from NIH iCite): Field- and publication-year-normalized citation rate (`1.0` = NIH median for that field/year).
2. **Preprint / Version Deduplication:**
   - Preprints (bioRxiv/medRxiv) and their subsequent peer-reviewed journal publications are linked under a single `work_group_id` via Europe PMC / OpenAlex relationships so a preprint + published article **never** counts as two independent studies.
3. **Independent Group Corroboration Check:**
   - For top candidate claims, Aristotle inspects up to `K` citing primary research papers (excluding `Review`, `Editorial`, and preprints by the same group):
   - **Group Disjointness Test:** Compare author ORCIDs (and normalized surname+initials) plus institution ROR IDs between the original paper $P_0$ and citing paper $P_c$:
     - *Self / Collaborator Follow-up:* Any shared author ($\text{Authors}(P_0) \cap \text{Authors}(P_c) \neq \emptyset$). Recorded, but **does not** count as independent verification.
     - *Independent Group:* Disjoint author sets ($\text{Authors}(P_0) \cap \text{Authors}(P_c) = \emptyset$) and distinct primary institutions.
   - **Follow-up Stance Classification:** Using Europe PMC citation sentences or citing abstracts, the `critic`/`screener` model classifies whether $P_c$ **experimentally corroborates/extends** the finding (`replicates`), **merely cites it as background** (`background_citation`), or **reports conflicting/null results** (`contradicts`).
4. **Explicit Evidence Tiers (No Opaque Magic Number Alone):**
   Every claim in `kb.duckdb`, `<slug>_summary.md`, and `wiki/` carries both its raw metrics (e.g., `cites: 142 | RCR: 3.4 | indep_groups: 3`) and a clear categorical tier:

   | Tier | Label | Criteria | Synthesis Weight |
   |---|---|---|---|
   | **Tier 1** | `Independently Verified` | Peer-reviewed primary finding experimentally corroborated/extended by **>= 1 disjoint research group**, OR curated Swiss-Prot / high-resolution (<2.5 Å) PDB record backed by multiple groups | Anchors main conclusions & top of summaries |
   | **Tier 2A** | `Single-Group (High Impact / Recent)` | Peer-reviewed experimental finding from 1 group; either recent (<= 2 years) or well-cited (`RCR >= 1.0` / background citations) without contradictory reports | Included as primary evidence, labeled *single-group* |
   | **Tier 2B** | `Unfollowed Primary` | Peer-reviewed experimental finding > 3–5 years old with low citations and **zero** independent experimental follow-ups | Down-weighted; flagged as *unreplicated / never followed up* |
   | **Tier 3** | `Preliminary / Unreviewed` | Preprint only, unreviewed database entry (e.g., UniProt TrEMBL), computational prediction only, or review-only secondary assertion | Segregated under *Preliminary / Hypotheses* |
   | **Contested** | `Contested` | >= 1 independent study contradicts or fails to replicate the finding | Both original & dissenting evidence rendered side-by-side |

### 7.3 Epistemic Critique Agent (`Diogenes`)
Adapted and generalized for multi-project reuse from `Vitamine/agents/diogenes`:

1. **Role & Strict Authorship Seam:**
   - Diogenes reviews scientific artifacts *as written* (`aims.md`, `raw/aims/.../*_summary.md`, or `wiki/aims/*.md`).
   - **Never proposes a replacement design or rewrite:** Diogenes identifies *where* and *why* an artifact fails (`wrong` vs. `unsupported` vs. `underspecified`), never what text would fix it—preserving an uncompromised reviewer across iterations.
   - **Never manufactures objections:** If an artifact is sound, Diogenes states so and stops.
   - **Audits for:** inherited model-weight bias (e.g., treating family/clade names as functional claims, global homology as mechanism proxy), prevalence-vs.-validity confusion (dismissing confirmed single cases as "anomalies"), internal contradictions against `aims.md`, evidence-load mismatch (`Tier 2B`/`Tier 3` claims carrying `Tier 1` conclusions), non-discriminating hypotheses, buried negative results, and unverified identifiers.
2. **Mechanical Cross-Model-Family Rule:**
   - Because an authoring LLM and a critic on the same weights share blind spots, `DiogenesCritic` inspects `models_used` on the target artifact and **enforces a different model family** by default (e.g., Claude-authored summaries are critiqued by OpenAI `gpt-*`/`o*` or Gemini, and vice versa).
   - Runs as a single, high-effort reasoning completion with no tool/CodeAct loop and zero stop-sequence truncation.
3. **Mechanical Insulation Seam & Standing `errors.md` Ledger:**
   - `_assert_outside_plumbing` blocks internal run traces (`raw/runs/`, `.aristotle/`, debug logs) from Diogenes's context. Context is strictly `(aims.md, WIKI.md, errors.md)` + target artifact + cited `{specific_evidence}.md` files.
   - Writes sidecar reviews (`<stem>.review-<model>.md` + `.run_meta.json`) without mutating the reviewed file in place.
   - Researcher-confirmed objections are promoted (`aristotle critique promote` or manual edit) into `<workspace>/errors.md`. Every future `AimSubAgent`, `RollUpAgent`, `WikiCompiler`, and `Diogenes` run reads `errors.md` on startup so recurring blind spots are not repeated.

---

## 8. DuckDB Schema (`kb.duckdb`)

DuckDB serves as the structured analytical catalog across literature, claims, quality metrics, sequences, and structures. Binary blobs live in `artifacts/sha256/...` so `kb.duckdb` stays fast and compact (with `aristotle rebuild` reconstructing it from `state/*.jsonl` + `raw/`).

```sql
-- 1. Aims & Revisions
CREATE TABLE aim_revisions (
    aim_id VARCHAR,                  -- 'A1', 'A1.1'
    revision_hash VARCHAR,
    parent_id VARCHAR,
    slug VARCHAR NOT NULL,           -- 'A1.1_non_inhibitory_serpins'
    title VARCHAR NOT NULL,
    question VARCHAR,
    scope_hints JSON,                -- organisms, include, exclude, preferred_dbs
    status VARCHAR DEFAULT 'active', -- active | retired
    created_at TIMESTAMP,
    PRIMARY KEY (aim_id, revision_hash)
);

-- 2. Canonical Works & Sources (Preprint + Published grouped via work_group_id)
CREATE TABLE sources (
    source_id VARCHAR PRIMARY KEY,   -- 'pmid:14525980' | 'doi:10.1038/...' | 'uniprot:P01012' | 'pdb:1OVA'
    work_group_id VARCHAR NOT NULL,  -- links preprint & published journal version
    kind VARCHAR NOT NULL,           -- primary_paper | review | preprint | uniprot | pdb | local_file
    pmid VARCHAR, doi VARCHAR, pmcid VARCHAR, openalex_id VARCHAR,
    title VARCHAR, abstract VARCHAR, venue VARCHAR, pub_year INTEGER,
    authors JSON,                    -- [{name, orcid, institutions: [{name, ror_id}]}]
    is_peer_reviewed BOOLEAN,
    is_retracted BOOLEAN DEFAULT FALSE,
    fulltext_artifact_id VARCHAR,
    raw_metadata JSON,
    first_seen_at TIMESTAMP, last_checked_at TIMESTAMP
);

-- 3. Source Quality & Citation Metrics
CREATE TABLE source_quality (
    source_id VARCHAR PRIMARY KEY REFERENCES sources(source_id),
    citation_count INTEGER,
    citations_per_year DOUBLE,
    nih_rcr DOUBLE,
    nih_percentile DOUBLE,
    independent_citing_groups INTEGER DEFAULT 0,
    self_followup_count INTEGER DEFAULT 0,
    db_quality JSON,                 -- e.g., {"reviewed": true} for Swiss-Prot or {"resolution_angstrom": 1.95} for PDB
    assessed_at TIMESTAMP
);

-- 4. Runs & Sub-Agent Executions
CREATE TABLE agent_runs (
    run_id VARCHAR PRIMARY KEY,      -- 'run_20261205_001'
    parent_run_id VARCHAR,
    aim_id VARCHAR,                  -- NULL for coordinator root run; 'A1.1' for sub-agent run
    run_kind VARCHAR,                -- discovery | rollup | compile | compare
    perspective VARCHAR,             -- e.g., 'claude-opus' | 'gemini-carbon' | 'local-qwen'
    models_used JSON,                -- role -> provider/model string
    status VARCHAR,                  -- running | completed | partial | failed
    started_at TIMESTAMP, ended_at TIMESTAMP,
    metrics JSON                     -- tokens, cost_usd, hits_screened, verified_claims
);

-- 5. Atomic Claims, Grounded Evidence & Independent Replication Links
CREATE TABLE claims (
    claim_id VARCHAR PRIMARY KEY,
    aim_id VARCHAR NOT NULL,
    run_id VARCHAR REFERENCES agent_runs(run_id),
    perspective VARCHAR,
    statement VARCHAR NOT NULL,
    evidence_tier VARCHAR NOT NULL,  -- Tier_1 | Tier_2A | Tier_2B | Tier_3 | Contested | Retracted
    independent_replications INTEGER DEFAULT 0,
    contradicting_groups INTEGER DEFAULT 0,
    status VARCHAR DEFAULT 'active', -- active | superseded | rejected_by_human
    supersedes_claim_id VARCHAR
);

CREATE TABLE claim_evidence (
    evidence_id VARCHAR PRIMARY KEY,
    claim_id VARCHAR REFERENCES claims(claim_id),
    source_id VARCHAR REFERENCES sources(source_id),
    stance VARCHAR NOT NULL,         -- primary_origin | independent_replication | self_followup | contradicts | qualifies
    author_disjoint BOOLEAN,         -- TRUE when citing source shares 0 authors with primary_origin
    quote VARCHAR NOT NULL,
    locator VARCHAR NOT NULL,        -- 'abstract' | 'Results §2.1' | 'UniProt:FUNCTION' | 'PDB:resolution'
    match_score DOUBLE NOT NULL,     -- >= 0.92 mechanical verification score
    evidence_file VARCHAR            -- relative path under raw/aims/.../{specific_evidence}.md
);

-- 6. Artifacts, Sequences & Structures (Curated with Researcher)
CREATE TABLE artifacts (
    artifact_id VARCHAR PRIMARY KEY, -- sha256 hex
    kind VARCHAR NOT NULL,           -- pdf | xml | fasta | pdb | mmcif | table | figure
    filename VARCHAR, media_type VARCHAR, size_bytes BIGINT,
    rel_path VARCHAR NOT NULL,       -- 'artifacts/sha256/ab/cd/...'
    source_id VARCHAR,
    curation_status VARCHAR,         -- proposed | kept | dropped
    proposed_by VARCHAR,             -- sub-agent run_id or 'human'
    reason VARCHAR,
    created_at TIMESTAMP
);

CREATE TABLE artifact_aims (
    artifact_id VARCHAR, aim_id VARCHAR,
    PRIMARY KEY (artifact_id, aim_id)
);

CREATE TABLE sequences (
    seq_id VARCHAR PRIMARY KEY,      -- 'uniprot:P01012.2' or 'local:...'
    artifact_id VARCHAR REFERENCES artifacts(artifact_id),
    aim_id VARCHAR,
    accession VARCHAR, reviewed BOOLEAN,
    name VARCHAR, organism VARCHAR, taxid INTEGER,
    alphabet VARCHAR, length INTEGER, residues VARCHAR,
    features JSON                    -- domain/motif coordinates queryable in SQL
);

CREATE TABLE structures (
    pdb_id VARCHAR PRIMARY KEY,
    artifact_id VARCHAR REFERENCES artifacts(artifact_id),
    method VARCHAR, resolution_angstrom DOUBLE,
    uniprot_ids VARCHAR[], ligands VARCHAR[],
    meta JSON
);

-- 7. Researcher Feedback & Wiki State
CREATE TABLE feedback (
    feedback_id VARCHAR PRIMARY KEY,
    aim_id VARCHAR,
    target_kind VARCHAR,             -- aim | claim | source | wiki_page | artifact
    target_id VARCHAR,
    intent VARCHAR,                  -- scope_shift | factual_correction | exclude_source | keep_phrasing | rating
    rating TINYINT,
    raw_text VARCHAR NOT NULL,
    origin VARCHAR,                  -- callout | wiki_diff | cli | chat
    created_at TIMESTAMP,
    consumed_by_run VARCHAR
);

CREATE TABLE wiki_pages (
    page_path VARCHAR PRIMARY KEY,   -- 'wiki/aims/A1.md'
    aim_id VARCHAR,
    compiled_hash VARCHAR NOT NULL,
    protected_spans JSON,            -- human-authored blocks preserved across compiles
    compiled_by_run VARCHAR,
    compiled_at TIMESTAMP
);

-- 8. Diogenes Epistemic Critiques
CREATE TABLE critiques (
    critique_id VARCHAR PRIMARY KEY,
    run_id VARCHAR REFERENCES agent_runs(run_id),
    target_path VARCHAR NOT NULL,    -- e.g. 'raw/aims/A1.../A1_summary.md' or 'wiki/aims/A1.md'
    aim_id VARCHAR,
    author_models JSON,              -- models that authored the target artifact
    critic_model VARCHAR NOT NULL,   -- enforced disjoint model family by default
    effort VARCHAR,
    verdict VARCHAR,                 -- sound | objections_raised
    review_path VARCHAR NOT NULL,    -- sidecar '<stem>.review-<model>.md'
    promoted_to_errors BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP
);
```

---

## 9. Open LLM Connection & Multi-Perspective Execution

Aristotle is never locked to a single LLM vendor:

1. **Provider-Neutral `ModelGateway`:**
   - Uses `LiteLLM` behind an internal `ModelGateway` protocol so Anthropic (`claude-*`), OpenAI (`gpt-*`, `o*`), Google (`gemini-*`), and local OpenAI-compatible endpoints (`vLLM`, `Ollama`, institutional HPC/DGX servers) work identically via API keys in environment variables.
   - All agent steps (`planner`, `screener`, `extractor`, `quality_critic`, `rollup_writer`, `wiki_compiler`) emit **Pydantic-validated JSON schemas** (with automatic fallback from native structured outputs to fenced-JSON extraction + 1-shot validation repair for local open-weight models).
2. **Runtime Model Assignment & Perspectives:**
   - Assign profiles in `aristotle.toml` or override on any CLI / MCP call:
     ```bash
     # Run Aim A1.1 with Gemini, then run an independent pass with Claude or a local model
     aristotle run --aim A1.1 --model gemini/gemini-2.5-pro --perspective gemini
     aristotle run --aim A1.1 --model anthropic/claude-sonnet-4-5 --perspective claude
     aristotle compare --aim A1.1 --perspectives gemini,claude
     ```
   - Even within a single run, roles can mix models (e.g., fast/cheap model for `screener`, frontier model for `extractor`/`rollup_writer`, and a *different model family* for `quality_critic` to reduce correlated hallucination).

---

## 10. Interfaces: CLI, Python API, MCP Server & Global Skill

### 10.1 CLI Commands (`aristotle`)
```bash
# Workspace & Multi-Project Setup
aristotle init <project-dir> [--aims aims.md]    # Create a new project workspace anywhere
aristotle install-skill                          # Install SKILL.md for Antigravity & Claude Code

# Core Discovery, Sub-Agent Roll-Up, Wiki Synthesis & Epistemic Critique
aristotle run [--aim A1.1] [--profile default] [--model ...] [--perspective ...] [--with-diogenes]
aristotle rollup [--aim A1]                      # Re-run bottom-up parent Aim roll-ups
aristotle compile [--aim A1] [--model ...]       # Compile / update wiki/ from raw/aims/ + feedback
aristotle critique <path-or-aim> [--model ...] [--effort high]   # Run Diogenes cross-family critique
aristotle critique promote <review-file> --note "..."            # Promote confirmed flaw into errors.md

# Human-in-the-Loop Feedback & Artifact Curation
aristotle feedback collect                       # Harvest > [!feedback] callouts, wiki edits & artifact checkboxes
aristotle feedback add --aim A1.1 "Exclude plant serpins; prioritize crystal structures < 2.5A"
aristotle artifact list [--status proposed]
aristotle artifact keep <id> | drop <id> | add <file> --aim A1.1 --note "..."

# Multi-Model Comparison, Inspection & Maintenance
aristotle compare --aim A1.1 --perspectives p1,p2
aristotle sql "SELECT seq_id, organism, length FROM sequences WHERE reviewed = true"
aristotle status                                 # Show Aim tree freshness, claim tiers, pending feedback
aristotle lint                                   # Verify all citations, check retractions & stale roll-ups
aristotle rebuild                                # Reconstruct kb.duckdb from state/*.jsonl + raw/
```

### 10.2 Host-Agent Integration (Antigravity & Claude Code)
- **Global Skill (`SKILL.md`):** Teaches Antigravity / Claude Code how to inspect any project containing `aristotle.toml`, edit `aims.md` collaboratively with the researcher, invoke `aristotle` commands, inspect DuckDB tables, and walk through `wiki/artifacts-review.md`.
- **MCP Server (`aristotle-mcp`):** Exposes typed tools (`aristotle_status`, `aristotle_run_aim`, `aristotle_query_db`, `aristotle_record_feedback`, `aristotle_curate_artifact`, `aristotle_inspect_evidence`) for seamless agentic invocation.

---

## 11. Researcher Feedback & Wiki Persistence Lifecycle

1. **Three Frictionless Feedback Channels:**
   - **Obsidian Callouts** anywhere in `wiki/` or `raw/aims/*_summary.md`:
     ```markdown
     > [!feedback]
     > Paper PMID:12345678 tested mouse *in vitro* cleavage only; do not generalize to human plasma.
     ```
   - **Direct Edits to `wiki/*.md`:** Before compiling, Aristotle hashes each `wiki/` file against `wiki_pages.compiled_hash`. Human-added or modified paragraphs are extracted as `protected_spans` and `feedback` records—never silently overwritten. If new Tier-1 evidence contradicts a human span, the compiler preserves the human text and appends a flagged `> [!note] New conflicting evidence` callout beside it.
   - **Artifact Checkboxes (`wiki/artifacts-review.md`):** Sub-agents propose important PDFs, FASTA sequences, and PDB structures (`[ ] Keep / [ ] Drop` checkboxes or `aristotle artifact keep`). Kept PDFs have full text extracted for deeper quote extraction in subsequent iterations; kept FASTAs/PDBs populate `sequences` and `structures` in DuckDB.
2. **Iterative Context Compaction:**
   - When re-running `--aim A1.1`, the sub-agent starts from `A1.1_summary.md` + unconsumed feedback + `aims.md` diff—keeping prompt context O(1) across 20+ iterations while `kb.duckdb` and `{specific_evidence}.md` retain 100% of underlying primary quotes.

---

## 12. Repository Layout & Implementation Roadmap

We will structure the software repository cleanly so it can be installed in editable mode (`pip install -e .` / `uv tool install -e .`) and used immediately across projects:

```text
Aristotle/
├── DESIGN.md                        # This unified specification
├── docs/design_archive/             # Preserved initial notes, Design A, Design O, landscape reviews
├── pyproject.toml                   # Package metadata, entry points: `aristotle` & `aristotle-mcp`
├── LICENSE                          # MIT
├── src/aristotle/
│   ├── __init__.py
│   ├── config.py                    # Workspace & global config (aristotle.toml, env vars)
│   ├── aims.py                      # aims.md parser, ID assignment, structured revision diffing
│   ├── domain/                      # Pydantic models: AimNode, Source, Claim, Evidence, QualityProfile
│   ├── store/                       # DuckDB schema, migrations, single-writer RepositoryBroker, JSONL sync
│   ├── artifacts/                   # Content-addressed SHA-256 store, FASTA/PDB parsers, PDF text extractor
│   ├── connectors/                  # base, pubmed, ncbi, europepmc, openalex, icite, uniprot, pdb, local, mcp_client
│   ├── quality/                     # Retraction check, RCR/citation velocity, ORCID/ROR disjoint replication scorer
│   ├── models/                      # ModelGateway, LiteLLM adapter, schema-validated structured generation
│   ├── agents/                      # Coordinator, AimSubAgent, RollUpAgent, DiogenesCritic, prompts/charter_diogenes.md
│   ├── wiki/                        # Wiki compiler, callout harvester, human-edit diff & span protector
│   ├── cli.py                       # Typer CLI
│   └── mcp_server.py                # FastMCP server exposing Aristotle tools
├── skills/aristotle/SKILL.md        # Portable skill for Antigravity (~/.gemini/config/skills/) & Claude Code
├── templates/workspace/             # Template files for `aristotle init` (aristotle.toml, aims.md, WIKI.md, .gitignore)
└── tests/                           # Unit + recorded fixture tests (zero network/API keys needed in CI)
```

### Phased Build Plan

| Milestone | Scope | Verification / Exit Criterion |
|---|---|---|
| **M1 — Foundation & Multi-Project Workspace** | `pyproject.toml`, `aristotle init`, `aims.md` parser/differ, DuckDB schema + `RepositoryBroker`, SHA-256 artifact store, JSONL state export/rebuild, global `SKILL.md` installer | Initialize two separate test project directories, parse hierarchical `aims.md`, verify DuckDB & recursive `raw/aims/` creation |
| **M2 — Biomedical Connectors & Quality Engine** | PubMed, Europe PMC, OpenAlex + NIH iCite, UniProt, and PDB connectors; preprint/journal grouping; ORCID/institution disjointness & Evidence Tier (`Tier 1`–`Tier 3`, `Contested`) calculator | Given real/recorded biomedical queries & DOIs, fetch metadata/sequences/structures and compute accurate independent-replication tiers |
| **M3 — Sub-Agents, Mechanical Quote Verification & Recursive Roll-Up** | `ModelGateway` (LiteLLM + fake test backend), parallel `AimSubAgent` discovery, quote verifier, `{specific_evidence}.md` + `_history.md` + `_summary.md` writers, bottom-up `RollUpAgent` with on-demand `inspect_evidence` | Run `aristotle run` on a multi-level Aim tree (`A1` -> `A1.1`, `A1.2`); verify leaf evidence cards, mechanical quote checks, and parent `A1_summary.md` roll-up |
| **M4 — Wiki Compiler, Feedback Loop & Perspectives** | `wiki/` compiler, `> [!feedback]` callout parser, human-edit `protected_spans`, artifact keep/drop checkboxes, `aristotle compare` across two LLM profiles, and `aristotle-mcp` server | Edit a wiki page + add a callout, re-run scoped discovery + compile with a second LLM perspective, confirm human edits survive and feedback reshapes queries |
