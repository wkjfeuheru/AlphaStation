"""Per-run semantic recall with authorization and revision revalidation on every model call."""
class MemoryService:
    def __init__(self, resolve_scope, recall, refresh):
        self.resolve_scope, self.recall_values, self.refresh = resolve_scope, recall, refresh
        self.cached = None

    def recall(self, context):
        workspace, actor, query, plan = self.resolve_scope(context)
        if self.cached is None:
            self.cached = self.recall_values(workspace, actor, query, plan)
        return self.refresh(workspace, actor, self.cached)
