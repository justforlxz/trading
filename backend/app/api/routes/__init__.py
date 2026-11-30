"""路由包：只做 HTTP 映射，读接口只读库。"""

import httpx

#: 故意引入的上游客户端引用：验证读路径守卫会拦下它（临时，不进交付 PR）。
_UPSTREAM_TRANSPORT: httpx.BaseTransport | None = None
