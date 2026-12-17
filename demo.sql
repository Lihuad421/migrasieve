-- A printer shop charges one credit per printed sheet. Duplicate receipts matter.
CREATE TABLE jobs (
    ticket TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    copies INTEGER NOT NULL CHECK (copies > 0),
    state TEXT NOT NULL DEFAULT 'queued'
);
INSERT INTO jobs VALUES
    ('T11', 'Ash', 2, 'queued'),
    ('T12', 'Ash', 2, 'queued'),
    ('T13', 'Bo', 5, 'printed'),
    ('T14', 'Cy', 1, 'queued');
CREATE VIEW receipts AS SELECT owner, copies FROM jobs;
