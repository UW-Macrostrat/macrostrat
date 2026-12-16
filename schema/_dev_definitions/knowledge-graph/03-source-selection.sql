/** Source selection: an LLM's decision on whether a paragraph is readable and
    describes one main stratigraphic unit, with reviewers' feedback on it.

    TODO: decide whether these are needed long term. They were created by hand on
    development for an experiment in UW-Macrostrat/llm-kg-generator (branch
    `source`), which has not run since 2026-11-03. Feedback was never recorded,
    and no other code reads them. If the experiment is finished, export the rows
    and drop everything in this file. */

CREATE TABLE macrostrat_kg.source_selection (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL,
    result jsonb NOT NULL,
    configuration jsonb NOT NULL DEFAULT '{}'::jsonb,
    source_text_id integer GENERATED ALWAYS AS ((result ->> 'source_text_id')::integer) STORED
        REFERENCES macrostrat_kg.source_text(id),
    macrostrat_terms_id integer GENERATED ALWAYS AS ((result ->> 'macrostrat_terms_id')::integer) STORED
        REFERENCES macrostrat_kg.macrostrat_terms(id),
    status text GENERATED ALWAYS AS (result ->> 'status') STORED,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    text_usable boolean,
    main_entity_id integer REFERENCES macrostrat_kg.entity(id) ON DELETE RESTRICT,
    UNIQUE (run_id, source_text_id),
    CONSTRAINT source_selection_result_object CHECK (jsonb_typeof(result) = 'object'),
    CONSTRAINT source_selection_configuration_object CHECK (jsonb_typeof(configuration) = 'object'),
    CONSTRAINT source_selection_source_required CHECK (source_text_id IS NOT NULL),
    CONSTRAINT source_selection_valid_status CHECK (
        status IS NOT NULL AND status = ANY (ARRAY['accepted', 'review', 'excluded', 'error'])
    ),
    -- A clear main unit can be accepted without a match in `macrostrat_terms`.
    CONSTRAINT source_selection_quality_first_accepted CHECK (
        status <> 'accepted' OR
        CASE WHEN result ->> 'pipeline_version' = 'quality-first-1'
            THEN text_usable IS TRUE AND main_entity_id IS NOT NULL
            ELSE macrostrat_terms_id IS NOT NULL
        END
    )
);

CREATE INDEX source_selection_main_entity_idx ON macrostrat_kg.source_selection (main_entity_id);
CREATE INDEX source_selection_source_idx ON macrostrat_kg.source_selection (source_text_id);
CREATE INDEX source_selection_status_idx ON macrostrat_kg.source_selection (status);

CREATE TABLE macrostrat_kg.source_selection_feedback (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_selection_id bigint NOT NULL REFERENCES macrostrat_kg.source_selection(id),
    user_id text NOT NULL REFERENCES macrostrat_kg.users(external_user_id),
    decision text NOT NULL CHECK (decision = ANY (ARRAY['accepted', 'excluded', 'review'])),
    macrostrat_terms_id integer REFERENCES macrostrat_kg.macrostrat_terms(id),
    comment text,
    annotations jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(annotations) = 'object'),
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    updated_at timestamp with time zone NOT NULL DEFAULT now(),
    text_usable boolean,
    main_entity_id integer REFERENCES macrostrat_kg.entity(id) ON DELETE RESTRICT,
    UNIQUE (source_selection_id, user_id),
    CONSTRAINT source_selection_feedback_check CHECK (
        (decision = 'accepted' AND macrostrat_terms_id IS NOT NULL)
        OR (decision = ANY (ARRAY['excluded', 'review']) AND macrostrat_terms_id IS NULL)
    )
);

CREATE INDEX source_selection_feedback_main_entity_idx
    ON macrostrat_kg.source_selection_feedback (main_entity_id);

