# Wiki Editorial & Provenance Conventions (`WIKI.md`)

1. **Verifiable Footnote Citations Only (All `wiki/` Pages):** Every factual scientific claim in `wiki/` — including parent syntheses (`wiki/aims/A*.md`) and custom thematic syntheses (e.g., `wiki/Novel_mechanisms.md`) — must carry a `[^ev_...]` (or `[^claim_id]`) footnote resolving to a mechanically verified verbatim quote in `kb.duckdb` and `raw/aims/`. Bare `pmid:...` / `DOI` references without matching verified footnotes are invalid. Every number, dose, sample size, and identifier in a claim statement must be explicitly entailed by its attached quote (multi-passage quotes from the same paper may be joined with ` [...] `).
2. **Explicit & Honest Evidence Tiers:**
   - `[Tier 1: Independently Verified]` is reserved strictly for claims corroborated by verified author-disjoint independent primary studies (`independent_replications >= 1`) backed by full-text evidence, or curated DB benchmarks (reviewed Swiss-Prot / high-resolution PDB). Publication citation counts (`citing_groups`), single-group primary studies, and `[abstract-only]` findings are **never** Tier 1.
   - `[Tier 2A: Single-Group Primary]` covers peer-reviewed primary experimental results from one group/lineage (regardless of citation count); `[Tier 2B: Unfollowed Primary]` covers older low-citation unfollowed primary findings.
   - `[Tier 3: Preliminary / Unreviewed]` covers reviews, editorials, preprints, computational/structural models without experimental confirmation, speculative Discussion hypotheses, and secondary citations relaying prior work. Never launder Introduction/Discussion secondary citations from primary papers as primary findings.
   - `[Contested / Conflicting]` surfaces genuine experimental disagreements explicitly; never average away contradictions.
3. **Protected Researcher Edits:** Direct edits you make to `wiki/*.md` are hashed and protected across recompiles.
4. **Inline Feedback Callouts:** Add Obsidian callouts anywhere to steer the next run:
   ```markdown
   > [!feedback]
   > Focus on crystal structures < 2.5 Å and exclude plant homologs.
   ```
