# 页面模型设置：本机保存与当前会话应用

- 日期：2026-11-17；目录：D:/My/MO-Harness；HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；未提交。
- 用户要求工作区菜单新增齿轮，弹窗编辑当前模型名、API Key、Base URL；用户明确选择“保存到本机并立即生效”。本次只维护相应前端、服务端接线、配置读写与私人文件忽略项，没有读取／改写用户实际密钥或启动真实远程模型。

## 实现与边界

- index 在原主题与关闭按钮之间增加齿轮，使用原生 dialog、原主题令牌和系统字体。模型名／Base URL／密码输入三字段，提供新输入的显隐；旧密钥不回传，留空保持。保存中禁用关闭和重复提交，12秒无回执只提示重新核对，不自动重发。关闭清空密钥并返回原工作区入口；Tab首尾循环，弹窗打开期间阻止工作台热重载。
- server 通过既有 Host／Origin／启动令牌保护的 WebSocket 增加 model_settings 消费，不把凭证写入聊天 prompt／历史。回执只有配置元信息、密钥存在标记及版本。保存前校验原会话、原模型和版本，执行中拒绝修改；源模型名变化或旧版本回执需重新核对，避免误改连接。重复名称拒绝覆盖其他预设。
- config 将页面设置原子写入 config_dir()/web-models.json，不重写人工维护的 TOML。连接参数覆盖同名配置，新名称保留原预设；保存默认模型供下次启动。高级请求参数保留，统一1M／800k口径不在每个JSON模型条目重新配置。
- 新密钥用 Windows 当前用户 DPAPI 加密后写入JSON，不进入命令行或明文文件；每次新凭证独立命名，其他会话的旧模型对象仍绑定原地址与原凭证名。OpenAI兼容Provider的密钥缓存在保存后重载，当前Session通过原set_model接入；保存本身不请求模型。新密钥误填服务URL会在加密／落盘前被拒绝。
- 模型设置作用于当前会话下一次请求；草稿设置更新草稿而不更改其来源标签。已有后台任务的不可变配置不改绑、不重跑；后台会话配置变化仍沿原指纹检查。私人的web-models.json和临时文件已加入.gitignore，check-ignore实际命中；未执行Git写操作。
- 新密钥安全存储当前仅支持Windows用户DPAPI；没有新增依赖或为其他平台采用明文降级。测试外未验证服务商兼容性，修改模型名不会自动推断其他厂商特有参数。

## 定向测试

使用Windows、项目.venv和本次新临时目录，仅虚构密钥和MockTransport，不读真实用户配置。经自动审批执行：

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_web_model_settings.py -q --basetemp=.local/test-tmp/model-settings-api-20261117-a -p no:cacheprovider
```

实际 **3 passed in 0.88s**。三个用例覆盖：本机密文保存与重新加载、默认模型及高级参数保持，下一次真正构造的HTTP地址／Authorization／model正文；密钥留空保留、执行中／过期／字段无效时拒绝和原子替换失败保持旧文件／旧运行模型、临时文件清理；无效令牌和不可信Origin无法建立设置WebSocket连接。

最后将已有“API Key不能填写URL”规则补到保存前，同一失败保护用例增加相应输入后单项复核：

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_web_model_settings.py::test_busy_stale_invalid_and_failed_save_keep_original -q --basetemp=.local/test-tmp/model-settings-validation-20261117-a -p no:cacheprovider
```

实际 **1 passed in 0.72s**，属于上述同一个用例的重跑，不增加独立用例数。两次都有现有Starlette TestClient/httpx弃用警告，没有为消除警告安装或修改依赖。reviewer发现同一校验重复两次后已去重，行为不变，按建议不重复测试；最终修正为resolved／ship。相关Diff检查通过，未运行全量或V1测试。

## 实际浏览器

```powershell
& ./.venv/Scripts/python.exe -B -m tests.v2.background_browser_fixture --root D:/My/MO-Harness/.local/test-tmp/model-settings-browser-20261117-a
```

服务为 `http://127.0.0.1:61180`，Provider为本机受控HTTP/SSE；所有配置、密文、转录及Write产物在本次临时目录。

1. 通过工作区菜单齿轮进入弹窗，正确显示当前process-fixture及原URL；API Key值为空、password类型，提示已配置，焦点在模型名。
2. 改名configured-fixture、Base URL增加/v1并填写虚构新密钥，保存后当前State和顶部模型名立即更新；关闭／重开及页面reload保持，密钥字段仍为空。第二次保存留空继续保留原密钥。
3. 独立新Python进程读取相同临时文件，确认默认模型、URL、解密后密钥匹配，落盘文件不含测试明文，模型JSON不包含独立context_window覆盖；只输出匹配布尔值，没有输出密钥或密文。
4. 保存后发送一次实际普通聊天请求，经本机Provider完成Write审批及后续回复，共两次模型请求；产物为“独立进程已保存的正文”。执行中打开设置，保存按钮禁用；没有中途替换活动连接。
5. 草稿中另存draft-configured-fixture后，草稿选择和模型头更新，来源t1仍为configured-fixture；没有额外模型请求。显示／隐藏新输入正常，Esc关闭清空密钥、焦点回nav-settings。
6. 初次Tab到最后控件后曾进入浏览器工具栏；已加明确首尾边界，实际验证正向Tab由保存到关闭、Shift+Tab返回保存，重新捕获稳定截图。浅色1440×950／深色900×800无横向溢出；最终仅既有three.min.js404，无新控制台异常。

