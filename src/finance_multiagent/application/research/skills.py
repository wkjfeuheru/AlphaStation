"""Research authorization binding; no generic factory logic."""
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.harness.tools.adapter import ToolOperations

def validate_skill(source, name, fingerprint):
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.harness.runtime.ownership import TASK_OWNER
    owner = TASK_OWNER.get() or ROOT_OWNER.get()
    if not owner:
        # Conversation tools retain their own scope guard and pinned loader.
        ToolOperations(source).invoke("skill_load", {"name": name, "fingerprint": fingerprint})
        return
    from finance_multiagent.infrastructure.persistence.session import session_factory
    from finance_multiagent.application.research.ownership import owned_scope
    from finance_multiagent.application.research.agent_tools import task_scope
    from finance_multiagent.application.research.agent_tools import available_skills
    with session_factory()() as session:
        plan, _, _, _ = owned_scope(session, owner)
        role = "leader"
        if TASK_OWNER.get():
            _, _, _, instance, _, definition = task_scope(session, owner)
            role = definition.id
            if instance.effective_grant["skills"].get(name) != fingerprint:
                raise DomainError("permission_denied", "Skill 不属于当前子任务授权")
        if name not in available_skills(session, plan, [name], role, pins={name: fingerprint}):
            raise DomainError("permission_denied", "Skill 已撤销或版本已改变")

