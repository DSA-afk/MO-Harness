-- 并发关系由持工作流锁的编排器为两项已入队的独立任务共同登记。
CREATE TABLE workflow_pairs (
    task_id TEXT PRIMARY KEY NOT NULL REFERENCES workflow_stages(task_id),
    peer_id TEXT NOT NULL UNIQUE REFERENCES workflow_stages(task_id),
    slot INTEGER NOT NULL CHECK(slot IN (0,1)),
    CHECK(task_id<>peer_id)
);
DROP TRIGGER background_review_slot_guard;
CREATE TRIGGER background_review_slot_guard BEFORE INSERT ON background_runs
WHEN NEW.finished_at IS NULL AND (
    (NEW.slot=1 AND NEW.budget_token IS NULL AND NOT EXISTS (
        SELECT 1 FROM workflow_pairs p WHERE p.task_id=NEW.task_id AND p.slot=NEW.slot))
    OR EXISTS (SELECT 1 FROM background_runs r WHERE r.finished_at IS NULL AND (
        r.uncertain=1 OR NOT (
            (NEW.budget_token IS NOT NULL AND NEW.budget_token IS r.budget_token)
            OR (NEW.budget_token IS NULL AND r.budget_token IS NULL AND EXISTS (
                SELECT 1 FROM workflow_pairs a JOIN workflow_pairs b ON a.peer_id=b.task_id AND b.peer_id=a.task_id
                WHERE a.task_id=NEW.task_id AND b.task_id=r.task_id AND a.slot=NEW.slot AND b.slot=r.slot
                  AND a.slot<>b.slot))))))
BEGIN
    SELECT RAISE(ABORT, 'incompatible active background slot');
END;
