import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend import main

PROJECT = "https://test-project.supabase.co"
PUBLIC_KEY = "sb_publishable_test"
NANDINI = "00000000-0000-0000-0000-000000000001"
MRUNAL = "00000000-0000-0000-0000-000000000002"
OTHER = "00000000-0000-0000-0000-000000000003"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def bearer(name):
    return {"Authorization": f"Bearer {name}-token"}


@pytest.fixture
def hosted(workspace_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("NOVACART_DATABASE_URL", "configured-for-tests")
    monkeypatch.setenv("NOVACART_SUPABASE_URL", PROJECT)
    monkeypatch.setenv("NOVACART_SUPABASE_PUBLISHABLE_KEY", PUBLIC_KEY)
    monkeypatch.setenv("NOVACART_PUBLISHER_IDS", f"{NANDINI},{MRUNAL}")
    monkeypatch.setenv("NOVACART_DELIVERY_MODEL_DIR", str(tmp_path / "models"))
    monkeypatch.setattr(main, "engine", workspace_engine)
    monkeypatch.setattr(main, "Session", sessionmaker(workspace_engine))
    real_client = httpx.AsyncClient

    def get_user(request):
        assert request.method == "GET" and str(request.url) == PROJECT + "/auth/v1/user"
        assert request.headers["apikey"] == PUBLIC_KEY
        token = request.headers["authorization"]
        if token == "Bearer outage-token":
            raise httpx.ConnectError("Auth service unavailable", request=request)
        users = {
            "Bearer nandini-token": {"id": NANDINI, "email": "nandini@example.test"},
            "Bearer mrunal-token": {"id": MRUNAL, "email": "mrunal@example.test"},
            "Bearer other-token": {"id": OTHER, "email": "nandini@example.test",
                                   "user_metadata": {"id": NANDINI, "role": "admin"}},
            "Bearer anonymous-token": {"id": NANDINI, "is_anonymous": True, "email": ""},
        }
        return httpx.Response(200, json=users[token]) if token in users else httpx.Response(401)

    monkeypatch.setattr(main.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(get_user), **kwargs))
    return lambda: TestClient(main.app, base_url="https://127.0.0.1", client=("127.0.0.1", 50000))


def batch(client, headers, stage, *, invalid=False):
    filenames = ("synthetic_order_analysis.csv", "synthetic_dispatch.csv", "synthetic_feedback.csv")
    contents = [(EXAMPLES / name).read_bytes() for name in filenames]
    if invalid:
        contents[-1] = b'"unterminated'
    files = [("files", (name, data, "text/csv")) for name, data in zip(filenames, contents)]
    manifest = {"items": [{"kind": kind, "mode": "update"} for kind in ("order_analytics", "dispatch", "feedback")]}
    return client.post(f"/api/datasets/batch/{stage}", headers=headers,
                       files=files, data={"manifest": json.dumps(manifest)})


def test_private_workspace_requires_verified_allowlisted_accounts(hosted, monkeypatch):
    with hosted() as client:
        config = client.get("/api/auth/config")
        assert config.json() == {"mode": "private", "url": PROJECT, "publishable_key": PUBLIC_KEY}
        assert config.headers["cache-control"] == "no-store"
        for name, ident in (("nandini", NANDINI), ("mrunal", MRUNAL)):
            assert client.get("/api/auth/me", headers=bearer(name)).json()["id"] == ident
        admin_header = {"x-workspace-role": "admin"}
        for headers, status in ((admin_header, 401), (bearer("expired"), 401), (bearer("shared-code"), 401),
                                ({**admin_header, **bearer("other")}, 403), (bearer("anonymous"), 403),
                                (bearer("outage"), 503)):
            assert batch(client, headers, "preview").status_code == status
            assert batch(client, headers, "confirm").status_code == status
            assert client.post("/api/imports/confirm", headers=headers).status_code == status
            assert client.patch("/api/tickets/private", headers=headers, json={"status": "Resolved"}).status_code == status
            assert client.delete("/api/datasets/private?confirmed=true", headers=headers).status_code == status
            for path in ("/publication", "/overview", "/orders", "/tickets", "/customers", "/order-tracking",
                         "/evaluation", "/imports", "/reports/pdf", "/reports/complaints", "/reports/analytics"):
                blocked = client.get("/api" + path, headers=headers)
                assert blocked.status_code == status and blocked.headers["cache-control"] == "no-store"
            assert client.post("/api/assistant", headers=headers, json={"question": "Show complaints"}).status_code == status
        assert client.get("/api/imports", headers=bearer("nandini")).json() == []
        monkeypatch.setenv("NOVACART_PUBLISHER_IDS", MRUNAL)
        assert client.get("/api/overview", headers=bearer("nandini")).status_code == 403
        assert client.get("/api/overview", headers=bearer("mrunal")).status_code == 200


def test_named_users_publish_and_share_one_persistent_batch(hosted, workspace_engine):
    nandini, mrunal = bearer("nandini"), bearer("mrunal")
    with hosted() as client:
        before = client.get("/api/publication", headers=nandini).json()
        preview = batch(client, nandini, "preview")
        assert preview.status_code == 200
        assert [item["kind"] for item in preview.json()["files"]] == ["order_analytics", "dispatch", "feedback"]
        assert all(not item["errors"] and item["ready"] for item in preview.json()["files"])
        assert batch(client, nandini, "confirm", invalid=True).status_code == 422
        assert client.get("/api/publication", headers=mrunal).json() == before
        assert client.get("/api/imports", headers=mrunal).json() == []
        assert batch(client, nandini, "confirm").json() == {"imported": 8, "files": [3, 2, 3]}
        published = client.get("/api/publication", headers=mrunal).json()
        assert published["version"] != before["version"]
        assert (published["orders"], published["feedback"], published["complaints"]) == (3, 3, 2)
        assert {item["batch_id"] for item in client.get("/api/imports", headers=nandini).json()} == {published["version"]}
        assert batch(client, mrunal, "confirm").status_code == 409
        response = client.post("/api/datasets/batch/confirm", headers=mrunal, data={
            "manifest": json.dumps({"items": [{"kind": "feedback", "mode": "update"}]})
        }, files={"files": ("mrunal.csv", "feedback_id,order_id,text,complaint\nSECOND,MVP-ORDER-01,Charged twice,yes\n")})
        assert response.json() == {"imported": 1, "files": [1]}
        published = client.get("/api/publication", headers=nandini).json()

    workspace_engine.dispose()
    with hosted() as restarted:
        def get(path):
            response = restarted.get("/api" + path, headers=nandini)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            return response

        assert get("/publication").json() == published
        overview = get("/overview").json()
        assert (overview["orders"], overview["feedback"], overview["complaints"]) == (3, 4, 3)
        assert len(get("/orders").json()["items"]) == 3
        assert get("/tickets").json()["total"] == 3
        assert get("/tickets/SECOND").json()["category"] == "Billing or refund"
        assert len(get("/customers/MVP-C01").json()["orders"]) == 1
        assert get("/order-tracking?order_id=MVP-ORDER-01").json()["complaint_count"] == 3
        answer = restarted.post("/api/assistant", headers=mrunal, json={"question": "Show complaints about billing"}).json()
        assert answer["publication"] == published["version"]
        assert {"MVP-F02", "SECOND"} <= {entry["feedback_id"] for entry in answer["evidence"]}
        assert "complaints,,3" in get("/reports/analytics").text
        assert "SECOND" in get("/reports/complaints").text
        assert get("/reports/pdf").content.startswith(b"%PDF")
        assert restarted.get("/api/reports/complaints").status_code == 401
