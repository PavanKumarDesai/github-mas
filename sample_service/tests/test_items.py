from fastapi.testclient import TestClient


def test_health(client: TestClient):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_create_and_get_item(client: TestClient):
    created = client.post(
        "/items",
        json={"name": "Widget", "description": "Blue widget", "price_cents": 1299},
    )
    assert created.status_code == 201
    data = created.json()
    assert data["name"] == "Widget"
    assert data["price_cents"] == 1299
    assert data["in_stock"] is True

    fetched = client.get(f"/items/{data['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == data["id"]


def test_list_items_filter(client: TestClient):
    client.post("/items", json={"name": "InStock", "price_cents": 100, "in_stock": True})
    client.post("/items", json={"name": "OutOfStock", "price_cents": 200, "in_stock": False})

    in_stock = client.get("/items", params={"in_stock": True}).json()
    assert [i["name"] for i in in_stock] == ["InStock"]

    out_of_stock = client.get("/items", params={"in_stock": False}).json()
    assert [i["name"] for i in out_of_stock] == ["OutOfStock"]


def test_update_and_delete_item(client: TestClient):
    item_id = client.post("/items", json={"name": "Old", "price_cents": 500}).json()["id"]

    updated = client.patch(f"/items/{item_id}", json={"name": "New", "price_cents": 750})
    assert updated.status_code == 200
    assert updated.json()["name"] == "New"
    assert updated.json()["price_cents"] == 750

    deleted = client.delete(f"/items/{item_id}")
    assert deleted.status_code == 204

    missing = client.get(f"/items/{item_id}")
    assert missing.status_code == 404


def test_get_items_count(client: TestClient):
    client.post("/items", json={"name": "Widget", "price_cents": 100})
    res = client.get("/items/count")
    assert res.status_code == 200
    assert res.json() == {'count': 1}
