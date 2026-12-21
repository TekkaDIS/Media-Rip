CREATE TABLE IF NOT EXISTS mr_friends(
                id text PRIMARY KEY, name text NOT NULL, tag text UNIQUE NOT NULL, password_hash text,
                created timestamptz DEFAULT now(), last_login timestamptz, enabled boolean NOT NULL,
                expiry date, revision integer NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS mr_sessions(
                actor text PRIMARY KEY, fingerprint text UNIQUE NOT NULL,
                started timestamptz DEFAULT now(), ends timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS mr_config(
                singleton boolean PRIMARY KEY CHECK(singleton), key_check text NOT NULL, owner_check text NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS mr_names ON mr_friends(lower(name));
