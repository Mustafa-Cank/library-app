-- goes up by one when the password is reset; sessions with an older value are logged out
ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0;
