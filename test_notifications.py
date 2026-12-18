import pytest
import json
from datetime import datetime
from app import app
import db
import auth
from notify import notify

@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as client:
        with app.app_context():
            # Setup DB
            db.init_db()
            # Clean
            conn = db.connect()
            conn.execute("DELETE FROM users")
            conn.execute("DELETE FROM notifications")
            conn.commit()
            # Add users
            auth.ensure_demo_users(conn)
            conn.commit()
            conn.close()
        yield client

def login(client, username, password):
    res = client.post('/api/auth/login', json={"username": username, "password": password})
    assert res.status_code == 200
    return res.json["csrf_token"]

def test_freeze_request_notifies_supervisors(client):
    csrf = login(client, "analyst1", "password")
    
    # Create a case and request a freeze
    with app.app_context():
        conn = db.connect()
        # Create a dummy case payload
        case = {
            "case_id": "CASE-0001",
            "status": "Open",
            "opened_at": datetime.now().isoformat(),
            "victim": {"account_id": "2061010000001", "name": "Test", "branch_name": "Accra", "class_name": "Personal"},
            "summary": {"disputed_amount": 1000, "held_in_gcb": 0, "exited_gcb": 0, "secured_amount": 0},
            "nodes": [{"account_id": "2061010000001", "risk_level": "VICTIM", "estimated_held": 0}, {"account_id": "2061010000002", "risk_level": "HIGH", "estimated_held": 1000, "legitimate_business": False}],
            "timeline": []
        }
        db.create_case(conn, case)
        conn.commit()
        conn.close()
    
    res = client.post('/api/cases/CASE-0001/freeze-request', 
                      json={"account_id": "2061010000002", "hold_amount": 1000},
                      headers={"X-CSRF-Token": csrf})
    assert res.status_code == 200
    
    with app.app_context():
        conn = db.connect()
        rows = conn.execute("SELECT * FROM notifications WHERE kind='freeze_request'").fetchall()
        assert len(rows) > 0
        assert rows[0]["recipient_role"] == "supervisor"
        assert "New freeze request on CASE-0001" in rows[0]["message"]
        conn.close()

def test_unauthorized_read(client):
    csrf1 = login(client, "analyst1", "password")
    
    with app.app_context():
        conn = db.connect()
        notify(conn, recipient_username="supervisor1", kind="test", message="Secret message")
        conn.commit()
        conn.close()
    
    # Login as analyst2 and try to read supervisor1's notification
    client.post('/api/auth/logout', headers={"X-CSRF-Token": csrf1})
    csrf2 = login(client, "analyst2", "password")
    
    res = client.post('/api/notifications/read', 
                      json={"ids": [1]},
                      headers={"X-CSRF-Token": csrf2})
    assert res.status_code == 200 # Should succeed but only affect own items (none)
    
    with app.app_context():
        conn = db.connect()
        row = conn.execute("SELECT read_at FROM notifications WHERE id=1").fetchone()
        assert row["read_at"] is None # Still unread
        conn.close()
