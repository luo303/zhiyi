ALTER TABLE messages
    DROP CONSTRAINT IF EXISTS messages_status_check,
    DROP COLUMN IF EXISTS status,
    DROP COLUMN IF EXISTS reasoning;
