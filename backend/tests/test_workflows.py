from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.workflow import Workflow


def test_list_workflows_initially_empty(client: TestClient) -> None:
    response = client.get("/api/workflows")
    assert response.status_code == 200
    assert response.json() == []


def test_list_workflows_returns_persisted_records(
    client: TestClient, db_session: Session
) -> None:
    wf = Workflow(
        name="Pricing Audit",
        description="Audit public pricing tiers",
        category="Data Extraction",
        schedule="On-Demand",
        estimated_duration="~45s",
        prompt_template="Extract enterprise pricing tiers.",
        steps_json=[
            {
                "id": "s1",
                "title": "Open Page",
                "actionType": "navigate",
                "instruction": "Navigate to pricing page.",
            }
        ],
    )
    db_session.add(wf)
    db_session.commit()

    response = client.get("/api/workflows")
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1
    assert items[0]["name"] == "Pricing Audit"
    assert items[0]["estimatedDuration"] == "~45s"
    assert len(items[0]["steps"]) == 1
