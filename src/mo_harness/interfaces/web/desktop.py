"""Windows 桌面展示外壳；只负责窗口，不接管 Session、权限或 WebSocket。"""

from __future__ import annotations

import sys
from urllib.parse import urlsplit

from mo_harness.interfaces.web.frontend import frontend_directory


class WindowControls:
    """只向当前本地页面开放三个窗口动作及窗口状态读取。"""

    def __init__(self, url: str) -> None:
        self._origin = urlsplit(url)
        self._window = None
        self._maximized = False

    def _current_window(self):
        # 页面离开本次本地服务时不允许继续调用原生窗口桥。
        if self._window is None:
            raise RuntimeError("桌面窗口尚未就绪")
        current = urlsplit(self._window.get_current_url() or "")
        if (current.scheme, current.netloc, current.path) != (
            self._origin.scheme, self._origin.netloc, self._origin.path
        ):
            raise RuntimeError("当前页面不可操作桌面窗口")
        return self._window

    def get_state(self) -> dict[str, bool]:
        self._current_window()
        return {"maximized": self._maximized}

    def minimize(self) -> None:
        self._current_window().minimize()

    def toggle_maximize(self) -> dict[str, bool]:
        window = self._current_window()
        if self._maximized:
            window.restore()
        else:
            window.maximize()
        return {"maximized": self._maximized}

    def close(self) -> None:
        # 销毁原生窗口后桌面进程退出，启动它的工作台据此收尾。
        self._current_window().destroy()

    def _publish(self, maximized: bool) -> None:
        self._maximized = maximized
        if self._window is not None:
            value = "true" if maximized else "false"
            self._window.evaluate_js(f"window.moDesktopState?.({value})")

    def _on_maximized(self) -> None:
        self._publish(True)

    def _on_restored(self) -> None:
        self._publish(False)


def main() -> None:
    """由 Web 启动器传入带片段令牌的本地 URL；依赖仅在桌面进程导入。"""
    if sys.platform != "win32" or len(sys.argv) != 2:
        raise SystemExit("桌面外壳仅接受一个 Windows 本地 Web 地址")
    url = sys.argv[1]
    target = urlsplit(url)
    if (target.scheme != "http" or target.hostname != "127.0.0.1"
            or target.port is None or target.path != "/" or target.username or target.password):
        raise SystemExit("桌面外壳只允许打开本机 MO-Harness 页面")

    import webview

    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["ALLOW_DOWNLOADS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    controls = WindowControls(url)
    window = webview.create_window(
        "MO-Harness", url, js_api=controls, width=1280, height=840,
        min_size=(760, 560), frameless=True, easy_drag=False,
        shadow=True, resizable=True, text_select=True, background_color="#ffffff",
    )
    controls._window = window
    window.events.maximized += controls._on_maximized
    window.events.restored += controls._on_restored
    # 沿用本机 WebView2，无额外浏览器下载；会话数据仍由原 Web 服务负责。
    # 窗口／任务栏使用同一 MO 图标；按模块定位资源，避免启动目录改变后丢失。
    icon = frontend_directory() / "app-icon.ico"
    webview.start(gui="edgechromium", private_mode=True, icon=str(icon))


if __name__ == "__main__":
    main()
