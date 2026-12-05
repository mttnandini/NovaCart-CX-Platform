from pathlib import Path

import httpx
from sqlalchemy import text

from backend import assistant, main
from test_workflows import ADMIN, client, extract, upload

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def ask(client, question, **filters):
    reply = client.post("/api/assistant", json={"question": question, **filters})
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_gold_style_publish_support_and_exact_order_counts(client):
    orders = (EXAMPLES / "synthetic_order_analysis.csv").read_bytes()
    feedback = (EXAMPLES / "synthetic_feedback.csv").read_bytes()
    assert extract(client, orders, kind="order_analytics").status_code == 200
    assert extract(client, feedback, kind="joined").status_code == 200
    result = ask(client, "How many orders were delivered late?")
    with main.Session() as db:
        expected = db.execute(text("""
            SELECT count(*) FROM orders
            WHERE json_extract(data, '$.outcome_known') = '1' AND json_extract(data, '$.was_late') = '1'
        """)).scalar_one()
    assert result["metrics"][0] == {"label": "Late orders", "value": expected}
    assert result["metrics"][1]["value"] == 2
    assert "extract.csv" in result["sources"]
    assert result["period"] == {"start": "2026-10-03", "end": "2026-10-05"}
    assert ask(client, "Which carrier has the most late deliveries?")["metrics"][3]["label"] == "Sample Parcel"
    assert ask(client, "Which shipping region needs attention?")["metrics"][3]["label"] == "West"
    scoped = ask(client, "How many orders were delivered late?", carrier="Example Freight")
    assert [entry["value"] for entry in scoped["metrics"]] == [0, 1, 0]
    themes = ask(client, "Show complaints about billing")
    assert themes["evidence"][0]["feedback_id"] == "MVP-F02"
    assert themes["evidence"][0]["batch_id"] == themes["publication"]
    assert themes["themes"][0]["label"] == "Billing or refund"
    assert client.get("/api/tickets").json()["total"] == 2
    assert client.get("/api/overview").json()["orders"] == 3
    assert extract(client, feedback, kind="joined").status_code == 409
    assert ask(client, "Show complaints about billing")["publication"] == themes["publication"]


def test_index_failure_rolls_back_data_and_index_then_retry_works(client, monkeypatch):
    assert upload(client, "feedback_id,text,complaint\nOLD,Damaged item,yes\n").status_code == 200
    before = ask(client, "Show complaints about damaged items")
    original = main.publish_index

    def fail_after_write(db, version):
        original(db, version)
        raise RuntimeError("simulated index failure")

    monkeypatch.setattr(main, "publish_index", fail_after_write)
    data = "feedback_id,text,complaint\nNEW,Damaged order,yes\n"
    failure = extract(client, data)
    assert failure.status_code == 503 and "No changes were published" in failure.text
    assert ask(client, "Show complaints about damaged items") == before
    assert client.get("/api/tickets/NEW").status_code == 404
    monkeypatch.setattr(main, "publish_index", original)
    assert extract(client, data).status_code == 200
    updated = ask(client, "Show complaints about damaged items")
    assert {row["feedback_id"] for row in updated["evidence"]} == {"OLD", "NEW"}
    new_source = next(row["id"] for row in client.get("/api/imports").json() if row["filename"] == "extract.csv")
    assert client.delete(f"/api/datasets/{new_source}?confirmed=true", headers=ADMIN).status_code == 200
    assert {row["feedback_id"] for row in ask(client, "Show complaints about damaged items")["evidence"]} == {"OLD"}


def test_model_receives_only_fixed_themes_and_falls_back(client, monkeypatch):
    monkeypatch.setenv("NOVACART_AI_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("NOVACART_LLM_MODEL", "test-model")
    assert upload(client, "feedback_id,text,complaint\nPRIVATE-ID,Damaged item contact person@example.test,yes\n").status_code == 200

    def fake_call(url, **kwargs):
        request = kwargs["json"]
        assert request["store"] is False and "tools" not in request
        assert "person@example.test" not in request["input"] and "PRIVATE-ID" not in request["input"]
        return httpx.Response(200, request=httpx.Request("POST", url), json={"output": [{
            "type": "message", "content": [{"type": "output_text", "text":
                '{"themes":[{"theme":"Damaged item","refs":["E1","E999"]},{"theme":"Late delivery","refs":["E1"]}]}'}]
        }]})

    monkeypatch.setattr(assistant.httpx, "post", fake_call)
    result = ask(client, "Show complaints about damaged items")
    assert result["model_status"] == "OpenAI summary"
    assert [(row["label"], row["refs"]) for row in result["themes"]] == [("Damaged item", ["E1"])]
    assert "person@example.test" not in str(result)

    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("fixture timeout")

    monkeypatch.setattr(assistant.httpx, "post", timeout)
    result = ask(client, "Show complaints about damaged items")
    assert result["method"] == "Published data and local retrieval"
    assert "unavailable" in result["model_status"]
    assert client.get("/api/overview").status_code == 200


def test_remote_role_header_cannot_publish_or_read_private_data(client, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("NOVACART_ADMIN_TOKEN", raising=False)
    assert upload(client).status_code == 403
    assert client.get("/api/tickets", headers=ADMIN).status_code == 403
    assert client.post("/api/assistant", json={"question": "top complaints"}).status_code == 403
    monkeypatch.setenv("NOVACART_ADMIN_TOKEN", "test-workspace-token")
    assert upload(client).status_code == 403
    assert upload(client, headers={"Authorization": "Bearer test-workspace-token"}).status_code == 200


def test_unsupported_calculation_is_not_substituted_with_overall_count(client):
    assert upload(client).status_code == 200
    result = ask(client, "How many late delivery complaints?")
    assert result["metrics"] == []
    assert "cannot calculate" in result["answer"]
