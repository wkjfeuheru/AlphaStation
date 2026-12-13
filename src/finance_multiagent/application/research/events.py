"""Bind Harness events to the application's existing durable event stream."""
def emit(budget, event):
    from finance_multiagent.harness.capabilities.telemetry.service import EMIT
    from finance_multiagent.harness.runtime.ownership import ROOT_OWNER
    from finance_multiagent.harness.runtime.ownership import TASK_OWNER
    kind = "harness." + event["type"]
    fields = {key: value for key, value in event.items() if key != "type"}
    if budget is not None and budget.plan_id:
        from finance_multiagent.infrastructure.persistence.session import session_factory
        from finance_multiagent.application.research import root_state as root_execution
        from finance_multiagent.application.research import branches as branch_runtime
        with session_factory()() as session:
            if TASK_OWNER.get():
                branch_runtime.guard(session, TASK_OWNER.get(), settle=True)
            elif ROOT_OWNER.get():
                root_execution.guard(session, ROOT_OWNER.get(), cancelling=True)
            else:
                raise PermissionError("research trace requires an execution owner")
            root_execution.emit(session, budget.plan_id, kind, fields)
            session.commit()
    elif EMIT.get():
        EMIT.get()(kind, fields)
