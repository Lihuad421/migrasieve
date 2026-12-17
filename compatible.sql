-- The same index and a separate reporting view preserve the old clients.
BEGIN;
CREATE INDEX by_state ON jobs(state, ticket);
CREATE VIEW unique_receipts AS SELECT DISTINCT owner, copies FROM jobs;
COMMIT;
