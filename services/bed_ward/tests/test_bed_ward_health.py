from fastapi.testclient import TestClient
from services.bed_ward.app.main import app

def test_bed_ward_health_and_ready():
    c = TestClient(app)
    assert c.get('/health').status_code == 200
    assert c.get('/ready').status_code == 200
