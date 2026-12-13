"""The existing root and branch fences over plain execution snapshots."""
from finance_multiagent.shared.errors import DomainError, require

def check_root(identity, plan, run, *, cancelling, now):
    allowed = {"RUNNING", "CANCELLING"} if cancelling else {"RUNNING"}
    if not run or plan['current_plan_run_id'] != run['id'] or plan['execution_status'] not in allowed or (run['status'] != 'running') or (run['lease_token'] != identity['lease_token']) or (run['lease_epoch'] != identity['lease_epoch']) or (run['resolved_inputs'].get('lease_plan_version', plan['plan_version']) != identity['plan_version']) or (run['expected_plan_version'] != plan['plan_version']) or (not run['lease_expires_at']) or (run['lease_expires_at'] <= now()):
        raise DomainError('stale_execution', '执行权或输入版本已失效')

def check_branch(owner, plan, task, run, *, settle, now):
    active = {"RUNNING", "CANCELLING"} if settle else {"RUNNING"}
    require(task and run and (task['plan_id'] == plan['id']) and (run['task_id'] == task['id']) and (task['current_task_run_id'] == run['id']) and (task['status'] in active) and (run['status'] == 'running') and (run['lease_token'] == owner['lease_token']) and (run['lease_epoch'] == owner['lease_epoch']) and (task['task_version'] == owner['task_version'] == run['task_version']) and run['lease_expires_at'] and (run['lease_expires_at'] > now()), 'stale_execution', '分支执行权已失效')
