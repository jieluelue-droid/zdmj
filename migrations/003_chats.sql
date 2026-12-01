CREATE TABLE chats (
    id uuid PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    title text NOT NULL DEFAULT '新会话',
    profile jsonb NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chats_owner_updated ON chats(user_id, updated_at DESC);
CREATE TABLE profile_changes (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    fields jsonb NOT NULL,
    extracts jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE turns (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    request_id uuid NOT NULL,
    question text NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','retryable_error','complete')),
    response jsonb,
    UNIQUE (chat_id, request_id),
    UNIQUE (chat_id, id)
);
CREATE TABLE messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    turn_id bigint NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('user','tool','assistant')),
    content jsonb NOT NULL
);
CREATE INDEX messages_by_turn ON messages(turn_id, id);
CREATE TABLE recommendations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id uuid NOT NULL,
    turn_id bigint NOT NULL UNIQUE,
    job_ids bigint[] NOT NULL,
    cards jsonb NOT NULL,
    FOREIGN KEY (chat_id,turn_id) REFERENCES turns(chat_id,id) ON DELETE CASCADE
);
