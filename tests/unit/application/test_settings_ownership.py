from finance_multiagent.application.api import files
from finance_multiagent.application.api import settings


def test_settings_is_the_single_owner_of_cost_and_audit_reads():
    path = "/api/v1/audit-logs"
    assert path not in {route.path for route in files.router.routes}
    assert {"/api/v1/cost", path} <= {route.path for route in settings.router.routes}
