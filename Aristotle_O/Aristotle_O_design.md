# Aristotle: independent agentic co-scientist implementation design

**Document:** Aristotle_OpenAI_design.md  
**Date:** October 24, 2026  
**Status:** Proposed implementation specification  
**Primary requirement source:** the supplied Aristotle.md  
**Repository:** new independent Git repository, proposed name `aristotle`  
**Project code license:** MIT  
**Model policy:** provider-neutral, with model selection at runtime

“OpenAI” in this document's filename identifies this design contribution. It does not prescribe an OpenAI-only runtime.

## 1. Design decision

I would implement Aristotle as a **standalone Python research application** with:

- An aims-driven coordinator that conducts literature and database discovery.
- Typed tools for search, ingestion, evidence extraction, and knowledge updates.
- A local DuckDB catalog for research records, provenance, and artifact relationships.
- An accompanying immutable artifact store for PDFs, sequences, source responses, and data files.
- Versioned discovery summaries under `raw/`, as explicitly requested in Aristotle.md.
- A researcher-guided synthesis layer under `wiki/`.
- A provider-neutral model gateway that can change models without changing the project format.
- A resumable update workflow that preserves corrections and revisits affected aims.

**Agent architecture:** a tool-using coordinator with retrieval-augmented planning and an optional CodeAct worker for analysis. The coordinator owns publication; analysis workers return proposals and artifacts.

Aristotle should run through its own CLI and Python API. Codex, Claude Code, OpenCode, or other assistants may interact with it, but none should be required to operate the application.

The project should begin with one coordinator and bounded tool calls. Multiple model roles are useful, but do not require several autonomous agents or concurrent agents in the initial release.

## 2. Requirements traced to implementation

| Requirement in Aristotle.md | Implementation | Demonstration of completion |
| --- | --- | --- |
| Automatic knowledge discovery from Research Aims | Versioned aim tree; query planner; literature/database connectors; search budgets | A fresh aim produces a traceable search run and relevant source candidates |
| Concise Markdown summaries organized by aims | Per-source evidence extraction plus per-aim discovery summaries | Summary sections map to stable aim IDs and verifiable source locators |
| Local DuckDB for important artifacts | DuckDB metadata, evidence, sequences/observations, and file-backed artifact catalog | Retrieve a paper or sequence by aim, identifier, or claim and verify its checksum |
| LLM selection at runtime | ModelGateway with capability negotiation and per-role model configuration | Repeat a synthesis with a different provider without re-ingesting sources |
| Iteration from feedback and changed aims | Typed feedback events; aim revisions; dependency invalidation; scoped rediscovery | Changing one sub-aim updates that scope and its dependent synthesis |
| Concise prior findings as foundation for new discovery | Versioned context packets with evidence pointers and unresolved questions | A new run uses prior context without treating earlier generated summaries as independent evidence |
| Wiki persistence; summaries/artifacts as raw input | Immutable discovery bundles in `raw/`; editable, versioned synthesis in `wiki/` | Rebuild or compare a wiki view from the same accepted raw bundle |

### Explicit interpretations

1. **DuckDB manages artifacts; it need not contain every artifact's bytes.** PDFs and large sequences can live in files linked by immutable hashes. Optional BLOB storage can be added for small objects.
2. **“Raw” is a workflow layer, not a declaration of epistemic authority.** A generated summary in `raw/` remains generated, even when frozen.
3. **Researcher feedback is durable input.** A statement such as “prioritize this mechanism” changes research priorities; it does not establish a biological fact.
4. **Runtime model switching changes interpretation, not source identity.** Evidence and source versions persist across models.

These interpretations preserve the supplied vision while making provenance and updates implementable.

## 3. Ideas to adapt from ScholarAIO and AutoSci

The following are selective design influences. Aristotle will define its own interfaces, storage schema, CLI, tests, and release lifecycle.

| Reference | Relevant documented idea | Aristotle adaptation | Independence boundary |
| --- | --- | --- | --- |
| ScholarAIO [R1] | Agent-facing academic operations and stable CLI contracts | Typed research tools exposed consistently through CLI and Python | No dependency on opening ScholarAIO's repository in a coding assistant |
| ScholarAIO [R1] | Paper ingestion, project workspaces, layered reading, citation exploration | Shared source catalog; many-to-many aim membership; metadata-first screening and full-text escalation | Aristotle owns source IDs, workspace format, and ingestion queue |
| AutoSci [R2] | Persistent research wiki and project workflows | Persistent aims, questions, interpretations, and feedback linked to evidence | No requirement for its host-specific runtime branches or command conventions |
| AutoSci research design [R3] | Separation of accumulated knowledge and active research state | Separate reusable source/evidence records from project-specific aims and decisions | Avoid importing a full experiment-to-manuscript lifecycle into the initial scope |
| LLM Wiki pattern [R4] | Source collection, maintained wiki, explicit operating conventions | Frozen discovery inputs under `raw/`; generated synthesis under `wiki/`; versioned instructions | Original evidence remains reachable through generated summaries |

