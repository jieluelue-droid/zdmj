ALTER TABLE chats ADD COLUMN summary text NOT NULL DEFAULT '';
ALTER TABLE chats ADD COLUMN covered_through bigint NOT NULL DEFAULT 0;
