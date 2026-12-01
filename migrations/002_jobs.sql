CREATE TABLE jobs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_site text NOT NULL,
    source_job_id text NOT NULL CHECK (btrim(source_job_id) <> ''),
    title text NOT NULL CHECK (btrim(title) <> ''),
    employer_job_code text,
    platform_detail_url text,
    apply_url text,
    company_source_id text,
    company_name text,
    company_nature text,
    employer_name text,
    location_raw text,
    locations jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(locations) = 'array'),
    direction text,
    recruitment_type text,
    category text,
    employment_type text,
    published_on date,
    deadline_on date,
    deadline_at timestamptz,
    deadline_raw text,
    deadline_kind text NOT NULL DEFAULT 'unknown' CHECK (deadline_kind IN ('exact', 'no_fixed', 'unknown')),
    deadline_timezone text,
    site_active boolean,
    application_status text NOT NULL DEFAULT 'unknown'
        CHECK (application_status IN ('unknown', 'upcoming', 'open', 'closed')),
    status_checked_at timestamptz,
    requirements_reviewed_at timestamptz,
    status_source_id bigint,
    status_quote text,
    UNIQUE (source_site, source_job_id),
    CHECK ((deadline_kind = 'exact') = (deadline_on IS NOT NULL)),
    CHECK (deadline_at IS NULL OR deadline_kind = 'exact'),
    CHECK (application_status = 'unknown' OR (
        status_checked_at IS NOT NULL AND status_source_id IS NOT NULL
        AND status_quote IS NOT NULL AND btrim(status_quote) <> ''
    ))
);

CREATE INDEX jobs_application_deadline_idx ON jobs (application_status, deadline_on);

CREATE TABLE job_sources (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    source_key text NOT NULL,
    source_kind text NOT NULL,
    source_page_url text NOT NULL CHECK (btrim(source_page_url) <> ''),
    source_label text,
    source_type text,
    original_url text,
    fetched_at timestamptz NOT NULL,
    raw_record jsonb,
    raw_text text,
    duties jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(duties) = 'array'),
    UNIQUE (job_id, id),
    UNIQUE (job_id, source_key),
    UNIQUE (job_id, source_kind, source_page_url, fetched_at),
    CHECK (raw_record IS NOT NULL OR raw_text IS NOT NULL)
);

ALTER TABLE jobs ADD CONSTRAINT jobs_status_own_source
    FOREIGN KEY (id, status_source_id) REFERENCES job_sources(job_id, id)
    DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE job_requirements (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id bigint NOT NULL,
    source_id bigint NOT NULL,
    clause_no integer NOT NULL CHECK (clause_no > 0),
    kind text NOT NULL,
    strength text NOT NULL CHECK (strength IN ('required', 'preferred', 'unclear')),
    operator text NOT NULL CHECK (operator IN ('eq', 'at_least', 'one_of', 'unrestricted', 'manual')),
    operand jsonb,
    field_key text,
    evidence_quote text NOT NULL CHECK (btrim(evidence_quote) <> ''),
    retired_at timestamptz,
    UNIQUE (source_id, clause_no),
    FOREIGN KEY (job_id, source_id) REFERENCES job_sources(job_id, id) ON DELETE CASCADE,
    CHECK (operator NOT IN ('eq', 'at_least', 'one_of') OR (operand IS NOT NULL AND operand <> 'null'::jsonb))
);

CREATE INDEX job_requirements_current_idx ON job_requirements (job_id, kind) WHERE retired_at IS NULL;

CREATE TABLE job_snapshot_coverage (
    collected_on text NOT NULL,
    coverage text NOT NULL,
    PRIMARY KEY (collected_on, coverage)
);

-- 当前职责取同一页面最近一次采集中的逐岗原句。
CREATE VIEW current_job_duties AS
SELECT source.job_id, source.id AS source_id, duty.text, duty.position
FROM (
    SELECT DISTINCT ON (job_id, source_kind, source_page_url)
        job_id, id, duties
    FROM job_sources
    ORDER BY job_id, source_kind, source_page_url, fetched_at DESC, id DESC
) AS source
CROSS JOIN LATERAL jsonb_array_elements_text(source.duties) WITH ORDINALITY AS duty(text, position);