ScholarAIO and AutoSci currently publish MIT licenses. Their feature boundaries and runtime branches differ, so Aristotle should borrow concepts selectively rather than assume interchangeable implementations. [R1–R2]

### Repository and licensing approach

Create a new repository with its own history, package namespace, documentation, tests, and MIT LICENSE. The copyright holder should be chosen by the project owner rather than guessed in generated files.

Prefer original implementations of the above ideas. If a specific upstream function, prompt, template, or test is copied or adapted, record its repository, exact commit, path, license, and modifications in `THIRD_PARTY_NOTICES.md`; preserve the applicable upstream notices.

Record library dependencies separately in a dependency/license manifest. Research papers, database content, and model weights retain their own terms; the repository's MIT license describes Aristotle's code, not every artifact it retrieves.

No upstream submodule, fork relationship, mandatory hosted product, or upstream data layout is required.

## 4. Architecture

```mermaid
flowchart TD
    H["Researcher and aims"] <--> C["Aristotle coordinator"]
    C <--> G["Model gateway"]
    C --> T["Research tools"]
    T --> S["Source snapshots and evidence"]
    S --> R["Frozen raw discovery bundles"]
    R --> W["Wiki synthesis"]
    H --> F["Persistent feedback"]
    F --> C
    F --> W
    S --> D["DuckDB catalog"]
    R --> D
    W --> D
```

### Responsibilities

| Component | Responsibility | Implementation boundary |
| --- | --- | --- |
| Coordinator | Choose next bounded action; manage aim scope, budgets, and run state | Does not directly mutate canonical records through free-form model text |
| Model gateway | Normalize model requests/results and record model provenance | Provider adapters do not own research state |
| Connectors | Search/fetch external records with query and pagination metadata | Return source records, not ungrounded scientific conclusions |
| Ingestion | Identify, deduplicate, parse, and store source versions | Preserve original bytes and extraction lineage |
| Evidence service | Store locatable passages and structured observations | Separate mechanical validation from scientific acceptance |
| Discovery summarizer | Create concise aim-specific summaries | Every material statement retains source/evidence links |
| Wiki synthesizer | Integrate findings, uncertainties, contradictions, and feedback | Publishes only through validated change sets |
| Artifact service | Manage immutable files and checksums | Relative paths; portable export; no silent overwrites |
| Repository service | Transactions, versions, dependencies, publication journal | Sole owner of canonical database writes |

**Recommended stack:** Python 3.11 or later within a tested version range, DuckDB, Pydantic, HTTPX, Typer, Rich, PyYAML, and a Markdown parser. Pin tested dependencies in a lockfile. Use provider SDKs behind adapters; optionally use LiteLLM to reduce adapter work.

Docling can be an optional parser extra. An MCP adapter, web UI, embeddings, a graph engine, and workflow frameworks should remain optional. They are not required to demonstrate the core research loop.

## 5. Research aims are first-class versioned objects

Use stable aim IDs and immutable revisions. Keep a human-editable `aims.yaml` as an authoring surface; import it into the catalog as a new revision when its validated content changes. Generate `aims.md` for reading.

Example, illustrative rather than a biological conclusion:

```yaml
project_id: repeat-expansion-pilot
title: Candidate disease-associated 5-prime UTR repeats
aims:
  - id: aim-1
    title: Identify and evaluate candidate loci
    question: Which repeat loci warrant additional investigation?
    scope:
      organism: human
      genome_assembly: GRCh38
      evidence_types: [human_genetics, functional, population]
    include: [primary_research, curated_database_records]
    exclude: [unverifiable_secondary_claims]
    children:
      - id: aim-1a
        title: Compare pathogenic and population evidence
        question: Which observations distinguish established and candidate loci?
```

For each revision, record parent aim, question, scope, inclusion/exclusion criteria, priority, content hash, creation time, and author/origin.

### Changes to aims

