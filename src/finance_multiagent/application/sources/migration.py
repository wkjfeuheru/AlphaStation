"""Explicit, transactional retirement of active connectors; never rewrite evidence."""
import argparse
import hashlib
import json
import os

from sqlalchemy import text

from finance_multiagent.application.sources.iwencai import RETIRED_SOURCES
from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.operations.release import _state
from finance_multiagent.application.research.roles import catalog

PATTERN = '(' + '|'.join(sorted(RETIRED_SOURCES)) + ')'
HISTORY = ('workspaces', 'threads', 'turns', 'plans', 'tasks', 'task_runs', 'plan_runs',
           'artifacts', 'files', 'provenance_records', 'evidence_items', 'source_usage_policies',
           'provenance_access', 'result_versions', 'tool_invocations', 'subagent_dispatches')


def inventory(session):
    plans = session.execute(text("""SELECT p.id::text FROM plans p
        WHERE coalesce(p.execution_status, upper(p.status)) NOT IN ('SUCCEEDED','COMPLETED','FAILED','CANCELLED')
        AND (to_jsonb(p)::text ~ :pattern OR EXISTS (
            SELECT 1 FROM tasks t WHERE t.plan_id=p.id AND to_jsonb(t)::text ~ :pattern)
            OR EXISTS (SELECT 1 FROM plan_runs r WHERE r.plan_id=p.id
                AND to_jsonb(r.effective_grant)::text ~ :pattern))
        ORDER BY p.id LIMIT 101"""), {'pattern': PATTERN}).scalars().all()
    dispatches = []
    roles = catalog()
    for row in session.execute(text("""SELECT d.task_id::text, d.role_id, d.role_fingerprint
            FROM subagent_dispatches d JOIN tasks t ON t.id=d.task_id
            WHERE t.status NOT IN ('SUCCEEDED','FAILED','CANCELLED')""")).mappings():
        if row.role_id not in roles or row.role_fingerprint != roles[row.role_id].fingerprint:
            dispatches.append(row.task_id)
    connectors = session.execute(text('SELECT name FROM connectors WHERE name = ANY(:names) ORDER BY name'),
                                 {'names': sorted(RETIRED_SOURCES)}).scalars().all()
    calls = session.execute(text("""SELECT id::text FROM tool_invocations
        WHERE split_part(tool, '::', 1) = ANY(:names) AND status NOT IN ('succeeded','failed','cancelled')
        ORDER BY id LIMIT 101"""), {'names': sorted(RETIRED_SOURCES)}).scalars().all()
    return {'retired_connectors': connectors, 'affected_plans': plans,
            'affected_role_tasks': sorted(set(dispatches)), 'unresolved_calls': calls,
            'real_data_validation': 'pending'}


def fingerprints(session):
    result = {}
    for table in HISTORY:
        checksum = hashlib.sha256(); count = 0
        key = {'provenance_access': 'provenance_id', 'subagent_dispatches': 'task_id'}.get(table, 'id')
        for value in session.execute(text(f'SELECT to_jsonb(t)::text FROM {table} t ORDER BY {key}')).scalars():
            checksum.update(value.encode()); checksum.update(b'\n'); count += 1
        result[table] = {'rows': count, 'sha256': checksum.hexdigest()}
    return result


def apply(session):
    if os.getenv('FMA_RELEASE_CONTROL') != '1' or _state(session, exclusive=True).mode != 'sealed':
        raise DomainError('state_conflict', '切换前须启用发布控制并封闭新研究准入')
    # Locks also protect installations where old processes lack release-control checks.
    session.execute(text('LOCK TABLE connectors, ' + ', '.join(HISTORY) + ' IN SHARE ROW EXCLUSIVE MODE'))
    report = inventory(session)
    if report['affected_plans'] or report['affected_role_tasks'] or report['unresolved_calls']:
        raise DomainError('state_conflict', '仍有依赖旧工具或角色版本的任务，须逐项确认续跑', report)
    before = fingerprints(session)
    removed = session.execute(text('DELETE FROM connectors WHERE name = ANY(:names) RETURNING name'),
                              {'names': sorted(RETIRED_SOURCES)}).scalars().all()
    after = fingerprints(session)
    if before != after:
        raise DomainError('contract_violation', '历史业务数据校验失败，须回滚事务')
    return {**report, 'removed': sorted(removed), 'history_unchanged': True, 'fingerprints': after}


def main():
    from finance_multiagent.infrastructure.persistence.session import session_factory
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='requires sealed admission; otherwise read-only inventory')
    args = parser.parse_args()
    with session_factory()() as session:
        result = apply(session) if args.apply else inventory(session)
        if args.apply:
            session.commit()
        print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
