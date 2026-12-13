"""Host-created execution permit, propagated only during a governed tool call."""
from contextvars import ContextVar

authorized_call = ContextVar("harness_authorized_call", default=None)