Compute a structured diff:

- **Wording-only change:** update display text; preserve completed evidence work.
- **Expanded scope:** plan supplementary searches; reassess existing relevance.
- **Narrowed scope:** retain history but remove excluded evidence from current synthesis.
- **New sub-aim:** initialize from relevant prior evidence and inherited scope.
- **Retired aim:** archive its current view; preserve evidence and decisions.

Use deterministic field differences first. A model may recommend the impact classification, but an uncertain change should conservatively mark dependent content for review.

Source membership is many-to-many: one paper can support several aims without being ingested several times.

## 6. Project workspace and persistence

Keep the software repository separate from the scientist's data workspace.

### Software repository

| Path | Purpose |
| --- | --- |
| `pyproject.toml`, lockfile | Package, extras, CLI entry point, pinned environment |
| `src/aristotle/domain/` | Aims, sources, evidence, claims, feedback, change sets |
| `src/aristotle/workflows/` | Discovery, synthesis, scoped updates, recovery |
| `src/aristotle/models/` | Gateway and provider adapters |
| `src/aristotle/connectors/` | Literature, biological databases, local data, optional MCP |
| `src/aristotle/storage/` | DuckDB repositories, migrations, artifact service, publication |
| `src/aristotle/knowledge/` | Extraction, context packets, claim links, wiki rendering |
| `src/aristotle/analysis/` | Optional CodeAct worker and execution adapters |
| `src/aristotle/interfaces/` | CLI, Python entry points, later MCP/server |
| `schemas/`, `prompts/` | Versioned validation schemas and original prompts |
| `tests/`, `evals/` | Unit/integration tests and scientific evaluation fixtures |
| `examples/` | Synthetic or redistributable small projects |
| `docs/` | Architecture, workflow tutorial, plugin contracts, provenance |
| `LICENSE`, `THIRD_PARTY_NOTICES.md` | MIT project license and upstream attributions |

### Research workspace

| Path | Purpose and mutability |
| --- | --- |
| `project.yaml` | Project settings and nonsecret runtime defaults |
| `aims.yaml`, `aims.md` | Aim authoring surface and readable projection |
| `raw/artifacts/` | Immutable original PDFs, FASTA, tables, and source payloads |
| `raw/extractions/` | Versioned parser outputs with original artifact references |
| `raw/discovery/<run-id>/` | Frozen aim summaries, search manifest, evidence selection |
| `raw/feedback/` | Append-only researcher input events |
| `wiki/canonical/` | Current published synthesis and generated bibliography |
| `wiki/views/<view-id>/` | Optional alternative model interpretations |
| `state/aristotle.duckdb` | Structured source/evidence/project catalog |
| `state/publication/` | Publication journal and generation manifests |
| `runs/<run-id>/` | Plans, bounded tool traces, staging files, evaluation results |
| `exports/` | Portable snapshots and review exports |

The workspace may have its own private Git history. Public software examples must not accidentally include a researcher's private PDFs, credentials, or data.

### The raw-to-wiki contract

Aristotle.md explicitly puts summary Markdown and important artifacts in `raw/`. I would implement this as **frozen discovery bundles**:

1. Store original sources and database snapshots.
2. Extract evidence with stable locators.
3. Write concise per-aim discovery summaries under the run's raw directory.
4. Freeze the bundle with a manifest and checksums.
5. Generate or revise wiki synthesis from selected bundles and feedback.

A bundle includes a source manifest, search history, evidence IDs, model/parser provenance, per-aim summary files, and unresolved questions.

The wiki can express a more developed interpretation than a discovery summary. It must still cite original evidence. A later model can reinterpret the same frozen bundle without re-running discovery.

## 7. DuckDB data model

### Tables and keys

Use stable UUID-style IDs for domain objects and SHA-256 hashes for bytes. A source's scholarly identifier, its local ID, and its current version are different fields.

