import json
import pytest
import app.services.llm_service as llm_service
from app.services.llm_service import generate_sql_query


def _mock_groq(monkeypatch, content: str):
    class MockMessage:
        def __init__(self, c: str):
            self.content = c

    class MockChoice:
        def __init__(self, c: str):
            self.message = MockMessage(c)

    class MockResponse:
        def __init__(self, c: str):
            self.choices = [MockChoice(c)]

    class MockCompletions:
        def create(self, *args, **kwargs):
            return MockResponse(content)

    class MockChat:
        def __init__(self):
            self.completions = MockCompletions()

    class MockGroqClient:
        def __init__(self, *args, **kwargs):
            self.chat = MockChat()

    monkeypatch.setattr(llm_service, "Groq", MockGroqClient)
    llm_service._QUERY_CACHE.clear()


def test_llm_service_valid_query(monkeypatch):
    _mock_groq(
        monkeypatch,
        json.dumps({
            "sql": "SELECT COUNT(*) AS out_of_stock_count FROM products WHERE stock_quantity = 0;",
            "explanation": "Counts out of stock products.",
        }),
    )

    prompt, sql = generate_sql_query("how many products are out of stock")
    assert prompt == "how many products are out of stock"
    assert "SELECT" in sql.upper()
    assert "products" in sql.lower()


def test_llm_service_unanswerable_query(monkeypatch):
    _mock_groq(
        monkeypatch,
        json.dumps({"sql": "NO_VALID_QUERY", "explanation": "Cannot map request."}),
    )

    with pytest.raises(ValueError) as exc_info:
        generate_sql_query("show me the weather forecast")

    assert "I couldn't map that request to the available data" in str(exc_info.value)


def test_llm_service_data_manipulation_rejected(monkeypatch):
    _mock_groq(
        monkeypatch,
        json.dumps({"sql": "DELETE FROM customers;", "explanation": "Deletes all customers."}),
    )

    with pytest.raises(ValueError) as exc_info:
        generate_sql_query("delete all customers")

    assert "safety validation" in str(exc_info.value).lower() or "read-only" in str(exc_info.value).lower()


def test_llm_service_api_failure_handling(monkeypatch):
    class FailCompletions:
        def create(self, *args, **kwargs):
            raise RuntimeError("API Connection Error")

    class FailChat:
        def __init__(self):
            self.completions = FailCompletions()

    class FailGroq:
        def __init__(self, *args, **kwargs):
            self.chat = FailChat()

    monkeypatch.setattr(llm_service, "Groq", FailGroq)
    llm_service._QUERY_CACHE.clear()

    with pytest.raises(ValueError) as exc_info:
        generate_sql_query("show me all products")

    assert "SQL generation service is temporarily unavailable. Please try again." in str(exc_info.value)