截图：[菜单齿轮](../../.playwright-mcp/model-settings-gear.png)、[浅色最终弹窗](../../.playwright-mcp/model-settings-dialog-final-light.png)、[深色最终弹窗](../../.playwright-mcp/model-settings-dialog-final-dark.png)。初始检查截图和工具记录保留。finish reviewer完整范围ship，随后重复校验修正的窄复核resolved／ship。文档按当前明确产品行为最小同步，不改全局主题。

夹具停止并正常退出0，浏览器已关闭；用户实际工作台未重启。首次加载新服务端消息需重启一次工作台，之后编辑模型设置无需再次重启。真实远程Provider／MCP、其他Windows用户解密、其他平台及既有后台任务更改后的恢复不在本次验收范围。

## 后续修正：全部模型列表与独立保存

用户进一步明确要求设置中显示顶部下拉列表的全部模型，不能只编辑当前一个。本节记录同一设置模块的后续修正，以上单模型实现及原始验证保留为历史，不新建进度里程碑。

- 弹窗改为840px两列：左侧按同一注册表显示全部模型，编辑选中和“使用中”分别标识；右侧仍为三个原字段。数量来自服务端，不硬编码为用户截图中的8项。
- server按所选source_model读取注册表；“保存配置”仅更新所选连接，不切换会话或修改下次默认。“保存并使用”才显式切换及设置默认。config新增make_default参数复用原加密及原子保存；旧调用默认行为兼容。
- 客户端切项前确认未保存内容，取消确认保持输入；新密钥不跨项保留。读取模型仅返回元信息，applied仅在明确保存并应用后为true。旧后端缺active_model字段时禁用编辑并提示重启，防止旧服务忽略新的保存语义。

### 本次实际验证

```powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_web_model_settings.py -q --basetemp=.local/test-tmp/model-settings-list-20261117-a -p no:cacheprovider
```

实际 **4 passed in 1.00s**，新增一个独立用例验证非当前项读取／保存、默认项和活动会话保持、忙碌中允许保存但拒绝切换、明确使用后才改变当前和默认。随后给只读回执补充applied=false断言，仅复核原有请求验证用例，实际 **1 passed in 0.82s**；这是同一用例重跑，不计为第五个独立用例。现有TestClient弃用警告保留，未改依赖。

浏览器复用既有夹具，命令为：

```powershell
& ./.venv/Scripts/python.exe -B -m tests.v2.background_browser_fixture --root D:/My/MO-Harness/.local/test-tmp/model-settings-list-browser-20261117-a
```

实际地址 `http://127.0.0.1:61256`：

1. 此夹具配置为根表6模型及process-fixture，设置列表与该服务下拉框的7项名称、顺序逐一相同。首次驱动错误硬断言至少8项导致检查失败，随后改为与实际下拉框逐项比较；没有为凑数量添加业务模型或伪造列表。用户真实配置为8项时按同样数据源展示8项。
2. 在glm-5.3填写本机受控Base URL和虚构密钥后仅保存配置，活动模型／顶部选择／“使用中”仍为process-fixture，模型请求为0。
3. 未保存名称切项时取消确认保留原输入，确认后读取另一项；回到glm-5.3仍为此前保存URL，密钥为空且提示已配置。
4. 明确保存并使用glm-5.3后，顶部模型和“使用中”同步变化；后续真实本机Provider两次请求完成Write审批和正确产物。刷新后选中glm-5.3；新进程读取保存模型／默认项正确，文件仍无测试明文密钥。
5. 新会话草稿中选process-fixture，仅保存时草稿保持glm-5.3；保存并使用后仅草稿改为process-fixture，来源t1仍为glm-5.3。没有增加模型请求。
6. Tab／Shift+Tab仍在关闭和保存边界循环，浅色1440×950／深色900×800稳定后截图，无横向溢出。控制台仅既有three.min.js404。测试服务正常停止退出0，浏览器关闭；未操作用户实际服务。

最终截图：[全部模型浅色](../../.playwright-mcp/model-settings-all-models-final-light.png)、[全部模型深色](../../.playwright-mcp/model-settings-all-models-final-dark.png)。用户纠正后已进行fresh完整范围review，disposition为ship，无实质修复。PRODUCT／DESIGN／README最小同步新的列表和保存语义，原配色、密钥保护及后台任务配置边界保持。相关Diff检查通过，未运行全量或无关测试。
