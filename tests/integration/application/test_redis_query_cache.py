import os
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from finance_multiagent.infrastructure.cache.source_cache import SourceCache

pytestmark = pytest.mark.skipif(os.getenv("FMA_S1_TEST") != "1", reason="isolated Redis required")


def test_coalesce_lru_and_expiry():
    ws = uuid4()
    def fetch(key):
        cache = SourceCache(capacity=2)
        with cache.acquire(ws, key) as slot:
            if slot.owner:
                time.sleep(.035)
                cache.store(ws, key, slot, {"expires_ms":int(time.time()*1000)+1200})
            return slot.state
    with ThreadPoolExecutor(5) as pool:
        assert list(pool.map(fetch, ["a"]*5)).count("miss") == 1
    assert [fetch(k) for k in ["b","a","c","b"]] == ["miss","hit","miss","miss"]
    time.sleep(1.3)
    assert fetch("b") == "miss"


def test_workspace_isolation_and_stale_lease_cannot_overwrite():
    cache = SourceCache(lease_ms=50)
    first, other = uuid4(), uuid4()
    with cache.acquire(first,"key") as old:
        time.sleep(.08)
        with cache.acquire(first,"key") as current:
            expires = int(time.time()*1000)+3000
            assert cache.store(first,"key",current,{"expires_ms":expires,"value":"current"}) == 0
            assert cache.store(first,"key",old,{"expires_ms":expires,"value":"stale"}) == -1
    with cache.acquire(first,"key") as hit:
        assert hit.entry["value"] == "current"
    with cache.acquire(other,"key") as miss:
        assert miss.owner and miss.entry is None


def test_cache_error_is_visible_to_the_caller_and_does_not_mask_source_errors():
    from unittest.mock import MagicMock
    from redis.exceptions import ConnectionError
    redis = MagicMock()
    redis.return_value.__enter__.return_value.eval.side_effect = ConnectionError("unavailable")
    cache = SourceCache(client_factory=redis)
    with pytest.raises(ConnectionError, match="admission unavailable"):
        with cache.acquire(uuid4(), "key") as slot:
            assert slot.state=="unavailable"
            raise ConnectionError("admission unavailable")