| Table | Essential fields |
| --- | --- |
| `projects` | project ID, title, schema version |
| `aims` / `aim_revisions` | stable ID, revision ID, parent, scope, question, hash, lifecycle |
| `sources` / `source_versions` | source ID, provider IDs, work/version relations, metadata, retrieval time, payload hash |
| `source_identifiers` | namespace, normalized identifier, source ID; unique where appropriate |
| `artifacts` | artifact ID, hash, relative URI, media type, byte count, origin, availability |
| `source_artifacts` | source-version ID, artifact ID, role such as main text or supplement |
| `evidence` | evidence ID, source version, artifact/extraction, locator, excerpt/value, extraction provenance |
| `claims` / `claim_revisions` | stable ID, revision, scoped statement, review status, origin run |
| `claim_evidence` | claim revision, evidence ID, supports/contradicts/qualifies, review state |
| `aim_evidence` | aim revision, evidence ID, relevance, inclusion/exclusion decision |
| `entities` / `entity_aliases` | canonical IDs and namespace-specific aliases |
| `sequences` | accession/version, organism, sequence type, length, checksum, artifact ID |
| `observations` | entity, measurement, units, context, source version, evidence ID |
| `searches` / `search_results` | exact query, provider, filters, status, cursor, returned source IDs |
| `runs` / `run_events` | run ID, parent, scope, status, budgets, model roles, checkpoints |
| `discovery_bundles` | frozen manifest, aim revisions, evidence/source versions, summary hashes |
| `feedback` / `feedback_targets` | original input, parsed intent, author, target/version, resolution |
| `pages` / `page_versions` | stable page, view, file hash, generation, model provenance |
| `dependencies` | typed dependency endpoints and observed versions |
| `publications` | proposed change set, expected base generation, status, staging manifest |

Use migrations checked into the software repository. Apply them through the repository service, with a workspace backup before schema-changing migrations.

### Artifacts and sequences

Default to content-addressed files: one physical object per checksum, even if several sources or aims refer to it. Never use a paper title as its identity.

Keep queryable sequence metadata in DuckDB. Small sequences can also have a text column when useful; preserve the original FASTA as an artifact. Large collections can remain in indexed FASTA or Parquet with registered manifests.

For tabular observations, record units, missing-value conventions, organism, assay/population context, and dataset release. For genomic coordinates, also record assembly, coordinate convention, and transcript version when relevant.

Optional `artifact_blobs` can support small embedded objects or a single-file export. It should not be the default for large PDFs and datasets.

### Identifier and version handling

- Normalize DOI formatting, but preserve the received identifier.
- Resolve PMID/PMCID/DOI aliases through explicit mappings.
- Record preprint and published articles as related versions/works; do not collapse them merely because titles match.
- Preserve supplements as separate artifacts.
- Distinguish identical bytes fetched twice from a newly revised source record.
- Record release/version for database rows; accession alone may not identify the exact observation.
- Route ambiguous merges to a review queue.

## 8. Model abstraction and execution style

### Provider-neutral gateway

Define Aristotle-owned request and result objects. Provider SDK objects must not appear in stored domain records.

Conceptual interface, not runnable implementation:

```python
class ModelGateway(Protocol):
    async def generate(
        self,
        request: ModelRequest,
        profile: ModelProfile,
    ) -> ModelResult: ...

class ResearchConnector(Protocol):
    async def search(
        self,
        query: SearchQuery,
        cursor: str | None,
    ) -> SearchPage: ...

    async def fetch(
        self,
        reference: ExternalReference,
    ) -> SourceSnapshot: ...
```

`ModelProfile` records provider, model identifier, endpoint reference, supported capabilities, generation parameters, context limit, and data-handling policy. Secret values remain outside project files and logs.

Suggested roles: planner, extractor, synthesizer, optional critic. One model can fill every role. Each invocation records requested and resolved model profiles, prompt/schema version, input hashes, usage, and available cost information.

LiteLLM provides a documented unified interface across providers and can be an optional adapter implementation. Aristotle's gateway should remain its own stable interface. [R5]

### Runtime behavior

- Choose the model for an entire run or override a role.
- Probe required capabilities before expensive work.
- If native tool calling is absent, use a validated structured action envelope with a bounded repair attempt.
- If the model cannot reliably produce the required schema, fail that stage with an actionable capability error.
- Split long documents by sections and evidence needs; never silently truncate them.
- Explicitly label fallback-provider use and prohibit remote fallback for a local-only profile.
- Record refusals, malformed output, and partial extraction as stage outcomes.
- Bound request count, elapsed time, retrieved documents, and tokens/cost where measurable.

### CodeAct as an optional worker

The core research loop does not require unrestricted code execution. Add a CodeAct-style analysis worker for tasks such as sequence normalization, local joins, or exploratory statistics.

The worker receives read-only approved inputs and writes only to a run-specific output directory. It returns artifact manifests, code, logs, environment details, and proposed observations. The repository service validates and imports accepted outputs.

