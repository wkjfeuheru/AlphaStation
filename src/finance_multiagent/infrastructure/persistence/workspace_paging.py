"""Transitional SQL keyset; moves with workspace persistence in R5."""
from sqlalchemy import Integer, cast

def pinned_activity_keyset(pin, activity, ident):
    from finance_multiagent.infrastructure.persistence.models.models import Workspace
    pin_i = 1 if pin else 0
    pinned_i = cast(Workspace.pinned, Integer)
    return (
        (pinned_i < pin_i)
        | ((pinned_i == pin_i) & (Workspace.last_activity_at < activity))
        | ((pinned_i == pin_i) & (Workspace.last_activity_at == activity) & (Workspace.id < ident))
    )
