-- 既有普通运行和旧的未知槽占用 0 号位。并发子执行共享已让槽父尝试的预算行。
ALTER TABLE background_runs ADD COLUMN slot INTEGER NOT NULL DEFAULT 0 CHECK(slot IN (0, 1));
ALTER TABLE background_runs ADD COLUMN budget_token INTEGER REFERENCES background_runs(token);
DROP INDEX background_one_active;
CREATE UNIQUE INDEX background_active_slot ON background_runs(slot) WHERE finished_at IS NULL;
-- 只有同一预算所属的两个子 Worker 可以同时活跃，未知槽仍阻止新执行。
CREATE TRIGGER background_review_slot_guard BEFORE INSERT ON background_runs
WHEN NEW.finished_at IS NULL AND (
    (NEW.slot = 1 AND NEW.budget_token IS NULL)
    OR EXISTS (SELECT 1 FROM background_runs r WHERE r.finished_at IS NULL
        AND (NEW.budget_token IS NULL OR r.budget_token IS NOT NEW.budget_token OR r.uncertain = 1))
)
BEGIN
    SELECT RAISE(ABORT, 'incompatible active background slot');
END;