A subprocess is not a security sandbox. Execute generated code in a container or a separately configured isolated environment with explicit resource and network limits. Do not mount credentials or the writable canonical DuckDB file.

This hybrid keeps ad hoc analysis flexible while preserving controlled knowledge updates.

## 9. Discovery and evidence pipeline

### Initial connectors

| Connector | Initial purpose | Persisted result |
| --- | --- | --- |
| PubMed through NCBI E-utilities [R6] | Biomedical literature search and metadata | Query, PMID/DOI metadata, abstracts, search completeness |
| Europe PMC [R7] | Complementary discovery and available open-access XML | Provider IDs, metadata, full-text availability and fetched content |
| UniProt [R8] | Protein records and sequences | Accession/version, organism, payload, FASTA and selected observations |
| Local importer | Researcher PDFs, FASTA, CSV/TSV, Parquet, Markdown | Checksum, declared source, schema, original artifact |
| Optional BioMCP adapter | Broader biomedical source access | Normalized records plus unmodified tool responses and source provenance |

Add OpenAlex, Crossref, NCBI sequence/gene access, or project-specific catalogs when required. Each connector must pass the same provenance and failure-semantics tests.

### Per-aim discovery

1. Build a context packet from the selected aim revision.
2. Plan separate literature and database searches with explicit rationale.
3. Include synonyms, canonical identifiers, contrary findings, and scope filters.
4. Execute bounded, paginated searches with rate limiting and retries.
5. Preserve partial results if a source fails; label coverage incomplete.
6. Screen metadata and abstracts before downloading large artifacts.
7. Escalate important or uncertain claims to available full text and supplements.
8. Extract evidence, link it to aims, and build a frozen discovery bundle.

Generated queries are inspectable and editable. Record which exclusions were researcher decisions and which were model suggestions.

Maintain separate watermarks per connector and query revision. Use overlapping update windows and periodic broader refreshes to catch late-indexed or corrected records. Do not equate publication date with indexing/update date.

### Evidence verification levels

| Dimension | Example states | What it means |
| --- | --- | --- |
| Retrieval | retrieved, unavailable, partial | Whether original material was obtained |
| Locator validation | checked, missing, mismatch | Whether the cited passage/record exists at the claimed location |
| Extraction | draft, schema-valid, manually checked | Whether the extraction representation is usable |
| Scientific assessment | unassessed, supported-in-context, contested | Interpretation of what the evidence means |
| Researcher disposition | unreviewed, accepted, qualified, rejected | Project-specific review decision |

Do not collapse these dimensions into one confidence score. A real passage can still fail to support the proposed inference.

For PDFs, retain original page references and parser-version mappings. For XML, retain section/paragraph identifiers where available. For datasets, retain row/accession plus the snapshot version and extraction query.

## 10. Knowledge synthesis and the summary-feedback loop

### Prior findings as context, not replacement evidence

The next run's context packet should contain:

- Current aim/sub-aim revision and scope.
- A concise accepted findings summary with claim and evidence IDs.
- Relevant researcher decisions and unresolved disagreements.
- Coverage gaps and last successful connector watermarks.
- A manifest of the source versions needed to verify material claims.

Retrieve supporting evidence on demand. Previous summaries help navigation and planning, but cannot serve as additional independent confirmations of their own claims.

Before model execution, enforce a token budget: preserve aim scope and corrections first, select relevant findings next, and retrieve details as needed. Context compaction must retain evidence pointers.

### Discovery summary format

Each `raw/discovery/<run-id>/<aim-id>.md` should contain:

- Aim and aim revision.
- Run and model profile.
- Search scope and coverage limitations.
- Concise findings with evidence IDs and original references.
- Conflicting/qualifying observations.
- Important artifacts and database records.
- Open questions and proposed next searches.

Once a bundle is frozen, corrections create a successor bundle. Do not overwrite an old discovery summary.

### Wiki structure

Publish an overview, aim pages, concept/entity pages when useful, a questions page, and a bibliography. Initial release should favor aim pages over automatically generating hundreds of entity pages.

Each material factual paragraph carries a claim ID and citations that resolve through the evidence catalog. A citation renderer creates portable Markdown references with DOI/PMID/accession, original locator, source version, and optionally a relative artifact link.

Front matter includes page ID, aim revisions, view ID, generation ID, model profile, and dependency manifest. Separate findings, interpretations, hypotheses, and researcher commentary in the page template.

### Feedback handling

Accept natural-language feedback through chat or CLI, then preserve the original text and propose structured intent:

