"""业务异常与登录态异常。

服务层只抛 BusinessError（中文提示 + HTTP 状态码），
由 main.py 的异常处理器决定最终形态：
  - JSON 请求        -> {"ok": false, "message": ...}
  - 表单 POST 失败   -> 回跳来源页 + 顶部提示（避免用户丢失已填内容）
  - 普通页面 GET     -> 渲染错误页
"""


class BusinessError(Exception):
    def __init__(self, message, status=400, hint=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.hint = hint


class AuthRequired(Exception):
    """未登录访问受限页面：跳转登录页，并记住原始地址。"""

    def __init__(self, next_url="/"):
        super().__init__("需要登录")
        self.next_url = next_url
