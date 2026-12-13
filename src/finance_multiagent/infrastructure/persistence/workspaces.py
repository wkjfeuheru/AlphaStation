CONSTRAINT = "uq_workspaces_name"

DUPLICATE_SQL = """
SELECT name, array_agg(id::text ORDER BY created_at, id)
FROM workspaces
GROUP BY name
HAVING count(*) > 1
ORDER BY name
"""


def format_duplicate_workspace_names(rows):
    if not rows:
        return None
    parts = []
    for name, ids in rows:
        shown = ids if isinstance(ids, str) else ", ".join(str(item) for item in ids)
        parts.append(f"{name} -> {shown}")
    return "; ".join(parts)


def is_workspace_name_conflict(error):
    orig = getattr(error, "orig", error)
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    return name == CONSTRAINT or CONSTRAINT in str(error)
