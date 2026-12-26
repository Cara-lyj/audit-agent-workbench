"""Web 接口层：HTTP 路由、会话治理与静态页面。

本层只做请求解析与响应组装，业务能力来自 agent / cases / client / laws / db。
统一服务入口为 scripts/serve.py。
"""
