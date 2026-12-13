from finance_multiagent.harness.tools.adapter import CallableTool
from finance_multiagent.harness.tools.catalog import ToolCatalog


def test_catalog_filters_with_injected_application_policy():
    tools = [CallableTool(name, name, {}, lambda _: {}) for name in ("files_read", "read", "vendor::artifact.read")]
    assert set(ToolCatalog(lambda: tools).entries()) == {"files_read", "read", "vendor__artifact_read"}
    from finance_multiagent.application.compat.tools import tool_available
    assert set(ToolCatalog(lambda: tools, eligible=tool_available).entries()) == {"read"}
