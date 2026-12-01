ALTER FUNCTION job_rule_result(job_requirements, jsonb) RENAME TO job_base_rule_result;

-- 用学生本人确认的在读情况、可出勤天数、办公技能或按原句自评判断实习条件。
CREATE FUNCTION job_rule_result(rule job_requirements, profile jsonb) RETURNS text
LANGUAGE plpgsql STABLE AS $$
DECLARE
    actual jsonb;
    operand_type text := jsonb_typeof(rule.operand);
BEGIN
    IF rule.kind NOT IN ('student_status', 'days_per_week', 'office_proficiency', 'self_assessments')
       OR rule.strength = 'unclear' OR rule.operator IN ('manual', 'unrestricted') THEN
        RETURN job_base_rule_result(rule, profile);
    END IF;
    actual := profile -> rule.kind;
    IF rule.kind = 'self_assessments' THEN
        IF rule.field_key IS DISTINCT FROM rule.evidence_quote THEN RETURN 'verify_source'; END IF;
        actual := actual -> rule.field_key;
    END IF;
    IF rule.kind <> 'days_per_week' THEN
        IF rule.operator <> 'eq' OR operand_type <> 'boolean' THEN RETURN 'verify_source'; END IF;
        IF jsonb_typeof(actual) IS DISTINCT FROM 'boolean' THEN RETURN 'ask_student'; END IF;
        RETURN CASE WHEN actual = rule.operand THEN 'pass' ELSE 'fail' END;
    END IF;
    IF rule.operator = 'one_of' THEN
        IF operand_type <> 'array' OR jsonb_array_length(rule.operand) = 0 THEN
            RETURN 'verify_source';
        END IF;
        IF EXISTS (
            SELECT 1 FROM jsonb_array_elements(rule.operand) AS day(value)
            WHERE day.value #>> '{}' !~ '^[0-7]$'
               OR jsonb_typeof(day.value) <> 'number'
        ) THEN RETURN 'verify_source'; END IF;
    ELSIF operand_type <> 'number' OR rule.operand #>> '{}' !~ '^[0-7]$' THEN
        RETURN 'verify_source';
    END IF;
    IF jsonb_typeof(actual) IS DISTINCT FROM 'number' OR actual #>> '{}' !~ '^[0-7]$' THEN
        RETURN 'ask_student';
    END IF;
    RETURN CASE
        WHEN rule.operator = 'eq' AND actual = rule.operand THEN 'pass'
        WHEN rule.operator = 'at_least' AND actual::numeric >= rule.operand::numeric THEN 'pass'
        WHEN rule.operator = 'one_of' AND rule.operand @> jsonb_build_array(actual) THEN 'pass'
        ELSE 'fail'
    END;
END;
$$;