-- Reads `result`: stored generated columns are filled after BEFORE triggers run.
CREATE OR REPLACE FUNCTION macrostrat_kg.check_selection_entity_source()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    v_source integer;
BEGIN
    IF NEW.main_entity_id IS NOT NULL THEN
        IF TG_TABLE_NAME = 'source_selection' THEN
            v_source := (NEW.result ->> 'source_text_id')::integer;
        ELSE
            SELECT s.source_text_id INTO v_source
            FROM macrostrat_kg.source_selection s
            WHERE s.id = NEW.source_selection_id;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM macrostrat_kg.entity e
            JOIN macrostrat_kg.all_runs r ON r.id = e.run_id
            WHERE e.id = NEW.main_entity_id AND r.source_text_id = v_source
        ) THEN
            RAISE EXCEPTION 'Main entity does not belong to the selected source';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION macrostrat_kg.check_selection_entity_source() FROM PUBLIC;

CREATE TRIGGER source_selection_entity_source
BEFORE INSERT OR UPDATE ON macrostrat_kg.source_selection
FOR EACH ROW EXECUTE FUNCTION macrostrat_kg.check_selection_entity_source();

CREATE TRIGGER source_selection_feedback_entity_source
BEFORE INSERT OR UPDATE ON macrostrat_kg.source_selection_feedback
FOR EACH ROW EXECUTE FUNCTION macrostrat_kg.check_selection_entity_source();

CREATE OR REPLACE FUNCTION macrostrat_kg.touch_source_selection_feedback()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER source_selection_feedback_updated_at
BEFORE UPDATE ON macrostrat_kg.source_selection_feedback
FOR EACH ROW EXECUTE FUNCTION macrostrat_kg.touch_source_selection_feedback();

