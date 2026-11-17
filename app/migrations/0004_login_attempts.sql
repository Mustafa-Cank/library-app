-- kind is 'login' for a failed login (web or API) and 'email' for a request that
-- sends an email (forgot password, resend verification)
CREATE TABLE login_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'login' CHECK (kind IN ('login', 'email')),
    email TEXT NOT NULL,
    ip TEXT NOT NULL,
    attempted_at TEXT NOT NULL
);

CREATE INDEX idx_login_attempts_ip ON login_attempts (ip, kind, attempted_at);
CREATE INDEX idx_login_attempts_email ON login_attempts (email, ip, kind, attempted_at);
CREATE INDEX idx_login_attempts_time ON login_attempts (attempted_at);