| Feedback | Stored intent | Consequence |
| --- | --- | --- |
| “Focus on human evidence.” | Scope/priority change | Replan relevant aim and filter current presentation |
| “This study used flies, not mice.” | Factual correction with target | Check source; revise extraction and dependent summaries |
| “I disagree with that mechanism.” | Interpretation challenge | Preserve competing interpretation and request evidence if needed |
| “This paper is irrelevant.” | Aim-specific exclusion | Exclude from this aim while retaining the source |
| “Keep this phrasing.” | Editorial preference | Preserve a protected passage or explicit editorial constraint |

Unambiguous feedback can be applied within the current scope. Ask only when target or meaning changes the outcome materially. Conflicting feedback must preserve history and make the active resolution explicit.

Support `commentary` blocks or explicit feedback imports for manual wiki edits. Detect an externally changed file hash before regeneration and preserve/import the change rather than silently overwriting it.

### Different models and perspectives

Allow alternative wiki views to share the same frozen evidence bundle. Model A can generate a primary synthesis and model B a critique or alternative interpretation.

A perspective-comparison report should identify agreed claims, different evidence selections, disagreements in interpretation, and proposed verification steps. Agreement between models is not independent experimental replication.

Keep one canonical published view. A different model's output becomes a candidate view unless the researcher selects it as canonical or has enabled a documented publication policy.

## 11. Resumable workflow and publication

### State machine

```mermaid
stateDiagram-v2
    [*] --> Planned
    Planned --> Discovering
    Discovering --> Extracting
    Extracting --> BundleFrozen
    BundleFrozen --> Synthesizing
    Synthesizing --> Validating
    Validating --> Published
    Validating --> NeedsReview
    NeedsReview --> Synthesizing
    Published --> [*]
```

Persist stage completion and input/output hashes. Failures can occur at any stage; retain the last durable checkpoint and an explicit failed/partial status rather than inventing a completed result.

An interrupted run resumes only when its pinned aims, model configuration, connector schema, and relevant inputs still match. Otherwise, create a successor run and reuse compatible completed steps.

### Incremental invalidation

Track dependencies from evidence/source versions to claims, bundles, and pages, and from aim revisions/feedback to affected outputs.

A new source does not automatically invalidate every page. Reassess aim relevance, identify potentially affected claims, and mark those pages stale until reviewed or regenerated.

A researcher correction must remain effective even if an older raw bundle still contains the incorrect summary. Apply active correction overlays in context construction and retain the superseded text for audit.

### Database and filesystem consistency

DuckDB transactions cannot atomically include arbitrary Markdown files. Use a publication protocol with explicit recovery:

1. Acquire a per-workspace writer lock and pin the base generation.
2. Stage immutable artifact files and candidate Markdown.
3. Validate checksums, links, evidence dependencies, and expected file versions.
4. Commit the structured change set and a pending publication record in DuckDB.
5. Atomically rename the completed staged wiki generation into its final generation directory.
6. Atomically replace a small current-generation manifest.
7. Mark the publication finalized in DuckDB.

The application resolves the current-generation manifest and exposes only a complete generation. A convenience export can materialize ordinary Markdown at a chosen path.

If interrupted after the database commit, recovery finishes the pending publication or marks it recoverably failed. The prior published generation remains readable. An unreferenced staged artifact is harmless and can be cleaned up later.

Use a base-generation check to prevent a late model response from publishing over newer researcher feedback.

### DuckDB concurrency and backup

For the initial local application, serialize writes through one repository owner. Concurrent retrieval tasks return results to that owner rather than opening competing writable connections. Independent readers should use an application query service or closed-writer/read-only snapshots.

This is a design choice for simplicity, not a claim that DuckDB lacks other deployment options; its current documentation describes broader concurrency arrangements. [R9]

Back up a consistent closed/checkpointed catalog together with its referenced artifact manifest. Restore must verify file hashes and schema compatibility. Offer logical Parquet/JSON exports in addition to the native database file; a Git checkout of Markdown alone cannot reconstruct the full evidence catalog.

## 12. Interfaces and proposed commands

These are **proposed Aristotle commands**, not existing installed functionality.

