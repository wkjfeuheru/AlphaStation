"""Versioned task corrections. This module never dispatches a replacement agent."""
from copy import deepcopy
from finance_multiagent.infrastructure.persistence.models.models import Task
from finance_multiagent.infrastructure.persistence.models.orchestration import Dependency
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.ids import new_uuid
from finance_multiagent.shared.clock import now
from finance_multiagent.harness.runtime.tasks import TERMINAL
from finance_multiagent.application.research import plans


def replace_terminal(session, task_id, reason):
    target = session.get(Task, task_id)
    if not target:
        raise DomainError('resource_not_found', '任务不存在')
    plan = plans.locked(session, target.plan_id)
    if plan.runtime_version != 2 or target.status not in TERMINAL or not str(reason).strip():
        raise DomainError('state_conflict', '只能为根执行运行时的终态任务创建有原因的替代任务')
    rows = {t.id: t for t in plans.task_rows(session, plan)}
    edges = plans.edges(session, plan)
    affected, pending = set(), [target.id]
    while pending:
        ident = pending.pop()
        if ident in affected:
            continue
        affected.add(ident)
        pending.extend(e.to_task_id for e in edges if e.from_task_id == ident)
    if any(rows[i].status in {'RUNNING', 'CANCELLING', 'RECOVERING'} for i in affected):
        raise DomainError('state_conflict', '受影响执行须先在持久边界停止')
    plan.plan_version += 1
    mapping = {}
    for ident in sorted(affected, key=str):
        old = rows[ident]
        if old.status not in TERMINAL:
            old.task_version += 1
            old.status, old.waiting_reason = 'PENDING', None
            continue
        key = old.task_key[:40] + '_' + new_uuid().hex
        new = plans.entry_task(session, plan, {'task_key': key, 'kind': old.kind, 'profile': old.profile,
            'brief': deepcopy(old.brief), 'tool_grant': deepcopy(old.tool_grant),
            'outputs_spec': deepcopy(old.outputs_spec), 'input_bindings': deepcopy(old.input_bindings),
            **({'skill': old.skill_binding['name'], 'fingerprint': old.skill_binding['fingerprint']}
               if old.skill_binding else {})})
        new.logical_step_id = old.logical_step_id or old.id
        new.replaces_task_id, new.correction_reason = old.id, str(reason)
        new.skill_binding = deepcopy(old.skill_binding)
        session.add(new)
        mapping[old.id] = new
    session.flush()
    for edge in edges:
        if edge.from_task_id not in mapping and edge.to_task_id not in mapping:
            continue
        edge.active = False
        session.add(Dependency(plan_id=plan.id, from_task_id=mapping[edge.from_task_id].id if edge.from_task_id in mapping else edge.from_task_id,
            to_task_id=mapping[edge.to_task_id].id if edge.to_task_id in mapping else edge.to_task_id,
            active=True, plan_version=plan.plan_version))
    keys = {rows[old].task_key: new.task_key for old, new in mapping.items()}
    for ident in affected:
        row = mapping.get(ident, rows[ident])
        bindings = deepcopy(row.input_bindings)
        for binding in bindings.values():
            if isinstance(binding, dict):
                if binding.get('task_key') in keys:
                    binding['task_key'] = keys[binding['task_key']]
                producer = binding.get('producer_task_id')
                for old, new in mapping.items():
                    if producer == str(old):
                        binding['producer_task_id'], binding['producer_version'] = str(new.id), new.task_version
        row.input_bindings, row.updated_at = bindings, now()
    plans.event(session, plan, 'task.replaced', {'task_id': str(target.id),
        'replacement_task_id': str(mapping[target.id].id), 'reason': str(reason), 'plan_version': plan.plan_version})
    return mapping[target.id]
