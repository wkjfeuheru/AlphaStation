import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.application.conversations.rules import bind_attachments
from finance_multiagent.application.conversations.rules import idempotency_identity
from finance_multiagent.application.conversations.rules import request_fingerprint


def test_idempotency_header_wins_over_client_message_id():
    key = idempotency_identity("header-key", "client-key")
    assert key == "header-key"


def test_client_message_id_is_accepted_when_header_is_absent():
    assert idempotency_identity(None, "client-key") == "client-key"


def test_message_without_either_identity_is_rejected():
    with pytest.raises(DomainError) as caught:
        idempotency_identity("  ", None)
    assert caught.value.code == "invalid_argument"


def test_same_payload_keeps_one_fingerprint_and_a_different_body_does_not():
    first = request_fingerprint("查询茅台", ["file_a"], [])
    assert request_fingerprint("查询茅台", ["file_a"], []) == first
    assert request_fingerprint("查询茅台 ", ["file_a"], []) != first
    assert request_fingerprint("查询茅台", ["file_b"], []) != first


def test_attachment_binding_fixes_file_id_and_hash_for_active_workspace_files():
    bound = bind_attachments(
        ["file_a", "file_b"],
        {
            "file_a": {"workspace_id": "ws_1", "sha256": "a" * 64, "active": True},
            "file_b": {"workspace_id": "ws_1", "sha256": "b" * 64, "active": True},
        },
        "ws_1",
    )
    assert bound == [
        {"file_id": "file_a", "sha256": "a" * 64},
        {"file_id": "file_b", "sha256": "b" * 64},
    ]


def test_attachment_from_another_workspace_or_removed_file_is_rejected():
    known = {"file_a": {"workspace_id": "ws_other", "sha256": "a" * 64, "active": True}}
    with pytest.raises(DomainError) as caught:
        bind_attachments(["file_a"], known, "ws_1")
    assert caught.value.code == "not_found"
    removed = {"file_a": {"workspace_id": "ws_1", "sha256": "a" * 64, "active": False}}
    with pytest.raises(DomainError) as caught:
        bind_attachments(["file_a"], removed, "ws_1")
    assert caught.value.code == "not_found"
