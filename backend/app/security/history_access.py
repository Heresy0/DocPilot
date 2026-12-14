"""历史业务记录的访问限制。普通会话永远不能接管有业务绑定的会话。"""
from sqlalchemy import String, cast, exists, func, select

from ..db.business_models import (
    BusinessScopeGrant,
    ConversationBusinessBinding,
    QARunBusinessScope,
)
from ..db.conversation_models import Conversation
from ..db.models import Tenant, User
from ..db.quality_models import QARun


def conversation_binding_exists():
    binding = ConversationBusinessBinding
    return exists(select(binding.conversation_id).where(
        binding.tenant_id == Conversation.tenant_id, binding.conversation_id == Conversation.id))


def _grant_exists(principal, permission):
    grant, binding = BusinessScopeGrant, QARunBusinessScope
    return exists(select(grant.user_id)
        .join(User, (User.tenant_id == grant.tenant_id) & (User.id == grant.user_id))
        .join(Tenant, Tenant.id == User.tenant_id)
        .where(grant.tenant_id == principal.tenant_id, grant.user_id == principal.user_id,
               User.external_subject == principal.external_subject, User.status == "active", Tenant.status == "active",
               grant.tenant_id == binding.tenant_id, grant.source_system_id == binding.source_system_id,
               grant.plant_code == binding.plant_code, grant.permission == permission).correlate(binding))


def run_business_allowed(principal, *, review=False):
    """所有绑定都须满足当前授权。共享审核还须另有审核权限，包括审核自己的记录。"""
    binding = QARunBusinessScope
    rows = select(binding.run_id).where(
        binding.tenant_id == QARun.tenant_id, binding.run_id == QARun.id).correlate(QARun)
    can_review = _grant_exists(principal, "review")
    if not review:
        can_review = (QARun.user_id == principal.user_id) | can_review
    allowed = _grant_exists(principal, "view") & can_review

    # 快照本身不授予权限。标为旧业务的快照缺少绑定时也不能作为普通问答返回。
    version = cast(QARun.snapshot_json["schema_version"].as_string(), String)
    ordinary = ((func.coalesce(version, "") != "3")
                & QARun.snapshot_json["manufacturing"].as_string().is_(None)
                & QARun.response_json["work_order_context"].as_string().is_(None)
                & (func.coalesce(QARun.response_json["business_citations"].as_string(), "[]") == "[]"))
    return (QARun.tenant_id == principal.tenant_id) & (ordinary | exists(rows)) & ~exists(rows.where(~allowed))


def is_business_history(session, run):
    """调用方已经通过 run_business_allowed，剩下的业务记录只允许历史查阅。"""
    binding = QARunBusinessScope
    return session.scalar(select(exists(select(binding.run_id).where(
        binding.tenant_id == run.tenant_id, binding.run_id == run.id))))
