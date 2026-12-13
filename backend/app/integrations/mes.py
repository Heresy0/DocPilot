"""Legacy response exceptions. No upstream client is registered."""


class MESError(RuntimeError):
    status_code = 502
    error_code = "mes_invalid_response"
    message = "业务来源返回的数据无法验证。"

    def __init__(self):
        super().__init__(self.message)


class MESContextChanged(MESError):
    status_code = 409
    error_code = "mes_context_changed"
    message = "工单记录已变化，请重新查询并开始新对话。"
