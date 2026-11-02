"""中文显示标签；线路协议值保持不变。"""

# 键是核心事件或权限系统使用的原始值，值仅用于界面展示。
LABELS = {
    "default": "操作前确认",
    "acceptEdits": "自动接受编辑",
    "bypassPermissions": "跳过权限确认",
    "plan": "规划",
    "done": "已完成",
    "cancelled": "已取消",
    "error": "出错",
    "blocked": "已拦截",
    "stop_blocks_exhausted": "达到修正次数上限",
    "max_requests": "达到请求上限",
    "info": "提示",
    "warn": "注意",
}


def display_label(value: str) -> str:
    # 终端展示模式、通知级别和结束原因时调用。
    # 未收录的值原样返回，避免隐藏调用方提供的信息。
    return LABELS.get(value, value)