"""可选的 Windows 真浏览器与 WebView2 工作台验收，只使用临时库和回环模型。"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from mo_harness.config import load_models, load_settings
from mo_harness.interfaces.web import desktop, server
from mo_harness.runtime.loop import Session
from test_background_supervisor import prepared  # noqa: F401


@pytest.mark.skipif(os.name != "nt" or not os.getenv("MO_TEST_PLAYWRIGHT_PACKAGE"),
                    reason="真实桌面验证需指定已安装的本机 Playwright 包")
def test_browser_reconnect_and_native_history(prepared, monkeypatch):
    f = prepared(gate_at=0, permission_mode="acceptEdits")
    f.state.write_path, f.state.write_content = "window.json", '{"verified":true}'
    # 让首次 Write 真正等待人工回答；观察端文件预览仍由项目的 acceptEdits 权限重新判定。
    ask = f.root / "ask.py"
    ask.write_text("import json, sys\njson.load(sys.stdin)\n"
                   "print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'ask'}}))\n", encoding="utf-8")
    (f.root / "config" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{
        "matcher": "Write", "hooks": [{"type": "command", "command": subprocess.list2cmdline([sys.executable, "-B", str(ask)])}],
    }]}}), encoding="utf-8")
    for name, value in {
        "AGENTFORGE_HARNESS_CONFIG": f.root / "config", "AGENTFORGE_WORKSPACE": f.root,
        "AGENTFORGE_SESSIONS_DIR": f.root / "sessions", "MO_PROCESS_FIXTURE_KEY": "fixture-only",
        "NO_PROXY": "127.0.0.1,localhost", "PYTHONUTF8": "1",
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
    }.items():
        monkeypatch.setenv(name, str(value))
    models = load_models()
    session = Session(f.root, models["process-fixture"], object(), settings=load_settings(),
                      hook_settings=[], sessions_dir=f.root / "sessions")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    token = server.new_token()
    url = f"http://127.0.0.1:{port}/#token={token}"
    app = server.create_app(session, models, token, port, task_db=f.database.path)
    web = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
    serving = threading.Thread(target=web.run, kwargs={"sockets": [listener]}, daemon=True)
    serving.start()
    try:
        deadline = time.monotonic() + 10
        while not web.started and time.monotonic() < deadline:
            time.sleep(.05)
        assert web.started
        # 浏览器操作使用页面可见按钮；刷新前后核对同一任务、完整事件与模型请求次数。
        js = r"""