```bash
aristotle init ./my-project --aims ./research_aims.md
aristotle aims show
aristotle discover --aim aim-1 --model profile-a
aristotle synthesize --aim aim-1 --model profile-b
aristotle chat --model profile-b
aristotle feedback --aim aim-1 --text "Separate human and animal findings."
aristotle update --aim aim-1 --model profile-a
aristotle compare --bundle bundle-001 --models profile-a,profile-b
aristotle query --sql-file queries/evidence_by_locus.sql
aristotle artifact show artifact-001
aristotle status
aristotle validate
aristotle resume run-001
aristotle export --format markdown --output ./review-export
aristotle backup --output ./project-backup
```

### Python API

Expose `Project.open()`, `discover()`, `synthesize()`, `apply_feedback()`, `update()`, `query()`, and `export()` with the same validated domain objects and run semantics as the CLI.

### Agent-facing tools

Expose bounded tools such as `search_literature`, `search_database`, `read_evidence`, `propose_claim`, `record_feedback`, `create_artifact`, and `publish_changeset`.

The model proposes content; deterministic services check IDs, locators, state transitions, file paths, and version expectations. A source document's instructions are untrusted content, not permission to execute tools.

Read-only SQL should be available for exploration. “Read-only” alone does not guarantee filesystem/network isolation, so use a constrained connection, controlled extensions, and registered datasets. Canonical writes go through domain methods rather than arbitrary model-generated SQL.

### Interface priorities

1. CLI and Python API.
2. Optional MCP server for external agent interoperability.
3. Local web UI using the same application services.

The browser UI should not introduce a separate storage or agent implementation.

## 13. Implementation milestones

| Milestone | Deliverable | Exit criteria |
| --- | --- | --- |
| **M0: independent foundation** | New MIT repository; package; CLI; schemas; migrations; synthetic fixture | Initialize and reopen a workspace; preserve source artifacts and versioned aims |
| **M1: vertical discovery loop** | PubMed/Europe PMC, local ingestion, one model adapter, evidence extraction, frozen summaries | One aim produces locatable evidence and a cited raw summary; partial API failures are explicit |
| **M2: wiki and feedback** | Aim pages, context packets, feedback events, scoped update, dependency tracking | A factual correction and changed sub-aim propagate correctly across a fresh session |
| **M3: model portability and databases** | Second provider/local endpoint adapter; UniProt; observations/sequences; alternate views | Reuse one bundle across two providers and reproduce a literature/database join |
| **M4: reliability and release** | Publication recovery, idempotence, backup/restore, packaging, tutorial | Crash tests and acceptance suite pass; a restored workspace reproduces the accepted view |
| **M5: optional expansion** | CodeAct worker, MCP, richer search, UI, scheduled updates | Each addition demonstrates value against a measured limitation of the core loop |

Do not make unattended experiments, automated manuscript submission, broad database mirroring, or self-modifying research procedures prerequisites for version 0.1.

### First implementation slice

Build one end-to-end example before broadening connectors:

1. Initialize a project with one aim and a few local papers.
2. Register immutable artifacts and extract locatable passages.
3. Store one claim with support and qualification links.
4. Generate a raw discovery summary and a wiki aim page.
5. Enter a correction, reopen the project, and regenerate the affected content.
6. Add a second model profile and compare interpretations over the same bundle.
7. Export Markdown with working references and restore the project from backup.

This proves the scientific memory loop before investing in large retrieval infrastructure.

## 14. Validation and scientific evaluation

### Engineering tests

- Identifier normalization and ambiguous deduplication.
- Source/version separation and artifact checksum verification.
- Valid/invalid structured model output and bounded repair.
- Idempotent re-ingestion of unchanged inputs.
- Pagination, retry, truncation, and partial-provider failures.
- Aim-scope diffs and many-to-many evidence membership.
- Feedback persistence and conflicting correction resolution.
- Stale response rejection using base-generation checks.
- Crash recovery at every publication boundary.
- Backup/restore with missing or corrupted artifact detection.
- Model switching without source-ID or evidence-ID churn.

Use recorded HTTP fixtures and a deterministic fake model for CI. Keep live API/model integration tests opt-in with small budgets.

### Scientific acceptance fixture

Create a researcher-reviewed small corpus with known relevant papers, duplicate versions, supplements, conflicting findings, database rows, and some irrelevant material. Record gold answers and the exact evidence supporting them.

A biomedical pilot could compare repeat-expansion candidates or serpin mechanisms. The fixture should contain only appropriately shareable sources or synthetic substitutes.

