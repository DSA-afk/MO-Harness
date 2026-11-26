"""显式多文件回退遇到两处真实进程中断，先读事实再续接。"""
import json
import os
from pathlib import Path

import pytest

from tests.v2.test_background_supervisor import prepared


@pytest.mark.skipif(os.name != "nt", reason="使用 Windows 独立 Worker 夹具")
def test_rewind_selection_skips_restored_and_requires_confirmation_for_interrupted_write(prepared):
    f = prepared(gate_at=0)
    def chunks(number):
        if number == 1:
            delta = {"tool_calls": [{"index": i, "id": "file-" + str(i), "function": {
                "name": "Write", "arguments": json.dumps({"file_path": path, "content": path})}}
                for i, path in enumerate(("first.txt", "second.txt"))]}
        else:
            delta = {"content": "已写入"}
        return [{"choices": [{"delta": delta}], "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]
    f.state.response_chunks = chunks
    cli = "mo_harness.interfaces.tasks"
    assert f.invoke("mo_harness.tasks.supervisor", "run", *f.run_args())["task_status"] == "paused"
    with f.database.read() as db:
        ids = {Path(r["path"]).name: r["invocation_id"] for r in db.execute("SELECT * FROM file_checkpoints")}
    base = [f.task_id, "--session", f.session_id]
    selection = [*base, "--invocation", ids["first.txt"], "--invocation", ids["second.txt"]]
    preview = f.invoke(cli, "preview-files", *selection)
    assert [item["relative_path"] for item in preview] == ["second.txt", "first.txt"]

    # 故障注入仅存在临时测试进程中。运行真实 CLI 与文件替换、SQLite 提交之后强退。
    script = f.root / "crash_rewind_fixture.py"
    for function, code in (("rewind_file_checkpoint", 81), ("_replace", 82)):
        script.write_text(
            "import os\nfrom mo_harness.runtime import file_checkpoints as cp\n"
            "from mo_harness.interfaces.tasks import main\n"
            f"original = cp.{function}\n"
            "def crash(*args, **kwargs):\n    original(*args, **kwargs)\n"
            f"    os._exit({code})\ncp.{function} = crash\nraise SystemExit(main())\n", encoding="utf-8")
        out = f.invoke("crash_rewind_fixture", "rewind-files", *selection, check=False)
        assert out.returncode == code, out.stderr
        if code == 81:
            assert not (f.root / "second.txt").exists() and (f.root / "first.txt").exists()
            # 用户在已回退的路径上另写新内容，重发同一清单必须跳过该文件。
            (f.root / "second.txt").write_text("人工后续修改", encoding="utf-8")

    preview = f.invoke(cli, "preview-files", *selection)
    assert [r["state"] for r in preview] == ["restored", "restoring"]
    assert f.invoke(cli, "rewind-files", *selection, check=False).returncode == 1
    current = preview[1]
    verify = ["reconcile-file", *base, "--invocation", ids["first.txt"],
              "--started-seq", current["restore_started_seq"], "--note", "确认创建文件已移除"]
    assert f.invoke(cli, *verify, "--observed", "written", check=False).returncode == 1
    assert f.invoke(cli, *verify, "--observed", "restored")["state"] == "restored"
    assert f.invoke(cli, *verify, "--observed", "restored")["state"] == "restored"
    assert [r["state"] for r in f.invoke(cli, "rewind-files", *selection)] == ["restored", "restored"]
    assert (f.root / "second.txt").read_text(encoding="utf-8") == "人工后续修改"
    with f.database.read() as db:
        assert db.execute("SELECT count(*) FROM task_events WHERE event_type='file_restore_started'").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM task_events WHERE event_type='file_restore_reconciled'").fetchone()[0] == 1
