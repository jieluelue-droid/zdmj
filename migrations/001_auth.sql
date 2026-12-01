CREATE TABLE accounts (
    id bigserial PRIMARY KEY,
    account_key bytea NOT NULL UNIQUE,
    account_bytes bytea NOT NULL,
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE sessions (
    token_key bytea PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '30 days')
);
