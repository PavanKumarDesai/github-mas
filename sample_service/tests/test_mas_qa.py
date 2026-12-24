from fastapi.testclient import TestClient


def test_list_items_search_case_insensitive(client: TestClient):
    client.post(
        "/items",
        json={"name": "Widget", "price_cents": 100}
    )
    res = client.get(
        "/items",
        params={"q": "wid"}
    )
    assert res.status_code == 200
    assert [i["name"].lower() for i in res.json()] == ["widget"]