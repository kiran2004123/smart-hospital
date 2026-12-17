from fastapi.testclient import TestClient
from services.identity.app.main import app

def test_identity_health_and_ready():
    c = TestClient(app)
    assert c.get('/health').status_code == 200
    assert c.get('/ready').status_code == 200