-- Writes the run, its main entity and the selection together, for web_admin only.
CREATE OR REPLACE FUNCTION macrostrat_api.record_source_selection(
    p_run_id text,
    p_result jsonb,
    p_configuration jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    v_source_id integer;
    v_text text;
    v_quality boolean;
    v_entity_id integer;
    v_entity_run_id integer;
    v_entity_type_id integer;
    v_type_count integer;
    v_model_id integer;
    v_term_id bigint;
    v_strat_id integer;
    v_start integer;
    v_end integer;
    v_name text;
    v_result jsonb;
    v_proposal jsonb;
    v_existing macrostrat_kg.source_selection%ROWTYPE;
    v_selection_id bigint;
BEGIN
    IF p_run_id IS NULL OR btrim(p_run_id) = '' THEN
        RAISE EXCEPTION 'run_id is required';
    END IF;
    IF jsonb_typeof(p_result) IS DISTINCT FROM 'object'
       OR jsonb_typeof(p_configuration) IS DISTINCT FROM 'object'
       OR p_result ->> 'pipeline_version' IS DISTINCT FROM 'quality-first-1' THEN
        RAISE EXCEPTION 'Expected a quality-first-1 result and configuration object';
    END IF;
    IF p_result ->> 'status' IS NULL OR p_result ->> 'status'
        NOT IN ('accepted', 'review', 'excluded', 'error') THEN
        RAISE EXCEPTION 'Invalid selection status';
    END IF;
    IF NOT (p_result ? 'text_usable') OR
       jsonb_typeof(p_result -> 'text_usable') NOT IN ('boolean', 'null') THEN
        RAISE EXCEPTION 'text_usable must be boolean or null';
    END IF;
    v_source_id := (p_result ->> 'source_text_id')::integer;
    IF v_source_id IS NULL THEN RAISE EXCEPTION 'Missing source_text_id'; END IF;
    v_quality := (p_result ->> 'text_usable')::boolean;
    v_term_id := (p_result ->> 'macrostrat_terms_id')::bigint;
    v_result := p_result - 'main_entity_id' - 'entity_run_id';

    -- Serialize identical run/source submissions. A timeout retry can never
    -- create a second extraction run or entity. Different content is a conflict.
    PERFORM pg_advisory_xact_lock(hashtextextended(p_run_id || '/' || v_source_id::text, 0));
    SELECT * INTO v_existing FROM macrostrat_kg.source_selection
    WHERE run_id = p_run_id AND source_text_id = v_source_id;
    IF FOUND THEN
        IF (v_existing.result - 'main_entity_id' - 'entity_run_id') IS DISTINCT FROM v_result
           OR v_existing.configuration IS DISTINCT FROM p_configuration THEN
            RAISE EXCEPTION 'Run/source already exists with different content; use a new run_id';
        END IF;
        RETURN jsonb_build_object('success', true, 'already_present', true,
            'id', v_existing.id, 'run_id', p_run_id, 'source_text_id', v_source_id,
            'main_entity_id', v_existing.main_entity_id,
            'entity_run_id', v_existing.result -> 'entity_run_id');
    END IF;

    -- Prevent offsets from being applied to a paragraph that has changed.
    SELECT paragraph_text INTO v_text FROM macrostrat_kg.source_text
    WHERE id = v_source_id FOR SHARE;
    IF NOT FOUND OR (p_result #>> '{source,id}')::integer IS DISTINCT FROM v_source_id
       OR p_result #>> '{source,paragraph_text}' IS DISTINCT FROM v_text THEN
        RAISE EXCEPTION 'Source missing or source snapshot does not match stored paragraph';
    END IF;

    IF p_result ->> 'status' = 'accepted' THEN
        IF v_quality IS DISTINCT FROM true THEN
            RAISE EXCEPTION 'Accepted result requires usable text';
        END IF;
        v_proposal := p_result -> 'proposed_entity';
        IF jsonb_typeof(v_proposal) IS DISTINCT FROM 'object'
           OR v_proposal ->> 'entity_type' IS DISTINCT FROM 'strat_names' THEN
            RAISE EXCEPTION 'Accepted result requires a stratigraphic entity proposal';
        END IF;
        v_name := v_proposal ->> 'name';
        v_start := (v_proposal ->> 'start_index')::integer;
        v_end := (v_proposal ->> 'end_index')::integer;
        IF v_name IS NULL OR btrim(v_name) = '' OR v_start IS NULL OR v_end IS NULL
           OR v_start < 0 OR v_end <= v_start OR v_end > char_length(v_text)
           OR substring(v_text FROM v_start + 1 FOR v_end - v_start) IS DISTINCT FROM v_name THEN
            RAISE EXCEPTION 'Main entity offsets must identify an exact source span';
        END IF;
        IF (v_proposal ->> 'macrostrat_terms_id')::bigint IS DISTINCT FROM v_term_id THEN
            RAISE EXCEPTION 'Proposal and result dictionary IDs disagree';
        END IF;
        IF v_term_id IS NOT NULL THEN
            SELECT entity_id INTO v_strat_id FROM macrostrat_kg.macrostrat_terms
            WHERE id = v_term_id AND entity_type = 'strat_names';
            IF NOT FOUND THEN RAISE EXCEPTION 'Term is not a known stratigraphic unit'; END IF;
        END IF;

        SELECT min(id), count(*) INTO v_entity_type_id, v_type_count
        FROM macrostrat_kg.entity_type WHERE name IN ('strat_name', 'strat_names');
        IF v_type_count <> 1 THEN
            RAISE EXCEPTION 'Expected exactly one entity_type named strat_name or strat_names';
        END IF;

        -- Reuse a registered model when available. Otherwise model_id stays NULL;
        -- exact requested/returned model names are always preserved in result.calls.
        SELECT id INTO v_model_id FROM macrostrat_kg.model
        WHERE name = p_result #>> '{calls,entity,returned_model}'
           OR name = p_result #>> '{calls,entity,requested_model}'
        ORDER BY (name = p_result #>> '{calls,entity,returned_model}') DESC, id
        LIMIT 1;

        INSERT INTO macrostrat_kg.all_runs
            (source_text_id, model_id, model_job_id, extraction_pipeline_id, root_id)
        VALUES (v_source_id, v_model_id, p_run_id || '/source/' || v_source_id::text,
                'source_selector_quality_first_v1', v_term_id)
        RETURNING id INTO v_entity_run_id;

        INSERT INTO macrostrat_kg.entity
            (name, start_index, end_index, run_id, entity_type_id,
             str_match_type, macrostrat_terms_id, strat_name_id)
        VALUES (v_name, v_start, v_end, v_entity_run_id, v_entity_type_id,
                CASE WHEN v_term_id IS NULL THEN 'unmatched' ELSE 'llm' END,
                v_term_id, v_strat_id)
        RETURNING id INTO v_entity_id;
    ELSIF v_term_id IS NOT NULL THEN
        RAISE EXCEPTION 'Non-accepted results must leave the selected dictionary ID null';
    END IF;

    v_result := v_result || jsonb_build_object(
        'main_entity_id', v_entity_id, 'entity_run_id', v_entity_run_id);
    INSERT INTO macrostrat_kg.source_selection
        (run_id, result, configuration, text_usable, main_entity_id)
    VALUES (p_run_id, v_result, p_configuration, v_quality, v_entity_id)
    RETURNING id INTO v_selection_id;

    RETURN jsonb_build_object('success', true, 'already_present', false,
        'id', v_selection_id, 'run_id', p_run_id, 'source_text_id', v_source_id,
        'main_entity_id', v_entity_id, 'entity_run_id', v_entity_run_id);
END;
$$;

REVOKE ALL ON FUNCTION macrostrat_api.record_source_selection(text, jsonb, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION macrostrat_api.record_source_selection(text, jsonb, jsonb) TO web_admin;

CREATE VIEW macrostrat_api.kg_source_selection AS
SELECT * FROM macrostrat_kg.source_selection;

CREATE VIEW macrostrat_api.kg_source_selection_feedback AS
SELECT * FROM macrostrat_kg.source_selection_feedback;

CREATE VIEW macrostrat_api.kg_source_selection_review AS
SELECT s.id, s.run_id, s.source_text_id, s.status AS model_status,
    s.macrostrat_terms_id AS model_macrostrat_terms_id,
    s.result ->> 'main_entity_name' AS model_main_entity_name,
    s.result ->> 'entity_type' AS model_entity_type,
    s.result #>> '{source,paragraph_text}' AS paragraph_text,
    COALESCE(s.result #>> '{calls,entity,requested_model}', s.result #>> '{calls,primary,requested_model}')
        AS primary_requested_model,
    COALESCE(s.result #>> '{calls,entity,returned_model}', s.result #>> '{calls,primary,returned_model}')
        AS primary_returned_model,
    s.result #>> '{calls,verify,requested_model}' AS verify_requested_model,
    s.result #>> '{calls,verify,returned_model}' AS verify_returned_model,
    s.result -> 'reasons' AS reasons, s.result -> 'candidates' AS candidates,
    s.result -> 'assessments' AS assessments, s.result -> 'calls' AS calls,
    s.result -> 'screening' AS screening, s.result, s.configuration, s.created_at,
    COALESCE((SELECT jsonb_agg(to_jsonb(f) ORDER BY f.updated_at DESC, f.id DESC)
        FROM macrostrat_kg.source_selection_feedback f WHERE f.source_selection_id = s.id), '[]'::jsonb)
        AS feedback,
    s.text_usable, s.main_entity_id
FROM macrostrat_kg.source_selection s;

GRANT SELECT ON TABLE
  macrostrat_kg.source_selection,
  macrostrat_kg.source_selection_feedback
  TO web_user;

GRANT SELECT ON TABLE
  macrostrat_api.kg_source_selection,
  macrostrat_api.kg_source_selection_feedback,
  macrostrat_api.kg_source_selection_review
  TO web_anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
  macrostrat_api.kg_source_selection,
  macrostrat_api.kg_source_selection_feedback,
  macrostrat_api.kg_source_selection_review
  TO web_admin;
