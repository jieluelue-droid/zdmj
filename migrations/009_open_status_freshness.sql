ALTER FUNCTION job_decision(bigint, jsonb, timestamptz) RENAME TO job_base_decision;

-- 无固定截止时，开放依据满 24 小时需要重核；保留明确硬性冲突的排除结论。
CREATE FUNCTION job_decision(job_id bigint, profile jsonb, at_time timestamptz) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN j.deadline_kind = 'no_fixed' AND j.application_status = 'open'
                     AND j.status_checked_at <= at_time - interval '24 hours'
                     AND result.decision->>'state' <> 'ineligible'
                THEN result.decision || jsonb_build_object(
                     'state', 'verify_source', 'reason', '报名开放依据已满24小时，需重新核实')
                ELSE result.decision END
    FROM (SELECT job_base_decision($1, $2, $3) AS decision) AS result
    LEFT JOIN jobs AS j ON j.id = $1
$$;
