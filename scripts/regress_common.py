"""回归脚本共用的 TestClient：自动携带 CSRF 令牌。

令牌存在服务端会话里，登录/登出会轮换。测试代码不需要为每个 POST 手动拼
隐藏字段：这里在第一次需要时从页面 `<meta name="csrf-token">` 取一次，
之后作为 `X-CSRF-Token` 头带上；登录后再重新取（因为令牌轮换了）。

用法：

    from regress_common import CSRFClient
    with CSRFClient(app, raise_server_exceptions=False) as c:
        c.post("/login", data={...})
"""

import re

from fastapi.testclient import TestClient

TOKEN_RE = re.compile(r'<meta name="csrf-token" content="([^"]+)"')
# 这些路径会重建会话，令牌随之轮换（注册成功会自动登录）
ROTATE_PATHS = ("/login", "/logout", "/register")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS", "TRACE")


class CSRFClient(TestClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._csrf = None

    def refresh_token(self):
        """主动取一次令牌（任何页面都渲染 meta 标签）。"""
        page = super().request("GET", "/login", follow_redirects=True)
        match = TOKEN_RE.search(page.text)
        self._csrf = match.group(1) if match else None
        return self._csrf

    def request(self, method, url, **kwargs):
        unsafe = method.upper() not in SAFE_METHODS
        if unsafe:
            if not self._csrf:
                self.refresh_token()
            headers = dict(kwargs.pop("headers", None) or {})
            headers.setdefault("X-CSRF-Token", self._csrf or "")
            kwargs["headers"] = headers

        response = super().request(method, url, **kwargs)

        if unsafe and str(url).startswith(ROTATE_PATHS):
            self._csrf = None
        return response
