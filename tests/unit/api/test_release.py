import pytest
from fastapi.testclient import TestClient

from finance_multiagent.main import app


def test_authenticated_mode_requires_session(monkeypatch):
    monkeypatch.setenv("FMA_AUTH_MODE", "account")
    assert TestClient(app).get("/api/v1/search?q=a").status_code == 401


@pytest.mark.parametrize("kind", ["etl", "factor", "backtest"])
def test_p0_job_submission_has_no_side_effects(kind):
    response = TestClient(app).post("/api/v1/jobs", json={"kind": kind, "spec": {}})
    assert response.status_code == 501
    assert response.json()["error"]["code"] == "not_implemented"


def test_search_checks_query_before_database_access():
    from finance_multiagent.api.operations import search
    from finance_multiagent.core.domain import DomainError
    with pytest.raises(DomainError) as error:
        search("x", s=None)
    assert error.value.code == "invalid_argument"



def test_password_hash_and_session_proofs():
    from finance_multiagent.governance.auth import hash_password, verify_password, session_key, csrf

    encoded = hash_password("acceptance passphrase")
    assert verify_password("acceptance passphrase", encoded)
    assert not verify_password("different passphrase", encoded)
    assert not verify_password("local", "local")
    assert csrf("sample") != str(session_key("sample"))