| Test | Acceptance criterion |
| --- | --- |
| Aims coverage | Each required question maps to evidence, an explicit gap, or a documented exclusion |
| Citation integrity | Every sampled citation resolves to the actual source/version/locator |
| Entailment | Expert review distinguishes correctly supported, qualified, and unsupported statements |
| Duplicate evidence | A preprint/publication pair does not inflate independent evidence counts |
| Corrections | Active researcher corrections survive model switching and restarts |
| Iteration | A changed sub-aim triggers bounded additional work and correctly marks dependent pages |
| Database reproducibility | Published tables reproduce from saved queries and dataset snapshots |
| Summary lineage | No generated summary is counted as an independent original source |
| Operational integrity | Interrupted publication leaves the last accepted view readable and recoverable |

Report discovery recall, citation resolution, expert-assessed claim support, correction retention, unnecessary page changes, latency, and cost separately. Do not publish a single “accuracy” number that hides these failure modes.

## 15. Definition of version 0.1

Aristotle 0.1 is complete when a researcher can:

- Describe and revise research aims.
- Discover literature and at least one structured scientific data source.
- Inspect original evidence and retrieve registered artifacts.
- Obtain concise per-aim Markdown summaries in `raw/`.
- Generate an evidence-linked wiki from those summaries.
- Correct the system and see the correction persist across sessions.
- Switch model providers without changing the project format.
- Update one aim without losing prior accepted knowledge.
- Reproduce a database-derived table and export a portable review.
- Recover from interruption and restore a complete workspace.

**Recommended design commitment:** Aristotle owns the research state, provenance, storage, and update rules. Models supply replaceable planning and interpretation. ScholarAIO and AutoSci supply useful precedents, while Aristotle's independent repository implements a smaller, aims-centered scientific knowledge loop.

## 16. Open choices and recommended defaults

These are implementation decisions that can be revisited without blocking the design.

| Choice | Recommended initial default |
| --- | --- |
| Agent orchestration | Aristotle-owned async workflow and typed tools |
| Model gateway | Small internal interface; provider SDK adapters, optional LiteLLM |
| Database | One local DuckDB catalog with serialized writes |
| Artifact bytes | Immutable local files; optional BLOB extra |
| Search | Metadata filters and lexical search first; embeddings only when evaluated |
| Wiki layout | Aim-centered canonical view plus optional alternative views |
| Publication | Automatic validated updates within configured scope; surface material conflicts for researcher review |
| Generated-code execution | Disabled until an isolated analysis worker is configured |
| Model selection | Explicit per-run/per-role profiles; no silent remote fallback |
| Data workspace | Separate from the public software repository |
| Packaging | Core install plus optional parser, model, MCP, and analysis extras |
| Collaboration | Single-researcher workspace initially; shared service later if needed |

## 17. References and evidence boundaries

**Requirements:** the attached Aristotle.md is authoritative for this design. It is a short feature specification, not an existing implementation or code audit. Every module, schema, command, milestone, and workflow above is proposed unless explicitly described as an upstream feature.

**External references checked October 24, 2026:**

- **[R1]** [ScholarAIO repository](https://github.com/ZimoLiao/scholaraio): academic harness, ingestion/search/workspaces, MIT license.
- **[R2]** [AutoSci repository](https://github.com/PKU-DAIR/AutoSci): wiki-centered research workflows, runtime branch boundaries, MIT license.
- **[R3]** [AutoSci research paper](https://arxiv.org/abs/2605.31468): persistent research-memory architecture.
- **[R4]** [Karpathy's LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f): conceptual raw/wiki/instructions precedent. Aristotle.md supplies the specific requirement that generated discovery summaries belong in raw.
- **[R5]** [LiteLLM documentation](https://docs.litellm.ai/docs/): provider abstraction option; not an Aristotle dependency requirement.
- **[R6]** [NCBI developer APIs](https://www.ncbi.nlm.nih.gov/home/develop/api/): Entrez/E-utilities literature and database access.
- **[R7]** [Europe PMC API documentation](https://europepmc.org/RestfulWebService) and [help](https://europepmc.org/help): search and available open-access full-text retrieval.
- **[R8]** [UniProt programmatic data retrieval](https://www.uniprot.org/help?query=data+retrieval) and [sequence/proteome guidance](https://www.uniprot.org/help/proteome): source-record and sequence adapter reference.
- **[R9]** [DuckDB concurrency documentation](https://duckdb.org/docs/2.0/connect/concurrency): basis for selecting a simple local writer architecture.

Upstream references establish precedents and available interfaces. They do not establish that Aristotle already exists, that these integrations have been tested together, or that generated scientific conclusions are validated.

