"""Demo mode stand-ins (app/core/demo.py): they must behave like the Azure SDK subset we use."""

from app.core.demo import (
    FakeCosmosContainer,
    FakeSearchClient,
    extractive_answer,
)
from app.services.rag import build_search_filter


def test_search_respects_category_filter():
    client = FakeSearchClient()
    client.upload_documents(
        [
            {"id": "a_0", "content": "Net income was $10.9M this quarter.", "document_category": "finance"},
            {"id": "b_0", "content": "Employees may work remotely four days a week.", "document_category": "general"},
        ]
    )
    hits = client.search(search_text="net income quarter", filter=build_search_filter(["general"]), top=5)
    assert [h["id"] for h in hits] == []
    hits = client.search(search_text="net income quarter", filter=build_search_filter(["general", "finance"]), top=5)
    assert [h["id"] for h in hits] == ["a_0"]
    assert client.search(search_text="*", filter=build_search_filter([]), top=5) == []


def test_cosmos_query_shapes_and_paging():
    container = FakeCosmosContainer("user_id")
    for i in range(5):
        container.create_item({"id": str(i), "user_id": "u1" if i < 3 else "u2", "timestamp": f"2026-01-0{i + 1}"})
    rows = list(
        container.query_items(
            "SELECT * FROM c WHERE c.user_id = @user_id ORDER BY c.timestamp DESC",
            parameters=[{"name": "@user_id", "value": "u1"}],
        )
    )
    assert [r["id"] for r in rows] == ["2", "1", "0"]

    pages = container.query_items("SELECT * FROM c ORDER BY c.timestamp DESC", max_item_count=2).by_page()
    first = list(next(pages))
    assert [r["id"] for r in first] == ["4", "3"]
    assert pages.continuation_token == "2"


def test_extractive_answer_cites_and_refuses():
    context = "### [1] policy.txt\nEmployees may work remotely up to four days per week. Lunch is at noon."
    answer = extractive_answer("How many days per week can employees work remotely?", context)
    assert "four days per week" in answer and "[1]" in answer
    assert extractive_answer("What was net income?", context) == "I don't have enough information to answer that."
