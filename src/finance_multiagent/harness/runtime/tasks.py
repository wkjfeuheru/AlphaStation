"""State transitions shared by research roots and task scheduling."""
from finance_multiagent.shared.errors import DomainError

TERMINAL = frozenset({'SUCCEEDED', 'FAILED', 'CANCELLED'})
TASK_TRANSITIONS = {
    'PENDING': {'READY', 'WAITING', 'FAILED', 'CANCELLING'},
    'READY': {'PENDING', 'RUNNING', 'WAITING', 'FAILED', 'CANCELLING'},
    'RUNNING': {'WAITING', 'RECOVERING', 'SUCCEEDED', 'FAILED', 'CANCELLING'},
    'WAITING': {'READY', 'PENDING', 'FAILED', 'CANCELLING'},
    'RECOVERING': {'READY', 'WAITING', 'FAILED', 'CANCELLING'},
    'CANCELLING': {'CANCELLED'},
}
ROOT_TRANSITIONS = {
    'PENDING': {'RUNNING', 'WAITING', 'FAILED', 'CANCELLING'},
    'RUNNING': {'WAITING', 'RECOVERING', 'SUCCEEDED', 'FAILED', 'CANCELLING'},
    'WAITING': {'RUNNING', 'PENDING', 'RECOVERING', 'FAILED', 'CANCELLING'},
    'RECOVERING': {'PENDING', 'WAITING', 'FAILED', 'CANCELLING'},
    'CANCELLING': {'CANCELLED'},
}


def check_transition(previous, following, *, root=False):
    if previous in TERMINAL and following == previous:
        return
    allowed = ROOT_TRANSITIONS if root else TASK_TRANSITIONS
    if following not in allowed.get(previous, set()):
        raise DomainError('state_conflict', f'非法执行状态转换：{previous} -> {following}')
