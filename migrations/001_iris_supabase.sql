-- Run as the migration administrator, not as the API role.
BEGIN;
CREATE SCHEMA IF NOT EXISTS iris;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'iris_app_runtime') THEN
        CREATE ROLE iris_app_runtime LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS iris.prediction_history (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    sepal_length double precision NOT NULL CHECK (sepal_length > 0 AND sepal_length <= 10),
    sepal_width double precision NOT NULL CHECK (sepal_width > 0 AND sepal_width <= 10),
    petal_length double precision NOT NULL CHECK (petal_length > 0 AND petal_length <= 10),
    petal_width double precision NOT NULL CHECK (petal_width > 0 AND petal_width <= 10),
    prediction integer NOT NULL CHECK (prediction BETWEEN 0 AND 2),
    species text NOT NULL,
    comparison_kernels jsonb NOT NULL DEFAULT '[]'::jsonb,
    prediction_time_ms double precision,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS iris_history_user_time_idx
    ON iris.prediction_history (user_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS iris.sso_sessions (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    username varchar(120) NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS iris_sessions_user_expiry_idx ON iris.sso_sessions (user_id, expires_at);

ALTER TABLE iris.prediction_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE iris.prediction_history FORCE ROW LEVEL SECURITY;
ALTER TABLE iris.sso_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE iris.sso_sessions FORCE ROW LEVEL SECURITY;

-- Only the trusted API sets iris.user_id, from a verified, signed identity.
-- The transaction-local value is cleared when the pooled transaction ends.
DROP POLICY IF EXISTS iris_api_history_owner ON iris.prediction_history;
CREATE POLICY iris_api_history_owner ON iris.prediction_history TO iris_app_runtime
    USING (user_id = nullif(current_setting('iris.user_id', true), '')::uuid)
    WITH CHECK (user_id = nullif(current_setting('iris.user_id', true), '')::uuid);
DROP POLICY IF EXISTS iris_api_session_owner ON iris.sso_sessions;
CREATE POLICY iris_api_session_owner ON iris.sso_sessions TO iris_app_runtime
    USING (user_id = nullif(current_setting('iris.user_id', true), '')::uuid)
    WITH CHECK (user_id = nullif(current_setting('iris.user_id', true), '')::uuid);

REVOKE CREATE ON SCHEMA iris FROM iris_app_runtime;
REVOKE ALL ON iris.prediction_history, iris.sso_sessions FROM PUBLIC, iris_app_runtime;
REVOKE ALL ON SEQUENCE iris.prediction_history_id_seq FROM PUBLIC, iris_app_runtime;
DO $$
DECLARE
    api_role text;
BEGIN
    FOR api_role IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated', 'service_role') LOOP
        EXECUTE format('REVOKE ALL ON iris.prediction_history, iris.sso_sessions FROM %I', api_role);
        EXECUTE format('REVOKE ALL ON SEQUENCE iris.prediction_history_id_seq FROM %I', api_role);
    END LOOP;
END $$;
GRANT USAGE ON SCHEMA iris TO iris_app_runtime;
GRANT SELECT, INSERT, DELETE ON iris.prediction_history, iris.sso_sessions TO iris_app_runtime;
GRANT USAGE ON SEQUENCE iris.prediction_history_id_seq TO iris_app_runtime;
COMMIT;
