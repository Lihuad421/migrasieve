-- All statements succeed, including the new index. Three clients still regress.
BEGIN;
CREATE INDEX by_state ON jobs(state, ticket);
DROP VIEW receipts;
CREATE VIEW receipts AS SELECT DISTINCT owner, copies FROM jobs;
CREATE TRIGGER new_queue AFTER INSERT ON jobs BEGIN
    UPDATE jobs SET state = 'pending' WHERE ticket = new.ticket;
END;
UPDATE jobs SET copies = 3 WHERE ticket = 'T11';
UPDATE jobs SET copies = 3 WHERE ticket = 'T12';
COMMIT;
