"""Qdrant adapter for immutable, versioned memory payloads."""
import os
from uuid import UUID

import httpx

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.shared.errors import require


class Vectors:
    def __init__(self, collection):
        require(collection.startswith("fma_memory_") and all(c.isalnum() or c in "_-" for c in collection),
                "memory_unavailable", "无效的记忆集合配置")
        self.path = "/collections/" + collection

    def call(self, method, path="", *, body=None, missing=False, create=False):
        try:
            root = os.getenv("FMA_QDRANT_URL", "http://qdrant:6333").rstrip("/")
            key = os.getenv("FMA_QDRANT_API_KEY")
            with httpx.Client(timeout=httpx.Timeout(3, connect=1), trust_env=False, follow_redirects=False) as client:
                response = client.request(method, root + self.path + path, json=body,
                                          headers={"api-key":key} if key else None)
            if missing and response.status_code == 404:
                return None
            if create and response.status_code == 409:
                return None
            response.raise_for_status()
            return response.json()["result"]
        except (httpx.HTTPError, ValueError, KeyError):
            raise DomainError("memory_unavailable", "Qdrant 记忆暂不可用", retryable=True) from None

    def ensure(self, size):
        collection = self.call("GET", missing=True)
        if collection is None:
            self.call("PUT", body={"vectors":{"size":size,"distance":"Cosine"}}, create=True)
            collection = self.call("GET")
        try:
            params = collection["config"]["params"]["vectors"]
            require(params["size"] == size and params["distance"] == "Cosine",
                    "memory_unavailable", "记忆集合向量维度或距离不匹配")
        except (KeyError, TypeError):
            raise DomainError("memory_unavailable", "Qdrant 集合配置不匹配") from None

    def publish(self, point, vector, payload):
        self.ensure(len(vector))
        self.call("PUT", "/points?wait=true&ordering=strong",
                  body={"points":[{"id":str(point),"vector":vector,"payload":payload}]})
        stored = self.read(point)
        require(stored == payload, "memory_unavailable", "Qdrant 发布内容尚未通过核验")

    def read(self, point):
        result = self.call("GET", f"/points/{UUID(str(point))}", missing=True)
        return result.get("payload") if result else None

    def delete_logical(self, workspace, logical):
        self.call("POST", "/points/delete?wait=true&ordering=strong", body={"filter": {"must": [
            {"key": "workspace_id", "match": {"value": str(UUID(str(workspace)))}},
            {"key": "logical_id", "match": {"value": str(UUID(str(logical)))}}]}}, missing=True)

    def read_many(self, ids):
        rows = self.call("POST", "/points", body={"ids": [str(key) for key in ids],
                         "with_payload": True, "with_vector": False}, missing=True)
        return {row["id"]: row.get("payload") or {} for row in rows or ()}

    def query(self, vector, workspace, ids):
        if not ids:
            return []
        result = self.call("POST", "/points/query", body={
            "query":vector, "limit":8, "with_payload":True, "with_vector":False,
            "filter":{"must":[{"key":"workspace_id","match":{"value":str(workspace)}},
                              {"has_id":[str(point) for point in ids]}]}
        }, missing=True)
        return result.get("points", []) if result else []
