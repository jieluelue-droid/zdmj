CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE TABLE job_embeddings (
    job_id bigint NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    model text NOT NULL,
    input_hash bytea NOT NULL,
    embedding vector NOT NULL,
    dimensions integer GENERATED ALWAYS AS (vector_dims(embedding)) STORED,
    ready boolean NOT NULL DEFAULT true,
    indexed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, model)
);

-- 向量输入的摘要随岗位名称、方向及当前职责原文一同变化。
CREATE VIEW job_embedding_inputs AS
SELECT j.id AS job_id, input.text,
       sha256(convert_to(input.text, 'UTF8')) AS input_hash
FROM jobs AS j
CROSS JOIN LATERAL (
    SELECT concat_ws(E'\n', j.title, j.direction,
           (SELECT string_agg(d.text, E'\n' ORDER BY d.text)
            FROM current_job_duties AS d WHERE d.job_id = j.id)) AS text
) AS input;
