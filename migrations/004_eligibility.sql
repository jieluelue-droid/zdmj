-- 将公告里的常用学历写法映射到同一个有序层级。
CREATE FUNCTION job_degree_rank(degree text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE trim(degree)
        WHEN '初中' THEN 1
        WHEN '高中' THEN 2 WHEN '中专' THEN 2 WHEN '职高' THEN 2
        WHEN '专科' THEN 3 WHEN '大专' THEN 3 WHEN '高职' THEN 3
        WHEN '本科' THEN 4 WHEN '大学本科' THEN 4
        WHEN '硕士' THEN 5 WHEN '硕士研究生' THEN 5
        WHEN '博士' THEN 6 WHEN '博士研究生' THEN 6
    END
$$;

-- 按确切城市名比较硬要求和排序偏好，兼容省市及市级后缀。
CREATE FUNCTION job_city_match(locations jsonb, cities jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(locations) AS location(name)
        CROSS JOIN regexp_split_to_table(location.name, '[·、，,]') AS part(name)
        CROSS JOIN jsonb_array_elements_text(
            CASE WHEN jsonb_typeof(cities) = 'array' THEN cities ELSE '[]'::jsonb END
        ) AS requested(name)
        WHERE btrim(part.name) <> '' AND btrim(requested.name) <> ''
          AND regexp_replace(btrim(part.name), '市$', '') =
              regexp_replace(btrim(requested.name), '市$', '')
    )
$$;

-- 检查一条结构化条件，区分缺学生资料与无法可靠解读公告。
CREATE FUNCTION job_rule_result(rule job_requirements, profile jsonb) RETURNS text
LANGUAGE plpgsql STABLE AS $$
DECLARE
    actual jsonb;
    operand_type text := jsonb_typeof(rule.operand);
    needed_rank integer;
    actual_rank integer;
BEGIN
    IF rule.strength = 'unclear' OR rule.operator = 'manual' THEN RETURN 'verify_source'; END IF;
    IF rule.operator = 'unrestricted' THEN RETURN 'pass'; END IF;
    IF rule.kind NOT IN ('degree', 'major', 'graduate_class', 'experience_years', 'certificates') THEN
        RETURN 'verify_source';
    END IF;

    IF rule.kind = 'certificates' THEN
        IF nullif(btrim(rule.field_key), '') IS NULL THEN RETURN 'verify_source'; END IF;
        actual := profile -> 'certificates' -> rule.field_key;
    ELSE
        actual := profile -> rule.kind;
    END IF;

    IF rule.kind = 'major' THEN
        IF rule.operator NOT IN ('eq', 'one_of') THEN RETURN 'verify_source'; END IF;
        IF rule.operator = 'eq' AND (
            operand_type <> 'string' OR rule.operand #>> '{}' ~ '(类$|相关|等$)'
        ) THEN RETURN 'verify_source'; END IF;
        IF rule.operator = 'one_of' THEN
            IF operand_type <> 'array' OR jsonb_array_length(rule.operand) = 0 THEN
                RETURN 'verify_source';
            END IF;
            IF EXISTS (
                SELECT 1 FROM jsonb_array_elements(rule.operand) AS item(value)
                WHERE jsonb_typeof(item.value) <> 'string' OR item.value #>> '{}' ~ '(类$|相关|等$)'
            ) THEN RETURN 'verify_source'; END IF;
        END IF;
    END IF;

    IF rule.kind = 'degree' AND rule.operator IN ('eq', 'at_least') THEN
        needed_rank := job_degree_rank(rule.operand #>> '{}');
        actual_rank := job_degree_rank(actual #>> '{}');
        IF needed_rank IS NULL THEN RETURN 'verify_source'; END IF;
        IF actual_rank IS NULL THEN RETURN 'ask_student'; END IF;
        IF rule.operator = 'eq' AND actual_rank = needed_rank THEN RETURN 'pass'; END IF;
        IF rule.operator = 'at_least' AND actual_rank >= needed_rank THEN RETURN 'pass'; END IF;
        RETURN 'fail';
    END IF;

    IF rule.operator = 'at_least' AND operand_type <> 'number' THEN RETURN 'verify_source'; END IF;
    IF rule.operator = 'one_of' THEN
        IF operand_type <> 'array' OR jsonb_array_length(rule.operand) = 0 THEN
            RETURN 'verify_source';
        END IF;
        IF rule.kind = 'degree' AND EXISTS (
            SELECT 1 FROM jsonb_array_elements_text(rule.operand) AS option(value)
            WHERE job_degree_rank(option.value) IS NULL
        ) THEN RETURN 'verify_source'; END IF;
    END IF;
    IF actual IS NULL OR actual = 'null'::jsonb OR actual = '""'::jsonb THEN RETURN 'ask_student'; END IF;
    IF rule.kind IN ('graduate_class', 'experience_years') AND jsonb_typeof(actual) <> 'number' THEN
        RETURN 'ask_student';
    END IF;

    IF rule.operator = 'at_least' THEN
        IF jsonb_typeof(actual) <> 'number' THEN RETURN 'ask_student'; END IF;
        IF actual::numeric >= rule.operand::numeric THEN RETURN 'pass'; END IF;
        RETURN 'fail';
    END IF;
    IF rule.operator = 'eq' THEN
        IF actual = rule.operand THEN RETURN 'pass'; END IF;
        RETURN 'fail';
    END IF;
    IF rule.operator = 'one_of' THEN
        IF rule.kind = 'degree' THEN
            actual_rank := job_degree_rank(actual #>> '{}');
            IF actual_rank IS NULL THEN RETURN 'ask_student'; END IF;
            IF EXISTS (
                SELECT 1 FROM jsonb_array_elements_text(rule.operand) AS option(value)
                WHERE job_degree_rank(option.value) = actual_rank
            ) THEN RETURN 'pass'; END IF;
        ELSIF rule.operand @> jsonb_build_array(actual) THEN
            RETURN 'pass';
        END IF;
        RETURN 'fail';
    END IF;
    RETURN 'verify_source';
END
$$;

-- 按公告时钟、硬性条件和同岗证据计算统一的报名决策。
CREATE FUNCTION job_decision(job_id bigint, profile jsonb, at_time timestamptz) RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE
    job jobs%ROWTYPE;
    clause job_requirements%ROWTYPE;
    evidence jsonb := '[]'::jsonb;
    missing_fields text[] := ARRAY[]::text[];
    state text := 'eligible';
    reason text := '报名开放且已确认的硬性条件均满足';
    evaluation text;
    effective_timezone boolean;
    timezone_uncertain boolean := false;
    unresolved boolean := false;
    failed boolean := false;
    source_conflict boolean := false;
    location_unconfirmed boolean := false;
BEGIN
    SELECT * INTO job FROM jobs WHERE id = $1;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('state', 'verify_source', 'missing_fields', missing_fields,
                                  'reason', '岗位来源未找到', 'evidence', evidence);
    END IF;
    IF job.status_source_id IS NOT NULL AND job.status_quote IS NOT NULL
       AND job.status_checked_at <= at_time THEN
        evidence := evidence || jsonb_build_array(jsonb_build_object(
            'source_id', job.status_source_id, 'quote', job.status_quote
        ));
    END IF;
    IF job.deadline_at IS NOT NULL AND job.deadline_at <= at_time THEN
        state := 'ineligible';
        reason := '已到公告报名截止时刻';
    ELSIF job.deadline_on IS NOT NULL AND job.deadline_at IS NULL THEN
        SELECT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = job.deadline_timezone)
        INTO effective_timezone;
        IF effective_timezone THEN
            IF (at_time AT TIME ZONE job.deadline_timezone)::date > job.deadline_on THEN
                state := 'ineligible';
                reason := '已过公告当地截止日期';
            END IF;
        ELSIF ((at_time AT TIME ZONE 'UTC') - interval '14 hours')::date > job.deadline_on THEN
            state := 'ineligible';
            reason := '已过公告截止日期';
        ELSIF ((at_time AT TIME ZONE 'UTC') + interval '14 hours')::date > job.deadline_on THEN
            timezone_uncertain := true;
        END IF;
    END IF;
    IF state <> 'ineligible' AND job.status_checked_at <= at_time THEN
        IF job.application_status IN ('closed', 'upcoming') THEN
            state := 'ineligible';
            reason := CASE job.application_status WHEN 'closed' THEN '公告确认报名已结束' ELSE '公告确认报名尚未开放' END;
        END IF;
    END IF;

    IF state <> 'ineligible' AND jsonb_typeof(profile -> 'required_cities') = 'array' THEN
        IF jsonb_array_length(profile -> 'required_cities') > 0 THEN
            IF jsonb_array_length(job.locations) = 0 THEN
                location_unconfirmed := true;
            ELSIF NOT job_city_match(job.locations, profile -> 'required_cities') THEN
                state := 'ineligible';
                reason := '岗位地点不符合学生的明确要求';
            END IF;
        END IF;
    END IF;
    IF state = 'ineligible' THEN
        RETURN jsonb_build_object('state', state, 'missing_fields', missing_fields, 'reason', reason, 'evidence', evidence);
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM job_requirements AS r
        WHERE r.job_id = $1 AND r.retired_at IS NULL AND r.strength = 'required' AND r.operator = 'eq'
        GROUP BY r.kind, r.field_key
        HAVING count(DISTINCT r.source_id) > 1 AND count(DISTINCT r.operand) > 1
    ) INTO source_conflict;

    FOR clause IN SELECT r.* FROM job_requirements AS r
        JOIN job_sources AS s ON s.job_id = r.job_id AND s.id = r.source_id
        WHERE r.job_id = $1 AND r.retired_at IS NULL AND r.strength <> 'preferred'
          AND s.fetched_at <= at_time
        ORDER BY r.id
    LOOP
        evidence := evidence || jsonb_build_array(jsonb_build_object(
            'source_id', clause.source_id, 'quote', clause.evidence_quote
        ));
        evaluation := job_rule_result(clause, profile);
        IF evaluation = 'fail' THEN failed := true; END IF;
        IF evaluation = 'verify_source' THEN unresolved := true; END IF;
        IF evaluation = 'ask_student' AND NOT (clause.kind = ANY(missing_fields)) THEN
            missing_fields := array_append(missing_fields, clause.kind);
        END IF;
    END LOOP;
    IF failed AND NOT source_conflict THEN
        state := 'ineligible';
        reason := '学生资料与公告硬性条件冲突';
    ELSIF source_conflict OR unresolved THEN
        state := 'verify_source';
        reason := '资格条款存在冲突或需要进一步核实';
    ELSIF job.application_status <> 'open' OR job.status_checked_at > at_time OR jsonb_array_length(evidence) = 0 THEN
        state := 'verify_source';
        reason := '报名开放状态待核实';
    ELSIF timezone_uncertain OR job.deadline_kind = 'unknown' THEN
        state := 'verify_source';
        reason := '公告截止日期或时区待核实';
    ELSIF job.requirements_reviewed_at IS NULL OR job.requirements_reviewed_at > at_time THEN
        state := 'verify_source';
        reason := '尚未完整审阅本岗资格条款';
    ELSIF location_unconfirmed THEN
        state := 'verify_source';
        reason := '公告岗位地点待核实';
    ELSIF cardinality(missing_fields) > 0 THEN
        state := 'ask_student';
        reason := '请补充判定硬性条件所需的资料';
    END IF;
    RETURN jsonb_build_object(
        'state', state, 'missing_fields', missing_fields, 'reason', reason, 'evidence', evidence
    );
END
$$;

-- 统计已匹配的优先条款及城市偏好，只用于排序。
CREATE FUNCTION job_preferred_hits(job_id bigint, profile jsonb, at_time timestamptz) RETURNS integer
LANGUAGE sql STABLE AS $$
    SELECT job_city_match(j.locations, profile -> 'preferred_cities')::integer +
        (SELECT count(DISTINCT (r.kind, r.field_key))::integer FROM job_requirements AS r
         JOIN job_sources AS s ON s.job_id = r.job_id AND s.id = r.source_id
         WHERE r.job_id = j.id AND r.retired_at IS NULL AND r.strength = 'preferred'
           AND s.fetched_at <= at_time AND job_rule_result(r, profile) = 'pass')
    FROM jobs AS j WHERE j.id = $1
$$;
