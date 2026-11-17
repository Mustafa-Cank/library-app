-- a withdrawn copy or book is kept for the loan history but is no longer in stock
ALTER TABLE copies ADD COLUMN withdrawn_at TEXT;
ALTER TABLE books ADD COLUMN withdrawn_at TEXT;
