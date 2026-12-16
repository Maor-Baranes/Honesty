import pytest

from app import create_app, db
from app.models import Match, utcnow
from datetime import timedelta


@pytest.fixture()
def client():
    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "JWT_SECRET_KEY": "test-secret-key-with-at-least-thirty-two-bytes",
        "SECRET_KEY": "test-secret-key-with-at-least-thirty-two-bytes",
    })
    with app.app_context():
        db.create_all()
        yield app.test_client()
        db.session.remove()
        db.drop_all()


def create_user(client, email):
    response = client.post("/api/auth/register", json={
        "email": email, "password": "correct-horse-battery", "name": email.split("@")[0]
    })
    assert response.status_code == 201, response.get_json()
    data = response.get_json()
    return data["user_id"], {"Authorization": f"Bearer {data['access_token']}"}


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"


def test_mutual_like_counts_as_one_interest(client):
    a_id, a = create_user(client, "a@example.com")
    b_id, b = create_user(client, "b@example.com")

    first = client.post("/api/interactions", headers=a, json={
        "target_id": b_id, "action": "like"
    })
    assert first.status_code == 201
    assert first.get_json()["match"] is None
    incoming = client.get("/api/likes/incoming", headers=b)
    assert len(incoming.get_json()["likes"]) == 1

    second = client.post("/api/interactions", headers=b, json={
        "target_id": a_id, "action": "like"
    })
    assert second.status_code == 201
    assert second.get_json()["match"]["id"]

    me = client.get("/api/me", headers=b).get_json()
    assert me["incoming_interests"] == 1
    assert client.get("/api/likes/incoming", headers=b).get_json()["likes"] == []
    matches = client.get("/api/matches", headers=b).get_json()["matches"]
    assert len(matches) == 1


def test_five_interest_cap_blocks_sixth_incoming_like(client):
    target_id, _ = create_user(client, "target@example.com")
    actors = [
        create_user(client, f"actor{i}@example.com")
        for i in range(6)
    ]

    for actor_id, headers in actors[:5]:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201

    response = client.post("/api/interactions", headers=actors[5][1], json={
        "target_id": target_id, "action": "like"
    })
    assert response.status_code == 409
    assert "limit of 5" in response.get_json()["error"]


def test_rejecting_incoming_like_frees_slot_and_allows_sixth_like(client):
    target_id, target = create_user(client, "target-reject@example.com")
    actors = [create_user(client, f"reject-actor{i}@example.com") for i in range(6)]

    swipe_ids = []
    for actor_id, headers in actors[:5]:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201

    incoming = client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    assert len(incoming) == 5
    rejected_id = incoming[0]["swipe_id"]
    rejected = client.post(f"/api/likes/incoming/{rejected_id}/reject", headers=target, json={})
    assert rejected.status_code == 200
    assert rejected.get_json()["incoming_interests"] == 4

    remaining = client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    assert len(remaining) == 4
    sixth = client.post("/api/interactions", headers=actors[5][1], json={
        "target_id": target_id, "action": "like"
    })
    assert sixth.status_code == 201
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5

    duplicate = client.post(f"/api/likes/incoming/{rejected_id}/reject", headers=target, json={})
    assert duplicate.status_code == 404


def test_message_requires_a_match_and_expires_after_48_hours(client):
    a_id, a = create_user(client, "sender@example.com")
    b_id, b = create_user(client, "receiver@example.com")
    outsider_id, outsider = create_user(client, "outsider@example.com")

    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    result = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = result.get_json()["match"]["id"]

    sent = client.post(f"/api/matches/{match_id}/messages", headers=a,
                       json={"body": "Hello"})
    assert sent.status_code == 201
    received = client.get(f"/api/matches/{match_id}/messages", headers=b)
    assert received.status_code == 200
    assert received.get_json()["messages"][0]["body"] == "Hello"

    forbidden = client.get(f"/api/matches/{match_id}/messages", headers=outsider)
    assert forbidden.status_code == 404

    with client.application.app_context():
        match = db.session.get(Match, match_id)
        match.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()

    expired = client.get(f"/api/matches/{match_id}/messages", headers=a)
    assert expired.status_code == 410
