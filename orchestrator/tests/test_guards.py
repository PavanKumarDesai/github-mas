from mas.agents.qa import (
    MAX_QA_TESTS,
    MIN_QA_TESTS,
    append_new_tests,
    count_test_functions,
    is_qa_test_error,
)


def test_append_new_tests_preserves_existing_and_dedupes_imports():
    existing = """from fastapi.testclient import TestClient


def test_existing(client: TestClient):
    assert client.get("/health").status_code == 200
"""
    incoming = """from fastapi.testclient import TestClient
import json


def test_existing(client: TestClient):
    assert False  # must NOT overwrite existing test


def test_new_count(client: TestClient):
    assert client.get("/items/count").status_code == 200
"""
    merged = append_new_tests(existing, incoming)
    assert "def test_existing" in merged
    assert "assert False" not in merged
    assert "def test_new_count" in merged
    assert merged.count("from fastapi.testclient import TestClient") == 1
    assert "import json" in merged


def test_qa_test_count_bounds():
    assert MIN_QA_TESTS == 1
    assert MAX_QA_TESTS == 5


def test_count_test_functions_detects_empty_file():
    source = """
from pydantic import BaseModel

class ItemRead(BaseModel):
    id: int
"""
    assert count_test_functions(source) == 0


def test_count_test_functions_counts_sync_and_async_tests():
    source = """
def helper():
    pass

def test_search():
    assert True

async def test_search_async():
    assert True
"""
    assert count_test_functions(source) == 2


def test_is_qa_test_error_distinguishes_setup_errors_from_assertions():
    setup_err = (
        "ERROR at setup of test_items_search\n"
        "'test_items_search' requested an async fixture 'client'\n"
        "ERROR tests/test_mas_qa.py::test_items_search"
    )
    assert is_qa_test_error(setup_err, "", ["tests/test_mas_qa.py"]) is True

    assertion_fail = (
        "FAILED tests/test_mas_qa.py::test_items_search - AssertionError: assert 4 == 1"
    )
    assert is_qa_test_error(assertion_fail, "", ["tests/test_mas_qa.py"]) is False
