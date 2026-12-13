"""Explicit event consumers; unknown work must stay retryable in the outbox."""
class EventRouter:
    def __init__(self, handlers):
        self.handlers = dict(handlers)

    def deliver(self, session, event):
        handler = self.handlers.get(event.topic)
        if handler is None:
            raise ValueError("unregistered event topic: " + event.topic)
        return handler(session, event)