const {chromium} = require(process.env.MO_TEST_PLAYWRIGHT_PACKAGE);
(async () => {
 const browser = await chromium.launch({channel:'msedge',headless:true,
   args:['--disable-background-networking','--no-first-run']});
 try {
   const page = await browser.newPage();
   const subscriptions = [];
   const taskWrites = [];
   const submissionKeys = [];
   let firstTaskId;
   let fallback = 0;
   page.on('websocket', socket => {
     if (!socket.url().endsWith('/subscribe')) return;
     socket.on('framesent', frame => {
       if (typeof frame.payload==='string' && frame.payload.startsWith('{'))
         subscriptions.push(JSON.parse(frame.payload).after_seq);
     });
   });
   page.on('request', request=>{ if(request.url().includes('/snapshot?after_seq=')) fallback++; });
   await page.addInitScript(()=>{
     const NativeSocket=window.WebSocket;
     window.WebSocket=class extends NativeSocket {
       constructor(url,...args) {
         super(url,...args);
         if (String(url).endsWith('/subscribe')) window.interruptFixtureStream=()=>this.close();
       }
     };
   });
   await page.route('**/*', async route => {
     const request = route.request(), url = new URL(request.url());
     if (url.hostname !== '127.0.0.1') return route.abort();
     if (request.method()==='POST' && url.pathname.startsWith('/api/background/')) {
       taskWrites.push(url.pathname);
       if (/\/sessions\/[^/]+\/tasks$/.test(url.pathname)) {
         submissionKeys.push(request.postDataJSON().request_key);
         // 首次提交已在服务端落库，刻意丢弃回包；重试须找回同一任务。
         if (submissionKeys.length===1) {
           const response = await route.fetch();
           if (!response.ok()) return route.fulfill({response});
           firstTaskId = (await response.json()).task.task_id;
           return route.abort('failed');
         }
       }
     }
     return route.continue();
   });
   page.setDefaultTimeout(15000);
   await page.goto(process.env.MO_FIXTURE_PAGE);
   await page.waitForFunction(()=>document.querySelector('#model').options.length>0);
   await page.locator('#nav-new').click();
   const chat = page.locator('#entry-chat'), task = page.locator('#entry-task');
   const input = page.locator('#input');
   if (!(await chat.isChecked())) throw Error('新建应默认进入对话');
   if (await page.locator('.sidebar-primary').getByRole('button',{name:/任务|后台运行/}).count())
     throw Error('左栏仍有独立的任务入口');
   await input.fill('窗口验收 24');
   await task.check();
   await chat.check();
   await task.check();
   await page.waitForFunction(()=>!document.querySelector('#bg-inputs').disabled);
   if (await input.inputValue()!=='窗口验收 24' || taskWrites.length)
     throw Error('切换模式应保留正文，只在提交时创建任务');
   await page.locator('#bg-draft-editor > summary').click();
   await page.getByText('高级（JSON）',{exact:true}).click();
   await page.locator('#bg-acceptance').fill(JSON.stringify({checks:[
     {id:'window-fields',kind:'json',path:'window.json',fields:['verified']},
     {id:'extra-file',kind:'file',path:'optional.json',required:false}]}));
   await page.locator('#bg-max-requests').fill('4');
   await input.press('Enter');
   await page.waitForFunction(()=>document.querySelector('#bg-error').textContent.length>0);
   await page.locator('.send-button').click();
   await page.waitForFunction(()=>!document.querySelector('#bg-launch').disabled);
   if (!firstTaskId || submissionKeys.length!==2 || !submissionKeys[0] ||
       submissionKeys[0]!==submissionKeys[1] || !(await page.locator('#bg-identity').textContent()).includes(firstTaskId))
     throw Error('提交回执丢失后应使用原请求键找回同一任务');
   if (taskWrites.some(path=>path.endsWith('/start'))) throw Error('任务登记后应等待显式启动');
   await page.locator('#bg-launch').click();
   await page.getByRole('button',{name:'允许本次',exact:true}).waitFor();
   // 刻意断开后台订阅，保留页面和独立 Worker；验证从已有游标转 HTTP 再连回 WS。
   await page.evaluate(()=>window.interruptFixtureStream());
   const retryDeadline=Date.now()+13000;
   while (Date.now()<retryDeadline && !(fallback>0 && subscriptions.some(seq=>seq>0)))
     await new Promise(resolve=>setTimeout(resolve,100));
   if (!(fallback>0 && subscriptions.some(seq=>seq>0))) throw Error('未观察到 HTTP 兜底及 WS 游标重连');
   await page.reload();
   await task.check();
   await page.getByRole('button',{name:'允许本次',exact:true}).click();
   await page.waitForFunction(()=>document.querySelector('#bg-status').textContent==='任务已验收');
   await page.getByRole('button',{name:/预览 /}).click();
   await page.getByText('window.json · 可回退',{exact:false}).waitFor();
   await page.getByText('查看逐项验收结果',{exact:true}).click();
   await page.getByText('window-fields · 必需 · 通过',{exact:false}).waitFor();
   await page.getByText('extra-file · 可选 · 未通过',{exact:false}).waitFor();
   const events = await page.locator('#bg-events li').count();
   const identity = await page.locator('#bg-identity').textContent();
   await page.reload();
   await task.check();
   await page.waitForFunction(()=>document.querySelector('#bg-status').textContent==='任务已验收');
   await page.waitForFunction(n=>document.querySelectorAll('#bg-events li').length===n, events);
   if (identity!==await page.locator('#bg-identity').textContent()) throw Error('刷新后任务身份变化');
   console.log(JSON.stringify({events,subscriptions,fallback,engine:browser.version()}));
 } finally { await browser.close(); }
})().catch(e=>{ console.error(e.message); process.exitCode=1; });
"""
        result = subprocess.run([shutil.which("node"), "-"], input=js, cwd=f.root,
                                env={**os.environ, "MO_FIXTURE_PAGE": url}, text=True,
                                encoding="utf-8", capture_output=True, timeout=65)
        assert result.returncode == 0, result.stderr.replace(token, "[fixture]")
        browser = json.loads(result.stdout)
        assert browser["events"] > 5 and len(f.state.calls) == 2
        # 同一服务由生产桌面入口创建真实 WebView2 窗口；只注入一个 UI 观察者。
        import webview
        start = webview.start
        observations = {}
        def observe():
            window = webview.windows[0]
            def until(js):
                end = time.monotonic() + 12
                while time.monotonic() < end:
                    try:
                        value = window.evaluate_js(js)
                        if value:
                            return value
                    except Exception:
                        pass
                    time.sleep(.08)
                raise AssertionError("桌面页面未达到预期状态：" + js)
            try:
                until("document.documentElement.classList.contains('desktop-shell')")
                until("document.querySelector('#model').options.length>0")
                window.evaluate_js("document.querySelector('#nav-new').click()")
                window.evaluate_js("document.querySelector('#entry-task').click()")
                until("document.querySelector('#background-run').dataset.ready==='ready'")
                window.evaluate_js("""(() => {
                    const draft = document.querySelector('#background-run').dataset.mode === 'draft';
                    if (!draft) document.querySelector('#bg-more-panel').open = true;
                    document.querySelector(draft ? '#bg-history' : '#bg-history-more').click();
                })()""")
                until("document.querySelector('#bg-history-list').innerText.includes('窗口验收 24')")
                window.evaluate_js("[...document.querySelectorAll('#bg-history-list button')].find(b=>b.textContent.includes('窗口验收 24')).click()")
                until("document.querySelector('#bg-status').textContent==='任务已验收'")
                until("document.querySelector('#bg-meta-requests').textContent==='4'")
                window.evaluate_js("document.querySelector('#window-maximize').click()")
                until("document.querySelector('#window-maximize').getAttribute('aria-label')==='还原窗口'")
                window.evaluate_js("document.querySelector('#window-maximize').click()")
                until("document.querySelector('#window-maximize').getAttribute('aria-label')==='最大化窗口'")
                observations["engine"] = window.evaluate_js("navigator.userAgent")
                window.evaluate_js("setTimeout(()=>document.querySelector('#window-close').click(),60)")
            except Exception as error:
                observations["error"] = str(error)
                window.destroy()
        def start_observed(**kwargs):
            return start(func=observe, storage_path=str(f.root / "private-webview"), **kwargs)
        monkeypatch.setattr(webview, "start", start_observed)
        monkeypatch.setattr(sys, "argv", ["desktop", url])
        desktop.main()
        assert "error" not in observations, observations.get("error")
        assert re.search(r"Edg/\d+", observations["engine"]) and len(f.state.calls) == 2
        print("browser", browser, "native", observations["engine"])
    finally:
        web.should_exit = True
        serving.join(timeout=8)
        listener.close()
