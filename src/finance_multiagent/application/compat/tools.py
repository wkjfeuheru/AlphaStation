"""Historical tool retirement policy applied at the application boundary."""
RETIRED = frozenset({"files_read", "artifact_read", "artifact.read", "evidence.read", "evidence_read",
                     "files.read", "provenance_read", "artifact_write", "artifact.write", "python.execute", "py_exec", "tool_call"})



def tool_available(tool):
    return not (tool.name in RETIRED or tool.name.split("::")[-1] in RETIRED
                or tool.name.endswith("__files_read"))
