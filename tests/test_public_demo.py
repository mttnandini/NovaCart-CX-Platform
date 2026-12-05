import os
import subprocess
import sys
from pathlib import Path


def test_public_demo_isolated_and_read_only(tmp_path):
    private_database = tmp_path / "private.sqlite3"
    private_database.write_bytes(b"sentinel")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>Public demo shell</html>", encoding="utf-8")
    env = {
        **os.environ,
        "NOVACART_PUBLIC_DEMO": "1",
        "NOVACART_SQUAD_B_CSV_MODEL": "1",
        "NOVACART_DATABASE_URL": f"sqlite:///{private_database.as_posix()}",
        "NOVACART_SUPABASE_URL": "https://example.supabase.co",
        "NOVACART_SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test",
        "NOVACART_PUBLISHER_IDS": "00000000-0000-0000-0000-000000000001",
        "NOVACART_STATIC_DIR": str(static),
    }
    subprocess.run([sys.executable, "-c", r"""
from fastapi.testclient import TestClient
from backend.main import app

admin = {"x-workspace-role": "admin"}
with TestClient(app) as client:
    assert "Public demo shell" in client.get("/").text
    assert client.get("/api/demo").json() == {"public_demo": True}
    assert client.get("/api/auth/config").json() == {"mode": "demo"}
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/overview").json()["feedback"] == 4
    tracking = client.get("/api/order-tracking", params={"order_id": "DEMO-101"})
    assert tracking.status_code == 200 and tracking.json()["from_csv"] is True
    assert tracking.json()["risk"] is None
    assert client.post("/api/order-tracking", params={"order_id": "DEMO-101"}).status_code == 403
    answer = client.post("/api/assistant", json={"question": "Show complaints about damaged items"}).json()
    assert [record["feedback_id"] for record in answer["evidence"]] == ["DEMO-F3"]
    assert all(item["simulated"] for item in client.get("/api/orders").json()["items"])
    assert client.get("/api/delivery-risk").json()["status"] == "Not configured"
    assert client.get("/api/reports/pdf").content.startswith(b"%PDF")
    assert client.post("/api/test-data?kind=feedback", content=b"feedback_id,text\nTEST-ONLY,Package delayed\n",
                       headers={"Content-Type":"text/csv"}).json()["results"][0]["source"] == "Rules"
    assert client.get("/api/overview").json()["feedback"] == 4
    assert client.get("/api/tickets/TEST-ONLY").status_code == 404
    dispatch = ("order_id,order_date,dispatch_date,carrier,main_category,service_level,shipping_region,"
                "lane_load_ratio,is_first_order,was_late,delivered_date\n"
                "DEMO-SCORE,2025-12-28,2025-12-31,Pinnacle Courier,Furniture,Expedited,Southwest,1.08,1,0,2026-01-01\n"
                "DEMO-COMPARE,2025-12-28,2025-12-31,Pinnacle Courier,Furniture,Expedited,Southwest,1.08,1,1,2026-01-09\n"
                "DEMO-UNKNOWN,2025-12-28,2025-12-31,Unknown,Furniture,Expedited,Southwest,1.08,1,,\n")
    response = client.post("/api/test-data?kind=dispatch", content=dispatch, headers={"Content-Type":"text/csv"})
    assert response.status_code == 200, response.text
    scored = response.json()
    assert scored["scored"] == scored["high_risk"] == 2
    first, second = scored["results"]
    assert first["risk_probability"] == second["risk_probability"]
    assert first["model_version"] == "squad-b-dispatch-2026-12-05"
    assert all(not order["order_id"].startswith("DEMO-SCORE") for order in client.get("/api/orders").json()["items"])
    historical = client.post("/api/test-data?kind=order_analytics",
                             content=b"order_id,outcome_known,was_late\nDEMO-TEST,1,1\n",
                             headers={"Content-Type":"text/csv"}).json()
    assert historical["observed"]["late"] == 1
    assert all(order["order_id"] != "DEMO-TEST" for order in client.get("/api/orders").json()["items"])
    assert client.post("/api/imports/confirm", headers=admin).status_code == 403
    assert client.post("/api/datasets/batch/confirm", headers=admin).status_code == 403
    assert client.post("/api/datasets/batch/confirm", headers={"Authorization": "Bearer publisher-token"}).status_code == 403
    assert client.delete("/api/datasets/demo?confirmed=true", headers=admin).status_code == 403
    assert client.post("/api/delivery-risk", headers=admin).status_code == 403
    assert client.post("/api/evaluation/labels", headers=admin).status_code == 403
    assert client.patch("/api/tickets/DEMO-F1", headers=admin, json={"status":"Resolved"}).status_code == 403
    assert client.put("/api/orders/settings", headers=admin, json={"high_threshold": 0.2}).status_code == 403
    assert client.post("/api/responses/simulate", headers=admin).status_code == 403
    assert client.post("/api/ask", json={"question":"How many complaints?"}).status_code == 200
    assert client.post("/api/responses/draft", json={"ids":["DEMO-F1"]}).status_code == 200
"""], env=env, cwd=Path(__file__).resolve().parents[1], check=True, timeout=30)
    assert private_database.read_bytes() == b"sentinel"
