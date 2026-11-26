-- 旧调用没有在执行时声明过能力，即使名称与内置工具相同也须人工核对。
ALTER TABLE tool_invocations ADD COLUMN recovery_capability TEXT NOT NULL DEFAULT 'manual_review'
    CHECK (recovery_capability IN ('manual_review', 'reread', 'file_checkpoint', 'child_result',
                                   'external_idempotent'));
