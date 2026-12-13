"""Memory identity and visibility checks, independent of storage providers."""
from datetime import datetime
from uuid import UUID, uuid5, NAMESPACE_URL
from finance_multiagent.shared.clock import now

def _identity(namespace, *parts):
    return uuid5(NAMESPACE_URL, "/".join(("finance-multiagent",namespace,*map(str,parts))))


def _valid(head, point, payload, workspace):
    try:
        until = payload.get("valid_until")
        return bool(head and not head.deleted_at and str(head.point_id)==str(point) and head.workspace_id==workspace
                    and payload["workspace_id"]==str(workspace) and payload["logical_id"]==str(head.logical_id)
                    and payload["revision"]==head.revision and (not until or datetime.fromisoformat(until)>now()))
    except (KeyError,TypeError,ValueError):
        return False


def _logical_id(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _unexpired(until, stamp):
    try:
        return not until or datetime.fromisoformat(until) > stamp
    except (TypeError, ValueError):
        return False


