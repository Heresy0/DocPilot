"""Initial provisioning in a short-lived container on the vector network only."""
import os
from pathlib import Path
from types import SimpleNamespace

import requests

from backend.app.retrieval.milvus_store import MilvusVectorStore


def token(kind):
    return Path(f"/run/secrets/vector_{kind}").read_text("ascii").strip()


def request(operation, **body):
    response = requests.post("http://contract-milvus:19530/v2/vectordb/" + operation, json=body,
                             headers={"Authorization": "Bearer " + token("admin")}, timeout=30)
    result = response.json()
    if response.status_code != 200 or result.get("code") != 0:
        raise RuntimeError(f"Milvus rejected {operation}")
    return result.get("data")


def provision():
    # Collection creation requires Milvus credentials only.
    store = MilvusVectorStore(SimpleNamespace(
        milvus_uri=os.environ["CONTRACT_MILVUS_URI"],
        milvus_collection=os.environ["CONTRACT_MILVUS_COLLECTION"],
        milvus_token=token("admin"), milvus_timeout_seconds=90,
    ))
    store.ensure_collection()
    users = request("users/list")
    roles = request("roles/list")
    for role, privileges in (("read", ()), ("write", ("Upsert",))):
        name, password = token(role).split(":", 1)
        if name not in users:
            request("users/create", userName=name, password=password)
        if name not in roles:
            request("roles/create", roleName=name)
        for privilege in ("CollectionReadOnly", *privileges):
            request("roles/grant_privilege_v2", roleName=name, privilege=privilege,
                    dbName="default", collectionName=os.environ["CONTRACT_MILVUS_COLLECTION"])
        request("users/grant_role", roleName=name, userName=name)
        store.token = token(role)
        store.verify()


if __name__ == "__main__":
    provision()
