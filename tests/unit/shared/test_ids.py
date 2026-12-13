from uuid import UUID

import pytest

from finance_multiagent.shared.ids import decode_id
from finance_multiagent.shared.ids import encode_id
from finance_multiagent.shared.ids import new_uuid


def test_new_uuid_is_version_7():
    value = new_uuid()
    assert value.version == 7
    assert value.variant == "specified in RFC 4122"


def test_round_trip_workspace_and_file_prefixes():
    value = UUID("019a0000-0000-7000-8000-0000000000ab")
    assert encode_id("ws", value) == "ws_019a00000000700080000000000000ab"
    assert decode_id("ws", "ws_019a00000000700080000000000000ab") == value
    assert encode_id("file", value) == "file_019a00000000700080000000000000ab"
    assert decode_id("file", "file_019a00000000700080000000000000ab") == value


def test_local_user_uses_stable_public_id():
    from finance_multiagent.shared.ids import LOCAL_USER_ID

    assert encode_id("us", LOCAL_USER_ID) == "us_local"
    assert decode_id("us", "us_local") == LOCAL_USER_ID


def test_wrong_prefix_is_rejected():
    with pytest.raises(ValueError):
        decode_id("ws", "th_019a00000000700080000000000000ab")
