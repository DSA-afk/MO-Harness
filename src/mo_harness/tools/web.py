"""WebFetch 和 WebSearch。

WebFetch 以文本返回页面；没有第二个模型做摘要，因此 prompt 仅告诉
转录阅读者获取页面的原因。回环或私有网络地址默认拒绝，除非设置允许：
获取的页面可能携带指令，而本地服务无需登录。

WebSearch 无需账户：它读取 DuckDuckGo 的纯 HTML 结果页面。
设置 BRAVE_API_KEY 后改用 Brave 搜索 API。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from mo_harness.tools.base import Tool, ToolContext, ToolResult

# 保留冻结原版的请求标识、字节上限、重定向上限与请求超时。
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) agentforge-harness/0.1"
MAX_BYTES = 5_000_000
MAX_REDIRECTS = 5
FETCH_TIMEOUT = 30.0

SKIPPED_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "main", "aside", "nav", "br", "tr",
    "table", "ul", "ol", "pre", "blockquote", "form", "figure", "hr", "dl", "dt", "dd",
}  # fmt: skip
HEADINGS = {
    "h1": "# ",
    "h2": "## ",
    "h3": "### ",
    "h4": "#### ",
    "h5": "##### ",
    "h6": "###### ",
}



class PageText(HTMLParser):
    """将 HTML 转为可读文本，保留标题、列表项和链接目标。"""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url

        # parts 保存正文片段；其余状态记录忽略区域、标题、预格式和链接。
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False
        self._pre = 0
        self._links: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "title":
            self._in_title = True

        # 忽略区域按嵌套计数处理，其内部不生成正文结构。
        if tag in SKIPPED_TAGS:
            self._skip += 1
        if self._skip:
            return

        # 将 HTML 的主要结构转换为换行、Markdown 标题和列表标记。
        if tag in HEADINGS:
            self.parts.append("\n\n" + HEADINGS[tag])
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

        if tag == "pre":
            self._pre += 1

        if tag == "a":
            href = dict(attrs).get("href") or ""
            keep = href and not href.startswith(("#", "javascript:", "mailto:"))
            self._links.append(urljoin(self.base_url, href) if keep else "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

        if tag in SKIPPED_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return

        if tag == "pre":
            self._pre = max(0, self._pre - 1)

        # 链接文字结束后附加绝对地址；过滤掉的链接只保留文字。
        if tag == "a" and self._links:
            href = self._links.pop()
            if href:
                self.parts.append(f" ({href})")

        if tag in HEADINGS or tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        # 页面标题单独保存，不重复拼入正文。
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return

        # pre 内保留原始空白，普通文本将连续空白合并为空格。
        self.parts.append(data if self._pre else re.sub(r"\s+", " ", data))


    def text(self) -> str:
        # 最后统一清理行边空白，并将过多空行压缩为一个空行。
        joined = "".join(self.parts)
        joined = re.sub(r"[ \t]+\n", "\n", joined)
        joined = re.sub(r"\n[ \t]+", "\n", joined)
        return re.sub(r"\n{3,}", "\n\n", joined).strip()


def html_to_text(html: str, base_url: str) -> tuple[str, str]:
    # 输入完整 HTML 与当前 URL，输出页面标题和转换后的正文。
    parser = PageText(base_url)
    parser.feed(html)
    parser.close()
    return parser.title.strip(), parser.text()



async def _addresses(host: str):
    """一次解析产生本跳可连接的实际地址；无法解析时拒绝请求。"""
    try:
        return [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        infos = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM), FETCH_TIMEOUT,
        )
        return [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]


def _public(address):
    mapped = getattr(address, "ipv4_mapped", None)
    actual = mapped or address
    return actual.is_global and not actual.is_multicast and not actual.is_reserved


async def private_address(host: str) -> bool:
    try:
        answers = await _addresses(host)
    except (OSError, ValueError):
        return True
    return not answers or not all(_public(a) for a in answers)


async def _fixed_request(request: httpx.Request):
    """固定搜索端点也要核验最终连接地址。此客户端一次只请求一个已声明的源。"""
    origin = request.url
    host = origin.raw_host.decode("ascii")
    answers = await _addresses(host)
    if not answers or not all(_public(a) for a in answers):
        raise httpx.ConnectError("搜索端点未解析到可允许的公网地址", request=request)
    request.url = origin.copy_with(host=str(answers[0]))
    request.extensions["sni_hostname"] = host


class WebFetch(Tool):
    name = "WebFetch"
    description = (
        "获取 URL 并以文本返回内容（HTML 会转换，JSON 和纯文本原样返回）。"
        "prompt 用于说明希望在页面上查找什么。"
        "本地和私有网络地址会被拒绝。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "prompt": {
                "type": "string",
                "description": "希望在页面上查找的内容",
            },
        },
        "required": ["url"],
    }

    def __init__(
        self,
        allow_private: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # transport 是受控网络测试的注入边界。
        self.allow_private = allow_private
        self.transport = transport

    async def run(self, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 缺少协议时补 https；prompt 不参与抓取或额外模型调用。
        url = str(tool_input["url"]).strip()
        if "://" not in url:
            url = "https://" + url

        try:
            for _ in range(MAX_REDIRECTS + 1):
                parts = urlsplit(url)
                if parts.scheme not in ("http", "https") or not parts.hostname:
                    return ToolResult(f"不是 http(s) URL：{url}", True)
                origin = httpx.URL(url)
                if origin.userinfo:
                    return ToolResult("获取失败：URL 不能携带认证信息", True)
                destination = origin
                extensions = {}
                if not self.allow_private:
                    # 使用 HTTP 客户端解析的同一主机，同时固定 TCP 地址、Host 和 TLS 名称。
                    host = origin.raw_host.decode("ascii")
                    answers = await _addresses(host)
                    if not answers or not all(_public(a) for a in answers):
                        return ToolResult(
                            f"已拒绝：{host} 是本地或私有地址"
                            "（可通过 settings.toml 中的 web_allow_private 解除限制）", True,
                        )
                    destination = origin.copy_with(host=str(answers[0]))
                    extensions["sni_hostname"] = host
                # 每跳独立连接，避免同 IP 不同域名共享 TLS、Cookie 或代理解析。
                async with httpx.AsyncClient(
                    transport=self.transport, trust_env=False, timeout=FETCH_TIMEOUT,
                    headers={"User-Agent": USER_AGENT, "Host": origin.netloc.decode("ascii")},
                ) as client, client.stream("GET", destination, extensions=extensions) as response:
                    if response.is_redirect and response.headers.get("location"):
                        url = urljoin(str(origin), response.headers["location"])
                        continue
                    body = bytearray()
                    async for piece in response.aiter_bytes():
                        remaining = MAX_BYTES - len(body)
                        body.extend(piece[:remaining])
                        if len(piece) > remaining:
                            break
                    return self._render(url, response, bytes(body), ctx)
            return ToolResult(f"重定向超过 {MAX_REDIRECTS} 次，最后地址：{url}", True)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
            return ToolResult(f"获取失败：{type(exc).__name__}: {exc}", True)

    def _render(
        self,
        url: str,
        response: httpx.Response,
        body: bytes,
        ctx: ToolContext,
    ) -> ToolResult:
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()

        # HTTP 错误响应仍保留正文，用 is_error 标记失败。
        failed = response.status_code >= 400
        head = (
            f"URL: {url}\n"
            f"状态码: {response.status_code}\n"
            f"Content-Type: {kind or '未知'}\n"
        )
        textual = (
            kind.startswith("text/")
            or kind.endswith(("json", "xml", "javascript"))
            or not kind
        )

        # 非文本响应只返回元信息和已读取的字节数。
        if not textual:
            return ToolResult(
                f"{head}\n[{len(body):,} 字节的 {kind} 内容；不作为文本展示]",
                failed,
            )

        text = body.decode(response.encoding or "utf-8", errors="replace")
        if "html" in kind or (not kind and "<html" in text[:2000].lower()):
            title, text = html_to_text(text, url)
            if title:
                head += f"标题: {title}\n"

        # 文本结果交给 ToolContext.cap，超长完整内容按既定契约落盘。
        return ToolResult(ctx.cap(f"{head}\n{text}"), failed)


class WebSearch(Tool):
    name = "WebSearch"
    description = (
        "搜索网页，返回包含标题、URL 和摘要的编号结果列表。"
        "随后可对某个结果调用 WebFetch 阅读正文。"
    )
    input_schema = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {
                "type": "integer",
                "description": "1 至 20，默认 8",
            },
        },
        "required": ["query"],
    }
    read_only = True

    def __init__(
        self,
        brave_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # 显式非空参数优先，否则读取既定环境变量。
        self.brave_key = brave_key or os.environ.get("BRAVE_API_KEY", "")
        self.transport = transport

    async def run(
        self, tool_input: dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        query = str(tool_input["query"]).strip()
        if not query:
            return ToolResult("搜索词为空", True)

        # 保留原版零值回退默认值，以及 1 至 20 的上下限。
        limit = max(1, min(int(tool_input.get("max_results") or 8), 20))

        async with httpx.AsyncClient(
            transport=self.transport,
            headers={"User-Agent": USER_AGENT},
            timeout=FETCH_TIMEOUT,
            follow_redirects=False,  # 搜索凭证和查询只发送到固定后端。
            event_hooks={"request": [_fixed_request]},
            trust_env=False,
        ) as client:
            try:
                # 有密钥使用 Brave，否则使用 DuckDuckGo；不增加失败切换后端。
                if self.brave_key:
                    results = await self._brave(client, query, limit)
                else:
                    results = await self._duckduckgo(client, query)
            except (httpx.HTTPError, OSError, ValueError) as exc:
                return ToolResult(
                    f"搜索失败：{type(exc).__name__}: {exc}",
                    True,
                )

        if not results:
            return ToolResult(f"未找到相关结果：{query}")

        # 后端统一返回 title/url/snippet，再截取数量并生成编号文本。
        rows = [
            (
                f"{number}. {item['title']}\n"
                f"   {item['url']}\n"
                f"   {item['snippet']}"
            ).rstrip()
            for number, item in enumerate(results[:limit], 1)
        ]
        return ToolResult(ctx.cap("\n".join(rows)))

    async def _brave(
        self, client: httpx.AsyncClient, query: str, limit: int
    ) -> list[dict]:
        response = await client.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": limit},
            headers={
                "X-Subscription-Token": self.brave_key,
                "Accept": "application/json",
            },
        )
        response.raise_for_status()
        items = (response.json().get("web") or {}).get("results") or []

        # 保留标题与地址，去掉摘要中的 HTML 标签。
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": re.sub(
                    r"<[^>]+>", "", item.get("description", "")
                ),
            }
            for item in items
        ]

    async def _duckduckgo(
        self, client: httpx.AsyncClient, query: str
    ) -> list[dict]:
        response = await client.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
        )
        response.raise_for_status()

        # HTML 结果页由专用解析器提取，不调用第二个模型。
        parser = DuckResults()
        parser.feed(response.text)
        return parser.results


class DuckResults(HTMLParser):
    """从结果页提取 result__a 链接和 result__snippet 文本。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._field = ""

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag != "a":
            return

        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()

        # 每个结果链接创建一项，后续文字按当前字段累计。
        if "result__a" in classes:
            self.results.append(
                {
                    "title": "",
                    "url": real_url(attributes.get("href") or ""),
                    "snippet": "",
                }
            )
            self._field = "title"
        elif "result__snippet" in classes and self.results:
            self._field = "snippet"

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._field = ""

    def handle_data(self, data: str) -> None:
        if self._field and self.results:
            self.results[-1][self._field] += data


def real_url(href: str) -> str:
    """DuckDuckGo 用重定向链接包装结果，uddg 保存真实目标地址。"""
    if href.startswith("//"):
        href = "https:" + href

    target = parse_qs(urlsplit(href).query).get("uddg")
    return target[0] if target else href