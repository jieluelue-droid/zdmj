CREATE TABLE resume_drafts (
    id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    filename text NOT NULL,
    original_text text NOT NULL,
    fields jsonb NOT NULL,
    extracts jsonb NOT NULL,
    confirmed_at timestamptz
);
CREATE INDEX resume_drafts_chat ON resume_drafts(chat_id);
