from fastapi.testclient import TestClient

def test_get_items_count(client: TestClient):
    client.post('/items', json={'name': 'Widget', 'price_cents': 100})
    res = client.get('/items/count')
    assert res.status_code == 200
    assert res.json() == {'count': 1}