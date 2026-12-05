-- Aristotle DuckDB Canonical Schema

CREATE TABLE IF NOT EXISTS aim_revisions (
    aim_id VARCHAR,
    revision_hash VARCHAR,
    parent_id VARCHAR,
    slug VARCHAR NOT NULL,
    title VARCHAR NOT NULL,
    question VARCHAR,
    body VARCHAR,
    scope_hints JSON,
    status VARCHAR DEFAULT 'active',
    created_at TIMESTAMP,
    PRIMARY KEY (aim_id, revision_hash)
);

CREATE TABLE IF NOT EXISTS sources (
    source_id VARCHAR PRIMARY KEY,
    work_group_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    pmid VARCHAR,
    doi VARCHAR,
    pmcid VARCHAR,
    openalex_id VARCHAR,
    accession VARCHAR,
    title VARCHAR,
    abstract VARCHAR,
    full_text VARCHAR,
    venue VARCHAR,
    pub_year INTEGER,
    authors JSON,
    is_peer_reviewed BOOLEAN,
    is_retracted BOOLEAN DEFAULT FALSE,
    url VARCHAR,
    fulltext_artifact_id VARCHAR,
    raw_metadata JSON,
    first_seen_at TIMESTAMP,
    last_checked_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS source_quality (
    source_id VARCHAR PRIMARY KEY,
    citation_count INTEGER DEFAULT 0,
    citations_per_year DOUBLE DEFAULT 0.0,
    nih_rcr DOUBLE,
    nih_percentile DOUBLE,
    independent_citing_groups INTEGER DEFAULT 0,
    self_followup_count INTEGER DEFAULT 0,
    contradicting_citing_groups INTEGER DEFAULT 0,
    db_quality JSON,
    assessed_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id VARCHAR PRIMARY KEY,
    parent_run_id VARCHAR,
    aim_id VARCHAR,
    run_kind VARCHAR,
    perspective VARCHAR,
    models_used JSON,
    status VARCHAR,
    started_at TIMESTAMP,
    ended_at TIMESTAMP,
    metrics JSON
);

CREATE TABLE IF NOT EXISTS claims (
    claim_id VARCHAR PRIMARY KEY,
    aim_id VARCHAR NOT NULL,
    run_id VARCHAR,
    perspective VARCHAR,
    statement VARCHAR NOT NULL,
    evidence_tier VARCHAR NOT NULL,
    independent_replications INTEGER DEFAULT 0,
    contradicting_groups INTEGER DEFAULT 0,
    status VARCHAR DEFAULT 'active',
    supersedes_claim_id VARCHAR
);

CREATE TABLE IF NOT EXISTS claim_evidence (
    evidence_id VARCHAR PRIMARY KEY,
    claim_id VARCHAR NOT NULL,
    source_id VARCHAR NOT NULL,
    stance VARCHAR NOT NULL,
    author_disjoint BOOLEAN DEFAULT FALSE,
    quote VARCHAR NOT NULL,
    locator VARCHAR NOT NULL,
    match_score DOUBLE NOT NULL,
    evidence_file VARCHAR
);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id VARCHAR PRIMARY KEY,
    kind VARCHAR NOT NULL,
    filename VARCHAR,
    media_type VARCHAR,
    size_bytes BIGINT,
    rel_path VARCHAR NOT NULL,
    source_id VARCHAR,
    curation_status VARCHAR,
    proposed_by VARCHAR,
    reason VARCHAR,
    created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS artifact_aims (
    artifact_id VARCHAR,
    aim_id VARCHAR,
    PRIMARY KEY (artifact_id, aim_id)
);

CREATE TABLE IF NOT EXISTS sequences (
    seq_id VARCHAR PRIMARY KEY,
    artifact_id VARCHAR,
    aim_id VARCHAR,
    accession VARCHAR,
    reviewed BOOLEAN,
    name VARCHAR,
    organism VARCHAR,
    taxid INTEGER,
    alphabet VARCHAR,
    length INTEGER,
    residues VARCHAR,
    features JSON
);

CREATE TABLE IF NOT EXISTS structures (
    pdb_id VARCHAR PRIMARY KEY,
    artifact_id VARCHAR,
    method VARCHAR,
    resolution_angstrom DOUBLE,
    uniprot_ids JSON,
    ligands JSON,
    meta JSON
);

CREATE TABLE IF NOT EXISTS feedback (
    feedback_id VARCHAR PRIMARY KEY,
    aim_id VARCHAR,
    target_kind VARCHAR,
    target_id VARCHAR,
    intent VARCHAR,
    rating INTEGER,
    raw_text VARCHAR NOT NULL,
    origin VARCHAR,
    created_at TIMESTAMP,
    consumed_by_run VARCHAR
);

CREATE TABLE IF NOT EXISTS wiki_pages (
    page_path VARCHAR PRIMARY KEY,
    aim_id VARCHAR,
    compiled_hash VARCHAR NOT NULL,
    compiled_content VARCHAR,
    protected_spans JSON,
    compiled_by_run VARCHAR,
    compiled_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS critiques (
    critique_id VARCHAR PRIMARY KEY,
    run_id VARCHAR,
    target_path VARCHAR NOT NULL,
    aim_id VARCHAR,
    author_models JSON,
    critic_model VARCHAR NOT NULL,
    effort VARCHAR,
    verdict VARCHAR,
    review_path VARCHAR NOT NULL,
    promoted_to_errors BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP
);
