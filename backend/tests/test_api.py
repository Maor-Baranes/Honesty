import base64
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app import create_app, db
from app.models import Block, EmailActionToken, EmailVerification, Match, MatchOutcome, Message, Profile, ProfileImpression, ProfileImpressionBackfill, Report, Swipe, User, VerificationRequest, utcnow
from datetime import timedelta


@pytest.fixture()
def client():
    app = create_app({
        "TESTING": True,
        "RATELIMIT_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": os.getenv("TEST_DATABASE_URL", "sqlite://"),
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


def test_root_health_probe_checks_database(client, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    healthy = client.get("/")
    assert healthy.status_code == 200
    assert healthy.get_json()["database"] == "ok"

    def database_unavailable(*args, **kwargs):
        raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(db.session, "execute", database_unavailable)
    unavailable = client.get("/")
    assert unavailable.status_code == 503
    assert unavailable.get_json()["database"] == "unavailable"


def test_mutual_like_counts_as_one_interest(client):
    a_id, a = create_user(client, "a@example.com")
    b_id, b = create_user(client, "b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")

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
    target_id, target = create_user(client, "target@example.com")
    actors = [
        create_user(client, f"actor{i}@example.com")
        for i in range(6)
    ]
    fillers = [create_user(client, f"actor-filler{i}@example.com") for i in range(5)]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in fillers:
        set_profile(client, headers, "f")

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


def test_ending_a_match_releases_exactly_one_interest_slot(client):
    target_id, target = create_user(client, "end-match-slot-target@example.com")
    actors = [create_user(client, f"end-match-slot-actor{i}@example.com") for i in range(5)]
    fillers = [create_user(client, f"end-match-slot-filler{i}@example.com") for i in range(5)]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in fillers:
        set_profile(client, headers, "f")

    for actor_id, headers in actors:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5

    matched = client.post("/api/interactions", headers=target, json={
        "target_id": actors[0][0], "action": "like"
    })
    assert matched.status_code == 201
    match_id = matched.get_json()["match"]["id"]
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5

    ended = client.post(f"/api/matches/{match_id}/end", headers=target, json={})
    assert ended.status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 4
    assert len(client.get("/api/likes/incoming", headers=target).get_json()["likes"]) == 4


def test_rejecting_incoming_like_frees_slot_and_allows_sixth_like(client):
    target_id, target = create_user(client, "target-reject@example.com")
    actors = [create_user(client, f"reject-actor{i}@example.com") for i in range(6)]
    fillers = [create_user(client, f"reject-filler{i}@example.com") for i in range(5)]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in fillers:
        set_profile(client, headers, "f")

    swipe_ids = []
    for actor_id, headers in actors[:5]:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201

    incoming = client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    assert len(incoming) == 5
    rejected_id = incoming[0]["swipe_id"]
    rejected_sender_id = incoming[0]["profile"]["id"]
    rejected = client.post(f"/api/likes/incoming/{rejected_id}/reject", headers=target, json={})
    assert rejected.status_code == 200
    assert rejected.get_json()["incoming_interests"] == 4
    with client.application.app_context():
        assert ProfileImpression.query.filter_by(
            viewer_id=target_id, profile_id=rejected_sender_id
        ).count() == 1

    remaining = client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    assert len(remaining) == 4
    sixth = client.post("/api/interactions", headers=actors[5][1], json={
        "target_id": target_id, "action": "like"
    })
    assert sixth.status_code == 201
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5

    duplicate = client.post(f"/api/likes/incoming/{rejected_id}/reject", headers=target, json={})
    assert duplicate.status_code == 409


def test_message_requires_a_match_and_expires_after_48_hours(client):
    a_id, a = create_user(client, "sender@example.com")
    b_id, b = create_user(client, "receiver@example.com")
    outsider_id, outsider = create_user(client, "outsider@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    set_profile(client, outsider, "m")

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

    history = client.get("/api/matches/history", headers=a).get_json()["history"]
    assert len(history) == 1
    assert history[0]["id"] == match_id
    recorded = client.post(f"/api/matches/{match_id}/outcome", headers=a,
                           json={"outcome": "met"})
    assert recorded.status_code == 201
    history_after_one_report = client.get("/api/matches/history", headers=a).get_json()["history"][0]
    assert history_after_one_report["outcome"] == "met"
    assert history_after_one_report["meeting_status"] == "awaiting"

    partner_report = client.post(f"/api/matches/{match_id}/outcome", headers=b,
                                 json={"outcome": "met"})
    assert partner_report.status_code == 201
    assert client.get("/api/matches/history", headers=a).get_json()["history"][0]["meeting_status"] == "confirmed"
    assert client.get("/api/matches/history", headers=b).get_json()["history"][0]["meeting_status"] == "confirmed"

    duplicate = client.post(f"/api/matches/{match_id}/outcome", headers=a,
                            json={"outcome": "did_not_work"})
    assert duplicate.status_code == 409


def set_profile(client, headers, sex, *, mine=None, red=None, preferences=None, verify=False):
    response = client.put("/api/me/profile", headers=headers, json={
        "name": "Test member", "age": 27, "city": "Be'er Sheva",
        "details": {
            "sex": sex, "mine": mine or [], "red": red or [],
            "flaws": [], "green": [], "verifyConfirmed": verify,
        },
        "preferences": preferences or {"mustHave": []},
        "is_visible": True,
    })
    assert response.status_code == 200, response.get_json()


def test_discovery_enforces_equal_visible_gender_cohort(client):
    _, m1 = create_user(client, "balance-m1@example.com")
    _, m2 = create_user(client, "balance-m2@example.com")
    _, f1 = create_user(client, "balance-f1@example.com")
    _, f2 = create_user(client, "balance-f2@example.com")
    set_profile(client, m1, "m")
    set_profile(client, m2, "m")
    set_profile(client, f1, "f")
    set_profile(client, f2, "f")
    result = client.get("/api/discover", headers=m1).get_json()
    assert result["balance"]["discoverable_female"] == 2
    assert result["balance"]["discoverable_male"] == 2
    assert len(result["profiles"]) == 2
    assert all(p["details"]["sex"] == "f" for p in result["profiles"])


def test_profile_visibility_state_round_trips_through_api(client):
    _, headers = create_user(client, "visibility-roundtrip@example.com")
    set_profile(client, headers, "f")
    hidden = client.put("/api/me/profile", headers=headers, json={"is_visible": False})
    assert hidden.status_code == 200
    assert hidden.get_json()["profile"]["is_visible"] is False
    assert client.get("/api/me", headers=headers).get_json()["profile"]["is_visible"] is False
    edited = client.put("/api/me/profile", headers=headers, json={"bio": "A quiet profile."})
    assert edited.status_code == 200
    assert edited.get_json()["profile"]["is_visible"] is False


def test_hidden_profiles_cannot_be_discovered_viewed_or_interacted_with(client):
    viewer_id, viewer = create_user(client, "visibility-viewer@example.com")
    hidden_id, hidden = create_user(client, "visibility-hidden@example.com")
    visible_id, visible = create_user(client, "visibility-visible@example.com")
    _, extra = create_user(client, "visibility-extra@example.com")
    set_profile(client, viewer, "m")
    set_profile(client, hidden, "f")
    set_profile(client, visible, "f")
    set_profile(client, extra, "m")
    assert client.put("/api/me/profile", headers=hidden,
                      json={"is_visible": False}).status_code == 200
    discovered = client.get("/api/discover", headers=viewer)
    assert discovered.status_code == 200
    ids = [p["id"] for p in discovered.get_json()["profiles"]]
    assert hidden_id not in ids
    assert visible_id in ids
    assert client.post(f"/api/discover/{hidden_id}/view",
                       headers=viewer, json={}).status_code == 409
    assert client.post("/api/interactions", headers=viewer,
                       json={"target_id": hidden_id, "action": "like"}).status_code == 409
    with client.application.app_context():
        assert ProfileImpression.query.filter_by(
            viewer_id=viewer_id, profile_id=hidden_id
        ).count() == 0


def test_profile_bio_rules_are_enforced_server_side(client):
    _, headers = create_user(client, "bio-rules@example.com")
    set_profile(client, headers, "m")
    for bio in (
        "Find me on Instagram @exampleperson",
        "Contact me at https://example.com",
        "Death to everyone who disagrees",
    ):
        assert client.put("/api/me/profile", headers=headers,
                          json={"bio": bio}).status_code == 400
    accepted = client.put("/api/me/profile", headers=headers,
                          json={"bio": "I enjoy honest conversations and long walks."})
    assert accepted.status_code == 200


def test_gender_like_rates_average_each_users_likes_per_decisions(client):
    m1_id, m1 = create_user(client, "ratio-m1@example.com")
    _, m2 = create_user(client, "ratio-m2@example.com")
    f1_id, f1 = create_user(client, "ratio-f1@example.com")
    f2_id, f2 = create_user(client, "ratio-f2@example.com")
    set_profile(client, m1, "m")
    set_profile(client, m2, "m")
    set_profile(client, f1, "f")
    set_profile(client, f2, "f")

    # Loading the discovery list is not itself an impression. Only the
    # card actually displayed to the user is recorded.
    first_male_view = client.get("/api/discover", headers=m1).get_json()
    first_female_view = client.get("/api/discover", headers=f1).get_json()
    assert len(first_male_view["profiles"]) == 2
    assert len(first_female_view["profiles"]) == 2
    with client.application.app_context():
        assert ProfileImpression.query.count() == 0
    for profile in first_male_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=m1, json={}).status_code == 200
    for profile in first_female_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=f1, json={}).status_code == 200

    # Repeated display reports are idempotent, not extra impressions.
    for profile in first_male_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=m1, json={}).status_code == 200
    for profile in first_female_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=f1, json={}).status_code == 200

    assert client.post("/api/interactions", headers=m1, json={
        "target_id": f1_id, "action": "like"
    }).status_code == 201
    assert client.post("/api/interactions", headers=m1, json={
        "target_id": f2_id, "action": "pass"
    }).status_code == 201
    assert client.post("/api/interactions", headers=f1, json={
        "target_id": m1_id, "action": "like"
    }).status_code == 201

    balance = client.get("/api/discover", headers=m1).get_json()["balance"]
    metrics = balance["like_pass"]
    assert metrics["female_average"] == 100.0
    assert metrics["male_average"] == 50.0
    assert metrics["female_users_counted"] == 1
    assert metrics["male_users_counted"] == 1
    assert metrics["female_profiles_counted"] == 1
    assert metrics["male_profiles_counted"] == 1
    assert metrics["everyone_average"] == 75.0
    assert metrics["everyone_users_counted"] == 2
    assert metrics["you_rate"] == 50.0

    with client.application.app_context():
        assert ProfileImpression.query.count() == 4


def test_historical_swipes_count_as_decisions_without_impression_backfill(client):
    male_id, male = create_user(client, "legacy-ratio-male@example.com")
    female_id, female = create_user(client, "legacy-ratio-female@example.com")
    set_profile(client, male, "m")
    set_profile(client, female, "f")

    # Historical decisions remain in the numerator/denominator; exposure
    # records and their one-time backfill are irrelevant to this metric.
    with client.application.app_context():
        db.session.add(Swipe(
            from_user_id=male_id, to_user_id=female_id, action="like"
        ))
        db.session.commit()

    metrics = client.get("/api/discover", headers=male).get_json()["balance"]["like_pass"]
    assert metrics["female_average"] is None
    assert metrics["female_users_counted"] == 0
    assert metrics["male_average"] == 100.0
    assert metrics["male_users_counted"] == 1
    assert metrics["everyone_average"] == 100.0
    assert metrics["everyone_users_counted"] == 1
    assert metrics["you_rate"] == 100.0
    with client.application.app_context():
        assert ProfileImpression.query.count() == 0
        assert ProfileImpressionBackfill.query.count() == 0


def test_exposure_priority_uses_only_mutually_confirmed_meetings(client):
    m1_id, m1 = create_user(client, "priority-viewer@example.com")
    m2_id, m2 = create_user(client, "priority-other-male@example.com")
    f1_id, f1 = create_user(client, "priority-successful-female@example.com")
    f2_id, f2 = create_user(client, "priority-unconfirmed-female@example.com")
    set_profile(client, m1, "m")
    set_profile(client, m2, "m")
    set_profile(client, f1, "f")
    set_profile(client, f2, "f")

    with client.application.app_context():
        confirmed = Match(
            user_low_id=min(m2_id, f1_id), user_high_id=max(m2_id, f1_id),
            ended_at=utcnow(), ended_reason="unmatched",
        )
        one_sided = Match(
            user_low_id=min(m2_id, f2_id), user_high_id=max(m2_id, f2_id),
            ended_at=utcnow(), ended_reason="unmatched",
        )
        db.session.add_all([confirmed, one_sided])
        db.session.flush()
        db.session.add_all([
            MatchOutcome(match_id=confirmed.id, user_id=m2_id, outcome="met"),
            MatchOutcome(match_id=confirmed.id, user_id=f1_id, outcome="met"),
            MatchOutcome(match_id=one_sided.id, user_id=m2_id, outcome="met"),
        ])
        db.session.commit()

    result = client.get("/api/discover", headers=m1).get_json()
    assert [p["id"] for p in result["profiles"]] == [f1_id, f2_id]

def test_discovery_volume_thresholds_and_twenty_percent_protection(client):
    viewer_id, viewer = create_user(client, "volume-viewer@example.com")
    other_male_1, _ = create_user(client, "volume-male-1@example.com")
    other_male_2, _ = create_user(client, "volume-male-2@example.com")
    no_meet_id, no_meet = create_user(client, "volume-no-meet@example.com")
    threshold_id, threshold = create_user(client, "volume-at-threshold@example.com")
    protected_id, protected = create_user(client, "volume-protected@example.com")
    set_profile(client, viewer, "m")
    set_profile(client, no_meet, "f")
    set_profile(client, threshold, "f")
    set_profile(client, protected, "f")
    # These two additional male profiles keep all three candidates in the
    # equal-sized discovery cohort.
    with client.application.app_context():
        for uid in (other_male_1, other_male_2):
            profile = db.session.get(Profile, uid)
            profile.details = {"sex": "m"}
        # History-only accounts need no profiles and therefore do not enter discovery.
        history_users = []
        for i in range(97):
            user = User(email=f"volume-history-{i}@example.com")
            user.set_password("unused-history-password")
            db.session.add(user)
            history_users.append(user)
        db.session.flush()
        specs = [
            (no_meet_id, 21, 0),
            (threshold_id, 25, 1),
            (protected_id, 51, 11),
        ]
        cursor = 0
        for target_id, total, successes in specs:
            for index in range(total):
                partner_id = history_users[cursor].id
                cursor += 1
                match = Match(
                    user_low_id=min(target_id, partner_id),
                    user_high_id=max(target_id, partner_id),
                    ended_at=utcnow(), ended_reason="unmatched",
                )
                db.session.add(match)
                db.session.flush()
                if index < successes:
                    db.session.add_all([
                        MatchOutcome(match_id=match.id, user_id=target_id, outcome="met"),
                        MatchOutcome(match_id=match.id, user_id=partner_id, outcome="met"),
                    ])
        db.session.commit()

    result = client.get("/api/discover", headers=viewer).get_json()
    ordered = [p["id"] for p in result["profiles"]]
    # 11/51 is protected and rewarded; 1/25 is below 20% but still
    # below its 25-match penalty threshold; 0/21 has crossed its 20 threshold.
    assert ordered == [protected_id, threshold_id, no_meet_id]


def test_discovery_applies_must_have_and_mutual_red_flag_filters(client):
    _, viewer = create_user(client, "dealbreaker-viewer@example.com")
    good_id, good = create_user(client, "dealbreaker-good@example.com")
    bad_id, bad = create_user(client, "dealbreaker-bad@example.com")
    _, other_male = create_user(client, "dealbreaker-other-male@example.com")
    set_profile(client, viewer, "m", red=["Workaholic"],
                preferences={"mustHave": ["Directness"]})
    set_profile(client, good, "f", mine=["Directness"])
    set_profile(client, bad, "f", mine=["Directness", "Workaholic"])
    set_profile(client, other_male, "m")
    result = client.get("/api/discover", headers=viewer).get_json()
    assert len(result["profiles"]) == 1
    assert result["profiles"][0]["id"] == good_id
    # Passing an incompatible profile through the API must not fabricate an
    # impression that could distort the sex-level like-rate denominator.
    rejected_pass = client.post("/api/interactions", headers=viewer, json={
        "target_id": bad_id, "action": "pass"
    })
    assert rejected_pass.status_code == 409


def test_block_hides_profiles_and_ends_existing_match(client):
    a_id, a = create_user(client, "blocker@example.com")
    b_id, b = create_user(client, "blocked@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]
    response = client.post(f"/api/users/{b_id}/block", headers=a, json={})
    assert response.status_code == 200
    with client.application.app_context():
        assert ProfileImpression.query.filter(
            ((ProfileImpression.viewer_id == a_id) & (ProfileImpression.profile_id == b_id))
            | ((ProfileImpression.viewer_id == b_id) & (ProfileImpression.profile_id == a_id))
        ).count() == 0
    assert client.get("/api/matches", headers=a).get_json()["matches"] == []
    assert client.get("/api/matches", headers=b).get_json()["matches"] == []
    assert client.get(f"/api/matches/{match_id}/messages", headers=a).status_code == 410
    assert client.post(f"/api/matches/{match_id}/messages", headers=b,
                       json={"body": "Still there?"}).status_code == 410
    assert client.post(f"/api/users/{b_id}/block", headers=a, json={}).status_code == 200
    assert client.get("/api/blocks", headers=a).get_json()["blocked"][0]["id"] == b_id
    assert client.delete(f"/api/users/{b_id}/block", headers=a).status_code == 200


def test_unblock_allows_a_clean_new_match_without_restoring_old_messages(client):
    a_id, a = create_user(client, "reconnect-a@example.com")
    b_id, b = create_user(client, "reconnect-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    assert client.post("/api/interactions", headers=a,
                       json={"target_id": b_id, "action": "like"}).status_code == 201
    first = client.post("/api/interactions", headers=b,
                        json={"target_id": a_id, "action": "like"})
    assert first.status_code == 201
    old_match_id = first.get_json()["match"]["id"]
    assert client.post(f"/api/matches/{old_match_id}/messages", headers=a,
                       json={"body": "Old conversation"}).status_code == 201
    assert client.post(f"/api/users/{b_id}/block", headers=a, json={}).status_code == 200
    assert client.delete(f"/api/users/{b_id}/block", headers=a).status_code == 200
    assert client.post("/api/interactions", headers=a,
                       json={"target_id": b_id, "action": "like"}).status_code == 201
    second = client.post("/api/interactions", headers=b,
                         json={"target_id": a_id, "action": "like"})
    assert second.status_code == 201
    assert second.get_json()["match"]["id"] == old_match_id
    messages = client.get(f"/api/matches/{old_match_id}/messages", headers=a)
    assert messages.status_code == 200
    assert messages.get_json()["messages"] == []
    assert client.post(f"/api/matches/{old_match_id}/messages", headers=b,
                       json={"body": "A fresh start"}).status_code == 201


def test_report_is_stored_and_admin_can_review(client, monkeypatch):
    reporter_id, reporter = create_user(client, "reporter@example.com")
    reported_id, _ = create_user(client, "reported@example.com")
    response = client.post("/api/reports", headers=reporter, json={
        "reported_user_id": reported_id, "reason": "Harassment",
        "description": "Repeated unwanted messages.",
    })
    assert response.status_code == 201
    with client.application.app_context():
        assert Report.query.count() == 1
        db.session.add(ProfileImpression(viewer_id=reporter_id, profile_id=reported_id))
        db.session.commit()
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    queue = client.get("/api/admin/reports", headers={"X-Admin-Token": "test-admin-token"})
    assert len(queue.get_json()["reports"]) == 1
    report_id = queue.get_json()["reports"][0]["id"]
    reviewed = client.post(f"/api/admin/reports/{report_id}",
                           headers={"X-Admin-Token": "test-admin-token"},
                           json={"status": "actioned"})
    assert reviewed.status_code == 200
    with client.application.app_context():
        hidden = db.session.get(Profile, reported_id)
        assert hidden.is_visible is False
        assert ProfileImpression.query.filter(
            (ProfileImpression.viewer_id == reported_id)
            | (ProfileImpression.profile_id == reported_id)
        ).count() == 0


def test_verification_cannot_be_self_granted_and_requires_admin_review(client, monkeypatch):
    user_id, headers = create_user(client, "verify@example.com")
    set_profile(client, headers, "m", verify=True)
    profile = client.get("/api/me", headers=headers).get_json()["profile"]
    assert profile["details"]["verifyConfirmed"] is False
    request_result = client.post("/api/verification/request", headers=headers,
                                 json={"method": "Live Selfie Liveness Check"})
    assert request_result.status_code == 201
    assert request_result.get_json()["status"] == "pending"
    request_id = request_result.get_json()["request_id"]
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    missing_note = client.post(f"/api/admin/verifications/{request_id}",
                               headers={"X-Admin-Token": "test-admin-token"},
                               json={"status": "approved"})
    assert missing_note.status_code == 400
    duplicate = client.post("/api/verification/request", headers=headers,
                            json={"method": "Government ID / Passport Verification"})
    assert duplicate.status_code == 200
    assert duplicate.get_json()["request_id"] == request_id
    reviewed = client.post(f"/api/admin/verifications/{request_id}",
                           headers={"X-Admin-Token": "test-admin-token"},
                           json={"status": "approved", "note": "Evidence checked manually."})
    assert reviewed.status_code == 200
    profile = client.get("/api/me", headers=headers).get_json()["profile"]
    assert profile["details"]["verifyConfirmed"] is True


def test_blind_date_creates_a_real_match_without_prior_swipes(client):
    male_id, male = create_user(client, "blind-male@example.com")
    female_id, female = create_user(client, "blind-female@example.com")
    set_profile(client, male, "m")
    set_profile(client, female, "f")
    response = client.post("/api/discover/blind-date", headers=male, json={})
    assert response.status_code == 201, response.get_json()
    assert client.get("/api/matches", headers=male).get_json()["matches"][0]["id"] == response.get_json()["match_id"]
    assert client.get("/api/matches", headers=female).get_json()["matches"][0]["id"] == response.get_json()["match_id"]
    with client.application.app_context():
        assert ProfileImpression.query.count() == 2


def test_ended_match_cannot_receive_messages(client):
    a_id, a = create_user(client, "ended-a@example.com")
    b_id, b = create_user(client, "ended-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]

    ended = client.post(f"/api/matches/{match_id}/end", headers=a, json={})
    assert ended.status_code == 200
    rejected = client.post(f"/api/matches/{match_id}/messages", headers=b,
                           json={"body": "This must not arrive."})
    assert rejected.status_code == 410
    assert client.get(f"/api/matches/{match_id}/messages", headers=a).status_code == 410


def test_message_at_or_after_48_hour_expiry_is_rejected(client):
    a_id, a = create_user(client, "expiry-a@example.com")
    b_id, b = create_user(client, "expiry-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]

    with client.application.app_context():
        row = db.session.get(Match, match_id)
        row.last_message_at = utcnow() - timedelta(hours=48)
        db.session.commit()

    rejected = client.post(f"/api/matches/{match_id}/messages", headers=a,
                           json={"body": "Too late."})
    assert rejected.status_code == 410
    with client.application.app_context():
        row = db.session.get(Match, match_id)
        assert row.ended_at is not None
        assert row.ended_reason == "expired"


def test_expired_match_no_longer_occupies_a_slot(client):
    a_id, a = create_user(client, "expired-a@example.com")
    b_id, b = create_user(client, "expired-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    match = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"}).get_json()["match"]
    with client.application.app_context():
        row = db.session.get(Match, match["id"])
        row.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()
    assert client.get("/api/me", headers=a).get_json()["incoming_interests"] == 0


def test_account_deletion_removes_user_data(client):
    user_id, headers = create_user(client, "delete-me@example.com")
    other_id, other = create_user(client, "keep-me@example.com")
    set_profile(client, headers, "m")
    set_profile(client, other, "f")
    client.post("/api/interactions", headers=headers, json={"target_id": other_id, "action": "like"})
    denied = client.delete("/api/me", headers=headers, json={"password": "wrong-password"})
    assert denied.status_code == 401
    deleted = client.delete("/api/me", headers=headers, json={"password": "correct-horse-battery"})
    assert deleted.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401


def test_account_deletion_cleans_related_records_and_anonymizes_reports(client):
    user_id, headers = create_user(client, "complete-delete@example.com")
    other_id, other = create_user(client, "delete-match-other@example.com")
    blocked_id, _ = create_user(client, "delete-blocked@example.com")
    set_profile(client, headers, "m")
    set_profile(client, other, "f")
    assert client.post("/api/interactions", headers=headers,
                       json={"target_id": other_id, "action": "like"}).status_code == 201
    mutual = client.post("/api/interactions", headers=other,
                         json={"target_id": user_id, "action": "like"})
    match_id = mutual.get_json()["match"]["id"]
    assert client.post(f"/api/matches/{match_id}/messages", headers=headers,
                       json={"body": "Hello"}).status_code == 201
    assert client.post(f"/api/users/{blocked_id}/block",
                       headers=headers, json={}).status_code == 200
    with client.application.app_context():
        db.session.add_all([
            MatchOutcome(match_id=match_id, user_id=user_id, outcome="met"),
            Report(reporter_id=user_id, reported_user_id=other_id,
                   match_id=match_id, reason="Safety concern",
                   description="Keep audit record."),
            VerificationRequest(user_id=user_id, method="Live Selfie Liveness Check"),
            EmailVerification(user_id=user_id, verified_at=utcnow()),
            EmailActionToken(user_id=user_id, purpose="reset", token_hash="a" * 64,
                             expires_at=utcnow() + timedelta(hours=1)),
            ProfileImpression(viewer_id=user_id, profile_id=blocked_id),
        ])
        db.session.commit()
    deleted = client.delete("/api/me", headers=headers,
                             json={"password": "correct-horse-battery"})
    assert deleted.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401
    with client.application.app_context():
        assert db.session.get(User, user_id) is None
        assert db.session.get(Profile, user_id) is None
        assert Swipe.query.filter(
            (Swipe.from_user_id == user_id) | (Swipe.to_user_id == user_id)
        ).count() == 0
        assert Match.query.filter(
            (Match.user_low_id == user_id) | (Match.user_high_id == user_id)
        ).count() == 0
        assert Message.query.filter_by(match_id=match_id).count() == 0
        assert MatchOutcome.query.filter_by(user_id=user_id).count() == 0
        assert VerificationRequest.query.filter_by(user_id=user_id).count() == 0
        assert EmailVerification.query.filter_by(user_id=user_id).count() == 0
        assert EmailActionToken.query.filter_by(user_id=user_id).count() == 0
        assert Block.query.filter(
            (Block.blocker_id == user_id) | (Block.blocked_id == user_id)
        ).count() == 0
        assert ProfileImpression.query.filter(
            (ProfileImpression.viewer_id == user_id) |
            (ProfileImpression.profile_id == user_id)
        ).count() == 0
        retained = Report.query.filter_by(reason="Safety concern").one()
        assert retained.reporter_id is None
        assert retained.reported_user_id == other_id
        assert retained.match_id is None


def test_auth_rejects_passwords_over_256_characters(client):
    too_long = "x" * 257
    registration = client.post("/api/auth/register", json={
        "email": "too-long-password@example.com",
        "password": too_long,
        "name": "Long Password",
    })
    assert registration.status_code == 400

    user_id, headers = create_user(client, "long-login-password@example.com")
    login = client.post("/api/auth/login", json={
        "email": "long-login-password@example.com",
        "password": too_long,
    })
    assert login.status_code == 401


def test_password_change_requires_current_password(client):
    _, headers = create_user(client, "password-change@example.com")
    wrong = client.put("/api/me/password", headers=headers, json={
        "current_password": "incorrect-password", "new_password": "a-new-long-password"
    })
    assert wrong.status_code == 401
    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery", "new_password": "a-new-long-password"
    })
    assert changed.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401
    relogin = client.post("/api/auth/login", json={
        "email": "password-change@example.com", "password": "a-new-long-password"
    })
    assert relogin.status_code == 200
    new_headers = {"Authorization": f"Bearer {relogin.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200


def test_blocking_a_pending_like_releases_the_recipient_slot(client):
    target_id, target = create_user(client, "block-slot-target@example.com")
    actors = [create_user(client, f"block-slot-{i}@example.com") for i in range(6)]
    fillers = [create_user(client, f"block-slot-filler{i}@example.com") for i in range(5)]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in fillers:
        set_profile(client, headers, "f")
    for actor_id, headers in actors[:5]:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert client.post(f"/api/users/{actors[0][0]}/block", headers=target, json={}).status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 4
    sixth = client.post("/api/interactions", headers=actors[5][1], json={
        "target_id": target_id, "action": "like"
    })
    assert sixth.status_code == 201

    # Unblocking must not resurrect the removed pending like and overfill slots.
    unblocked = client.delete(
        f"/api/users/{actors[0][0]}/block", headers=target
    )
    assert unblocked.status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    incoming_ids = {
        item["profile"]["id"]
        for item in client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    }
    assert actors[0][0] not in incoming_ids
    retry = client.post("/api/interactions", headers=actors[0][1], json={
        "target_id": target_id, "action": "like"
    })
    assert retry.status_code == 409


def test_sex_cannot_be_changed_after_profile_activation(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "m")
    changed = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f"}
    })
    assert changed.status_code == 400




def test_discovery_cohort_is_independent_of_viewer_blocks(client):
    _, male1 = create_user(client, "cohort-block-m1@example.com")
    _, male2 = create_user(client, "cohort-block-m2@example.com")
    female1_id, female1 = create_user(client, "cohort-block-f1@example.com")
    _, female2 = create_user(client, "cohort-block-f2@example.com")
    set_profile(client, male1, "m")
    set_profile(client, male2, "m")
    set_profile(client, female1, "f")
    set_profile(client, female2, "f")

    blocked = client.post(f"/api/users/{female1_id}/block", headers=male1, json={})
    assert blocked.status_code == 200
    result = client.get("/api/discover", headers=male1).get_json()
    assert result["balance"]["discoverable_female"] == 2
    assert result["balance"]["discoverable_male"] == 2
    assert len(result["profiles"]) == 1
    assert result["profiles"][0]["id"] != female1_id


def test_profile_outside_balanced_cohort_cannot_discover(client):
    _, oldest_male = create_user(client, "cohort-old-m@example.com")
    _, surplus_male = create_user(client, "cohort-surplus-m@example.com")
    female_id, female = create_user(client, "cohort-only-f@example.com")
    set_profile(client, oldest_male, "m")
    set_profile(client, surplus_male, "m")
    set_profile(client, female, "f")

    result = client.get("/api/discover", headers=surplus_male).get_json()
    assert result["profiles"] == []
    assert result["balance"]["your_profile_in_cohort"] is False
    assert result["balance"]["status"] == "waiting"
    bypass = client.post("/api/interactions", headers=surplus_male, json={
        "target_id": female_id, "action": "like"
    })
    assert bypass.status_code == 409


def test_interactions_enforce_both_users_must_have_and_age_preferences(client):
    _, actor = create_user(client, "mutual-filter-actor@example.com")
    target_id, target = create_user(client, "mutual-filter-target@example.com")
    set_profile(client, actor, "m", preferences={"mustHave": []})
    set_profile(client, target, "f", preferences={"mustHave": ["Directness"]})

    rejected = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected.status_code == 409

    # The target's age range also has to accept the actor.
    set_profile(client, target, "f", preferences={"mustHave": [], "minAge": 35, "maxAge": 45})
    rejected_age = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected_age.status_code == 409


def test_health_check_reports_database_failure(client, monkeypatch):
    class BrokenSession:
        def execute(self, statement):
            raise SQLAlchemyError("database unavailable")

        def rollback(self):
            pass

    monkeypatch.setattr("app.routes.db.session", BrokenSession())
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.get_json()["database"] == "unavailable"


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith(("postgresql://", "postgresql+")),
    reason="Row-lock concurrency guarantees require PostgreSQL.",
)
def test_concurrent_likes_cannot_exceed_five_interest_slots(client):
    target_id, target = create_user(client, "concurrent-target@example.com")
    actors = [create_user(client, f"concurrent-actor{i}@example.com") for i in range(6)]
    female_fillers = [
        create_user(client, f"concurrent-filler{i}@example.com") for i in range(5)
    ]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in female_fillers:
        set_profile(client, headers, "f")

    def send_like(actor):
        actor_id, headers = actor
        # Each thread gets its own Flask test client and database session.
        with client.application.test_client() as thread_client:
            return thread_client.post(
                "/api/interactions",
                headers=headers,
                json={"target_id": target_id, "action": "like"},
            ).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(send_like, actors))

    assert statuses.count(201) == 5
    assert statuses.count(409) == 1
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert len(client.get("/api/likes/incoming", headers=target).get_json()["likes"]) == 5



def test_actioned_report_removes_user_from_matching_and_releases_slots(client, monkeypatch):
    reported_id, reported = create_user(client, "moderated-user@example.com")
    reporter_id, reporter = create_user(client, "moderation-reporter@example.com")
    set_profile(client, reported, "m")
    set_profile(client, reporter, "f")
    liked = client.post("/api/interactions", headers=reported, json={
        "target_id": reporter_id, "action": "like"
    })
    assert liked.status_code == 201
    matched = client.post("/api/interactions", headers=reporter, json={
        "target_id": reported_id, "action": "like"
    })
    assert matched.status_code == 201
    match_id = matched.get_json()["match"]["id"]

    report = client.post("/api/reports", headers=reporter, json={
        "reported_user_id": reported_id, "match_id": match_id,
        "reason": "Harassment", "description": "Test moderation action.",
    })
    assert report.status_code == 201
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    queued = client.get("/api/admin/reports", headers={"X-Admin-Token": "test-admin-token"})
    report_id = next(item["id"] for item in queued.get_json()["reports"]
                     if item["reported_user_id"] == reported_id)
    actioned = client.post(
        f"/api/admin/reports/{report_id}",
        headers={"X-Admin-Token": "test-admin-token"},
        json={"status": "actioned"},
    )
    assert actioned.status_code == 200
    assert client.get("/api/matches", headers=reporter).get_json()["matches"] == []
    assert client.get("/api/likes/incoming", headers=reporter).get_json()["likes"] == []
    # Existing JWTs and fresh logins are both rejected after moderation suspension.
    assert client.get("/api/me", headers=reported).status_code == 401
    assert client.post("/api/auth/login", json={
        "email": "moderated-user@example.com", "password": "correct-horse-battery",
    }).status_code == 403
    with client.application.app_context():
        row = db.session.get(Match, match_id)
        assert row.ended_reason == "moderation"
        assert row.ended_at is not None



def test_activated_sex_cannot_be_cleared_by_omitting_it(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"mine": ["Directness"]},
    })
    assert updated.status_code == 200
    assert updated.get_json()["profile"]["details"]["sex"] == "f"


def test_profile_trait_fields_reject_invalid_shapes(client):
    _, headers = create_user(client, "invalid-traits@example.com")
    set_profile(client, headers, "m")
    invalid = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "m", "mine": "not-a-list"},
    })
    assert invalid.status_code == 400


def test_profile_photos_accept_raster_data_and_reject_svg_or_mismatched_payloads(client):
    _, headers = create_user(client, "profile-photo-validation@example.com")
    set_profile(client, headers, "f")

    svg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"/>').decode("ascii")
    rejected_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/svg+xml;base64,{svg}"],
    })
    assert rejected_svg.status_code == 400

    disguised_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{svg}"],
    })
    assert disguised_svg.status_code == 400

    valid_jpeg = base64.b64encode(b"\xff\xd8\xff\xe0test-image").decode("ascii")
    accepted = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{valid_jpeg}"],
    })
    assert accepted.status_code == 200



def test_clients_cannot_set_internal_moderation_state(client):
    _, headers = create_user(client, "no-self-suspend@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f", "_moderation_suspended": True},
    })
    assert updated.status_code == 200
    assert "_moderation_suspended" not in updated.get_json()["profile"]["details"]
    assert client.get("/api/me", headers=headers).status_code == 200



def test_api_traffic_expires_stale_matches_globally(client):
    user_a_id, user_a = create_user(client, "sweeper-a@example.com")
    user_b_id, user_b = create_user(client, "sweeper-b@example.com")
    set_profile(client, user_a, "f")
    set_profile(client, user_b, "m")
    client.post("/api/interactions", headers=user_a, json={
        "target_id": user_b_id, "action": "like"
    })
    result = client.post("/api/interactions", headers=user_b, json={
        "target_id": user_a_id, "action": "like"
    })
    match_id = result.get_json()["match"]["id"]
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        match.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()

    assert client.get("/api/me", headers=user_a).status_code == 200
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        assert match.ended_reason == "expired"
        assert match.ended_at is not None



def test_brevo_email_verification_and_password_reset(client, monkeypatch):
    sent = []

    def fake_send(recipient, subject, html_content, text_content):
        sent.append((recipient, subject, html_content, text_content))

    from app import routes
    monkeypatch.setattr(routes, "send_transactional_email", fake_send)
    client.application.config["EMAIL_VERIFICATION_REQUIRED"] = True

    registered = client.post("/api/auth/register", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
        "name": "Email Flow",
    })
    assert registered.status_code == 201
    assert registered.get_json()["verification_pending"] is True
    assert len(sent) == 1
    assert sent[0][0] == "email-flow@example.com"
    verify_token = sent[0][3].split("verify_email=", 1)[1].split()[0]

    blocked_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert blocked_login.status_code == 403
    assert blocked_login.get_json()["verification_required"] is True

    verified = client.post("/api/auth/email/verify", json={"token": verify_token})
    assert verified.status_code == 200
    assert verified.get_json()["status"] == "email_verified"
    login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert login.status_code == 200

    forgot = client.post("/api/auth/password/forgot", json={
        "email": "email-flow@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 2
    reset_token = sent[1][3].split("reset_password=", 1)[1].split()[0]

    reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "a-different-secure-password",
    })
    assert reset.status_code == 200
    assert reset.get_json()["status"] == "password_reset"
    assert client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    }).status_code == 401
    old_headers = {"Authorization": f"Bearer {login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=old_headers).status_code == 401
    renewed_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "a-different-secure-password",
    })
    assert renewed_login.status_code == 200
    new_headers = {"Authorization": f"Bearer {renewed_login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200

    reused = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "another-secure-password",
    })
    assert reused.status_code == 400


def test_password_change_invalidates_pending_reset_links(client, monkeypatch):
    sent = []

    from app import routes
    monkeypatch.setattr(
        routes, "send_transactional_email",
        lambda recipient, subject, html_content, text_content:
            sent.append((recipient, subject, html_content, text_content)),
    )
    _, headers = create_user(client, "invalidate-reset@example.com")
    forgot = client.post("/api/auth/password/forgot", json={
        "email": "invalidate-reset@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 1
    reset_token = sent[0][3].split("reset_password=", 1)[1].split()[0]

    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery",
        "new_password": "a-new-secure-password",
    })
    assert changed.status_code == 200

    stale_reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "attacker-chosen-password",
    })
    assert stale_reset.status_code == 400
    assert client.post("/api/auth/login", json={
        "email": "invalidate-reset@example.com",
        "password": "a-new-secure-password",
    }).status_code == 200



def test_admin_endpoints_fail_closed_without_valid_admin_token(client, monkeypatch):
    monkeypatch.delenv("ADMIN_REVIEW_TOKEN", raising=False)
    for path in ("/api/admin/reports", "/api/admin/verifications"):
        assert client.get(path).status_code == 404

    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "correct-secret")
    wrong = {"X-Admin-Token": "incorrect-secret"}
    assert client.get("/api/admin/reports", headers=wrong).status_code == 404
    assert client.get("/api/admin/verifications", headers=wrong).status_code == 404
    assert client.post("/api/admin/reports/1", headers=wrong,
                       json={"status": "reviewed"}).status_code == 404
    assert client.post("/api/admin/verifications/1", headers=wrong,
                       json={"status": "rejected"}).status_code == 404
    m1_id, m1 = create_user(client, "ratio-m1@example.com")
    _, m2 = create_user(client, "ratio-m2@example.com")
    f1_id, f1 = create_user(client, "ratio-f1@example.com")
    f2_id, f2 = create_user(client, "ratio-f2@example.com")
    set_profile(client, m1, "m")
    set_profile(client, m2, "m")
    set_profile(client, f1, "f")
    set_profile(client, f2, "f")

    # Loading the discovery list is not itself an impression. Only the
    # card actually displayed to the user is recorded.
    first_male_view = client.get("/api/discover", headers=m1).get_json()
    first_female_view = client.get("/api/discover", headers=f1).get_json()
    assert len(first_male_view["profiles"]) == 2
    assert len(first_female_view["profiles"]) == 2
    with client.application.app_context():
        assert ProfileImpression.query.count() == 0
    for profile in first_male_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=m1, json={}).status_code == 200
    for profile in first_female_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=f1, json={}).status_code == 200

    # Repeated display reports are idempotent, not extra impressions.
    for profile in first_male_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=m1, json={}).status_code == 200
    for profile in first_female_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=f1, json={}).status_code == 200

    assert client.post("/api/interactions", headers=m1, json={
        "target_id": f1_id, "action": "like"
    }).status_code == 201
    assert client.post("/api/interactions", headers=m1, json={
        "target_id": f2_id, "action": "pass"
    }).status_code == 201
    assert client.post("/api/interactions", headers=f1, json={
        "target_id": m1_id, "action": "like"
    }).status_code == 201

    balance = client.get("/api/discover", headers=m1).get_json()["balance"]
    metrics = balance["like_pass"]
    assert metrics["female_average"] == 100.0
    assert metrics["male_average"] == 50.0
    assert metrics["female_users_counted"] == 1
    assert metrics["male_users_counted"] == 1
    assert metrics["female_profiles_counted"] == 1
    assert metrics["male_profiles_counted"] == 1
    assert metrics["everyone_average"] == 75.0
    assert metrics["everyone_users_counted"] == 2
    assert metrics["you_rate"] == 50.0

    with client.application.app_context():
        assert ProfileImpression.query.count() == 4


def test_historical_swipes_count_as_decisions_without_impression_backfill(client):
    male_id, male = create_user(client, "legacy-ratio-male@example.com")
    female_id, female = create_user(client, "legacy-ratio-female@example.com")
    set_profile(client, male, "m")
    set_profile(client, female, "f")

    # Historical decisions remain in the numerator/denominator; exposure
    # records and their one-time backfill are irrelevant to this metric.
    with client.application.app_context():
        db.session.add(Swipe(
            from_user_id=male_id, to_user_id=female_id, action="like"
        ))
        db.session.commit()

    metrics = client.get("/api/discover", headers=male).get_json()["balance"]["like_pass"]
    assert metrics["female_average"] is None
    assert metrics["female_users_counted"] == 0
    assert metrics["male_average"] == 100.0
    assert metrics["male_users_counted"] == 1
    assert metrics["everyone_average"] == 100.0
    assert metrics["everyone_users_counted"] == 1
    assert metrics["you_rate"] == 100.0
    with client.application.app_context():
        assert ProfileImpression.query.count() == 0
        assert ProfileImpressionBackfill.query.count() == 0


def test_exposure_priority_uses_only_mutually_confirmed_meetings(client):
    m1_id, m1 = create_user(client, "priority-viewer@example.com")
    m2_id, m2 = create_user(client, "priority-other-male@example.com")
    f1_id, f1 = create_user(client, "priority-successful-female@example.com")
    f2_id, f2 = create_user(client, "priority-unconfirmed-female@example.com")
    set_profile(client, m1, "m")
    set_profile(client, m2, "m")
    set_profile(client, f1, "f")
    set_profile(client, f2, "f")

    with client.application.app_context():
        confirmed = Match(
            user_low_id=min(m2_id, f1_id), user_high_id=max(m2_id, f1_id),
            ended_at=utcnow(), ended_reason="unmatched",
        )
        one_sided = Match(
            user_low_id=min(m2_id, f2_id), user_high_id=max(m2_id, f2_id),
            ended_at=utcnow(), ended_reason="unmatched",
        )
        db.session.add_all([confirmed, one_sided])
        db.session.flush()
        db.session.add_all([
            MatchOutcome(match_id=confirmed.id, user_id=m2_id, outcome="met"),
            MatchOutcome(match_id=confirmed.id, user_id=f1_id, outcome="met"),
            MatchOutcome(match_id=one_sided.id, user_id=m2_id, outcome="met"),
        ])
        db.session.commit()

    result = client.get("/api/discover", headers=m1).get_json()
    assert [p["id"] for p in result["profiles"]] == [f1_id, f2_id]

def test_discovery_volume_thresholds_and_twenty_percent_protection(client):
    viewer_id, viewer = create_user(client, "volume-viewer@example.com")
    other_male_1, _ = create_user(client, "volume-male-1@example.com")
    other_male_2, _ = create_user(client, "volume-male-2@example.com")
    no_meet_id, no_meet = create_user(client, "volume-no-meet@example.com")
    threshold_id, threshold = create_user(client, "volume-at-threshold@example.com")
    protected_id, protected = create_user(client, "volume-protected@example.com")
    set_profile(client, viewer, "m")
    set_profile(client, no_meet, "f")
    set_profile(client, threshold, "f")
    set_profile(client, protected, "f")
    # These two additional male profiles keep all three candidates in the
    # equal-sized discovery cohort.
    with client.application.app_context():
        for uid in (other_male_1, other_male_2):
            profile = db.session.get(Profile, uid)
            profile.details = {"sex": "m"}
        # History-only accounts need no profiles and therefore do not enter discovery.
        history_users = []
        for i in range(97):
            user = User(email=f"volume-history-{i}@example.com")
            user.set_password("unused-history-password")
            db.session.add(user)
            history_users.append(user)
        db.session.flush()
        specs = [
            (no_meet_id, 21, 0),
            (threshold_id, 25, 1),
            (protected_id, 51, 11),
        ]
        cursor = 0
        for target_id, total, successes in specs:
            for index in range(total):
                partner_id = history_users[cursor].id
                cursor += 1
                match = Match(
                    user_low_id=min(target_id, partner_id),
                    user_high_id=max(target_id, partner_id),
                    ended_at=utcnow(), ended_reason="unmatched",
                )
                db.session.add(match)
                db.session.flush()
                if index < successes:
                    db.session.add_all([
                        MatchOutcome(match_id=match.id, user_id=target_id, outcome="met"),
                        MatchOutcome(match_id=match.id, user_id=partner_id, outcome="met"),
                    ])
        db.session.commit()

    result = client.get("/api/discover", headers=viewer).get_json()
    ordered = [p["id"] for p in result["profiles"]]
    # 11/51 is protected and rewarded; 1/25 is below 20% but still
    # below its 25-match penalty threshold; 0/21 has crossed its 20 threshold.
    assert ordered == [protected_id, threshold_id, no_meet_id]


def test_discovery_applies_must_have_and_mutual_red_flag_filters(client):
    _, viewer = create_user(client, "dealbreaker-viewer@example.com")
    good_id, good = create_user(client, "dealbreaker-good@example.com")
    bad_id, bad = create_user(client, "dealbreaker-bad@example.com")
    _, other_male = create_user(client, "dealbreaker-other-male@example.com")
    set_profile(client, viewer, "m", red=["Workaholic"],
                preferences={"mustHave": ["Directness"]})
    set_profile(client, good, "f", mine=["Directness"])
    set_profile(client, bad, "f", mine=["Directness", "Workaholic"])
    set_profile(client, other_male, "m")
    result = client.get("/api/discover", headers=viewer).get_json()
    assert len(result["profiles"]) == 1
    assert result["profiles"][0]["id"] == good_id
    # Passing an incompatible profile through the API must not fabricate an
    # impression that could distort the sex-level like-rate denominator.
    rejected_pass = client.post("/api/interactions", headers=viewer, json={
        "target_id": bad_id, "action": "pass"
    })
    assert rejected_pass.status_code == 409


def test_block_hides_profiles_and_ends_existing_match(client):
    a_id, a = create_user(client, "blocker@example.com")
    b_id, b = create_user(client, "blocked@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]
    response = client.post(f"/api/users/{b_id}/block", headers=a, json={})
    assert response.status_code == 200
    with client.application.app_context():
        assert ProfileImpression.query.filter(
            ((ProfileImpression.viewer_id == a_id) & (ProfileImpression.profile_id == b_id))
            | ((ProfileImpression.viewer_id == b_id) & (ProfileImpression.profile_id == a_id))
        ).count() == 0
    assert client.get("/api/matches", headers=a).get_json()["matches"] == []
    assert client.get("/api/matches", headers=b).get_json()["matches"] == []
    assert client.get(f"/api/matches/{match_id}/messages", headers=a).status_code == 410
    assert client.post(f"/api/matches/{match_id}/messages", headers=b,
                       json={"body": "Still there?"}).status_code == 410
    assert client.post(f"/api/users/{b_id}/block", headers=a, json={}).status_code == 200
    assert client.get("/api/blocks", headers=a).get_json()["blocked"][0]["id"] == b_id
    assert client.delete(f"/api/users/{b_id}/block", headers=a).status_code == 200


def test_unblock_allows_a_clean_new_match_without_restoring_old_messages(client):
    a_id, a = create_user(client, "reconnect-a@example.com")
    b_id, b = create_user(client, "reconnect-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    assert client.post("/api/interactions", headers=a,
                       json={"target_id": b_id, "action": "like"}).status_code == 201
    first = client.post("/api/interactions", headers=b,
                        json={"target_id": a_id, "action": "like"})
    assert first.status_code == 201
    old_match_id = first.get_json()["match"]["id"]
    assert client.post(f"/api/matches/{old_match_id}/messages", headers=a,
                       json={"body": "Old conversation"}).status_code == 201
    assert client.post(f"/api/users/{b_id}/block", headers=a, json={}).status_code == 200
    assert client.delete(f"/api/users/{b_id}/block", headers=a).status_code == 200
    assert client.post("/api/interactions", headers=a,
                       json={"target_id": b_id, "action": "like"}).status_code == 201
    second = client.post("/api/interactions", headers=b,
                         json={"target_id": a_id, "action": "like"})
    assert second.status_code == 201
    assert second.get_json()["match"]["id"] == old_match_id
    messages = client.get(f"/api/matches/{old_match_id}/messages", headers=a)
    assert messages.status_code == 200
    assert messages.get_json()["messages"] == []
    assert client.post(f"/api/matches/{old_match_id}/messages", headers=b,
                       json={"body": "A fresh start"}).status_code == 201


def test_report_is_stored_and_admin_can_review(client, monkeypatch):
    reporter_id, reporter = create_user(client, "reporter@example.com")
    reported_id, _ = create_user(client, "reported@example.com")
    response = client.post("/api/reports", headers=reporter, json={
        "reported_user_id": reported_id, "reason": "Harassment",
        "description": "Repeated unwanted messages.",
    })
    assert response.status_code == 201
    with client.application.app_context():
        assert Report.query.count() == 1
        db.session.add(ProfileImpression(viewer_id=reporter_id, profile_id=reported_id))
        db.session.commit()
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    queue = client.get("/api/admin/reports", headers={"X-Admin-Token": "test-admin-token"})
    assert len(queue.get_json()["reports"]) == 1
    report_id = queue.get_json()["reports"][0]["id"]
    reviewed = client.post(f"/api/admin/reports/{report_id}",
                           headers={"X-Admin-Token": "test-admin-token"},
                           json={"status": "actioned"})
    assert reviewed.status_code == 200
    with client.application.app_context():
        hidden = db.session.get(Profile, reported_id)
        assert hidden.is_visible is False
        assert ProfileImpression.query.filter(
            (ProfileImpression.viewer_id == reported_id)
            | (ProfileImpression.profile_id == reported_id)
        ).count() == 0


def test_verification_cannot_be_self_granted_and_requires_admin_review(client, monkeypatch):
    user_id, headers = create_user(client, "verify@example.com")
    set_profile(client, headers, "m", verify=True)
    profile = client.get("/api/me", headers=headers).get_json()["profile"]
    assert profile["details"]["verifyConfirmed"] is False
    request_result = client.post("/api/verification/request", headers=headers,
                                 json={"method": "Live Selfie Liveness Check"})
    assert request_result.status_code == 201
    assert request_result.get_json()["status"] == "pending"
    request_id = request_result.get_json()["request_id"]
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    missing_note = client.post(f"/api/admin/verifications/{request_id}",
                               headers={"X-Admin-Token": "test-admin-token"},
                               json={"status": "approved"})
    assert missing_note.status_code == 400
    duplicate = client.post("/api/verification/request", headers=headers,
                            json={"method": "Government ID / Passport Verification"})
    assert duplicate.status_code == 200
    assert duplicate.get_json()["request_id"] == request_id
    reviewed = client.post(f"/api/admin/verifications/{request_id}",
                           headers={"X-Admin-Token": "test-admin-token"},
                           json={"status": "approved", "note": "Evidence checked manually."})
    assert reviewed.status_code == 200
    profile = client.get("/api/me", headers=headers).get_json()["profile"]
    assert profile["details"]["verifyConfirmed"] is True


def test_blind_date_creates_a_real_match_without_prior_swipes(client):
    male_id, male = create_user(client, "blind-male@example.com")
    female_id, female = create_user(client, "blind-female@example.com")
    set_profile(client, male, "m")
    set_profile(client, female, "f")
    response = client.post("/api/discover/blind-date", headers=male, json={})
    assert response.status_code == 201, response.get_json()
    assert client.get("/api/matches", headers=male).get_json()["matches"][0]["id"] == response.get_json()["match_id"]
    assert client.get("/api/matches", headers=female).get_json()["matches"][0]["id"] == response.get_json()["match_id"]
    with client.application.app_context():
        assert ProfileImpression.query.count() == 2


def test_ended_match_cannot_receive_messages(client):
    a_id, a = create_user(client, "ended-a@example.com")
    b_id, b = create_user(client, "ended-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]

    ended = client.post(f"/api/matches/{match_id}/end", headers=a, json={})
    assert ended.status_code == 200
    rejected = client.post(f"/api/matches/{match_id}/messages", headers=b,
                           json={"body": "This must not arrive."})
    assert rejected.status_code == 410
    assert client.get(f"/api/matches/{match_id}/messages", headers=a).status_code == 410


def test_message_at_or_after_48_hour_expiry_is_rejected(client):
    a_id, a = create_user(client, "expiry-a@example.com")
    b_id, b = create_user(client, "expiry-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]

    with client.application.app_context():
        row = db.session.get(Match, match_id)
        row.last_message_at = utcnow() - timedelta(hours=48)
        db.session.commit()

    rejected = client.post(f"/api/matches/{match_id}/messages", headers=a,
                           json={"body": "Too late."})
    assert rejected.status_code == 410
    with client.application.app_context():
        row = db.session.get(Match, match_id)
        assert row.ended_at is not None
        assert row.ended_reason == "expired"


def test_expired_match_no_longer_occupies_a_slot(client):
    a_id, a = create_user(client, "expired-a@example.com")
    b_id, b = create_user(client, "expired-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    match = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"}).get_json()["match"]
    with client.application.app_context():
        row = db.session.get(Match, match["id"])
        row.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()
    assert client.get("/api/me", headers=a).get_json()["incoming_interests"] == 0


def test_account_deletion_removes_user_data(client):
    user_id, headers = create_user(client, "delete-me@example.com")
    other_id, other = create_user(client, "keep-me@example.com")
    set_profile(client, headers, "m")
    set_profile(client, other, "f")
    client.post("/api/interactions", headers=headers, json={"target_id": other_id, "action": "like"})
    denied = client.delete("/api/me", headers=headers, json={"password": "wrong-password"})
    assert denied.status_code == 401
    deleted = client.delete("/api/me", headers=headers, json={"password": "correct-horse-battery"})
    assert deleted.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401


def test_auth_rejects_passwords_over_256_characters(client):
    too_long = "x" * 257
    registration = client.post("/api/auth/register", json={
        "email": "too-long-password@example.com",
        "password": too_long,
        "name": "Long Password",
    })
    assert registration.status_code == 400

    user_id, headers = create_user(client, "long-login-password@example.com")
    login = client.post("/api/auth/login", json={
        "email": "long-login-password@example.com",
        "password": too_long,
    })
    assert login.status_code == 401


def test_password_change_requires_current_password(client):
    _, headers = create_user(client, "password-change@example.com")
    wrong = client.put("/api/me/password", headers=headers, json={
        "current_password": "incorrect-password", "new_password": "a-new-long-password"
    })
    assert wrong.status_code == 401
    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery", "new_password": "a-new-long-password"
    })
    assert changed.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401
    relogin = client.post("/api/auth/login", json={
        "email": "password-change@example.com", "password": "a-new-long-password"
    })
    assert relogin.status_code == 200
    new_headers = {"Authorization": f"Bearer {relogin.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200


def test_blocking_a_pending_like_releases_the_recipient_slot(client):
    target_id, target = create_user(client, "block-slot-target@example.com")
    actors = [create_user(client, f"block-slot-{i}@example.com") for i in range(6)]
    fillers = [create_user(client, f"block-slot-filler{i}@example.com") for i in range(5)]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in fillers:
        set_profile(client, headers, "f")
    for actor_id, headers in actors[:5]:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert client.post(f"/api/users/{actors[0][0]}/block", headers=target, json={}).status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 4
    sixth = client.post("/api/interactions", headers=actors[5][1], json={
        "target_id": target_id, "action": "like"
    })
    assert sixth.status_code == 201

    # Unblocking must not resurrect the removed pending like and overfill slots.
    unblocked = client.delete(
        f"/api/users/{actors[0][0]}/block", headers=target
    )
    assert unblocked.status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    incoming_ids = {
        item["profile"]["id"]
        for item in client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    }
    assert actors[0][0] not in incoming_ids
    retry = client.post("/api/interactions", headers=actors[0][1], json={
        "target_id": target_id, "action": "like"
    })
    assert retry.status_code == 409


def test_sex_cannot_be_changed_after_profile_activation(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "m")
    changed = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f"}
    })
    assert changed.status_code == 400




def test_discovery_cohort_is_independent_of_viewer_blocks(client):
    _, male1 = create_user(client, "cohort-block-m1@example.com")
    _, male2 = create_user(client, "cohort-block-m2@example.com")
    female1_id, female1 = create_user(client, "cohort-block-f1@example.com")
    _, female2 = create_user(client, "cohort-block-f2@example.com")
    set_profile(client, male1, "m")
    set_profile(client, male2, "m")
    set_profile(client, female1, "f")
    set_profile(client, female2, "f")

    blocked = client.post(f"/api/users/{female1_id}/block", headers=male1, json={})
    assert blocked.status_code == 200
    result = client.get("/api/discover", headers=male1).get_json()
    assert result["balance"]["discoverable_female"] == 2
    assert result["balance"]["discoverable_male"] == 2
    assert len(result["profiles"]) == 1
    assert result["profiles"][0]["id"] != female1_id


def test_profile_outside_balanced_cohort_cannot_discover(client):
    _, oldest_male = create_user(client, "cohort-old-m@example.com")
    _, surplus_male = create_user(client, "cohort-surplus-m@example.com")
    female_id, female = create_user(client, "cohort-only-f@example.com")
    set_profile(client, oldest_male, "m")
    set_profile(client, surplus_male, "m")
    set_profile(client, female, "f")

    result = client.get("/api/discover", headers=surplus_male).get_json()
    assert result["profiles"] == []
    assert result["balance"]["your_profile_in_cohort"] is False
    assert result["balance"]["status"] == "waiting"
    bypass = client.post("/api/interactions", headers=surplus_male, json={
        "target_id": female_id, "action": "like"
    })
    assert bypass.status_code == 409


def test_interactions_enforce_both_users_must_have_and_age_preferences(client):
    _, actor = create_user(client, "mutual-filter-actor@example.com")
    target_id, target = create_user(client, "mutual-filter-target@example.com")
    set_profile(client, actor, "m", preferences={"mustHave": []})
    set_profile(client, target, "f", preferences={"mustHave": ["Directness"]})

    rejected = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected.status_code == 409

    # The target's age range also has to accept the actor.
    set_profile(client, target, "f", preferences={"mustHave": [], "minAge": 35, "maxAge": 45})
    rejected_age = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected_age.status_code == 409


def test_health_check_reports_database_failure(client, monkeypatch):
    class BrokenSession:
        def execute(self, statement):
            raise SQLAlchemyError("database unavailable")

        def rollback(self):
            pass

    monkeypatch.setattr("app.routes.db.session", BrokenSession())
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.get_json()["database"] == "unavailable"


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith(("postgresql://", "postgresql+")),
    reason="Row-lock concurrency guarantees require PostgreSQL.",
)
def test_concurrent_likes_cannot_exceed_five_interest_slots(client):
    target_id, target = create_user(client, "concurrent-target@example.com")
    actors = [create_user(client, f"concurrent-actor{i}@example.com") for i in range(6)]
    female_fillers = [
        create_user(client, f"concurrent-filler{i}@example.com") for i in range(5)
    ]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in female_fillers:
        set_profile(client, headers, "f")

    def send_like(actor):
        actor_id, headers = actor
        # Each thread gets its own Flask test client and database session.
        with client.application.test_client() as thread_client:
            return thread_client.post(
                "/api/interactions",
                headers=headers,
                json={"target_id": target_id, "action": "like"},
            ).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(send_like, actors))

    assert statuses.count(201) == 5
    assert statuses.count(409) == 1
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert len(client.get("/api/likes/incoming", headers=target).get_json()["likes"]) == 5



def test_actioned_report_removes_user_from_matching_and_releases_slots(client, monkeypatch):
    reported_id, reported = create_user(client, "moderated-user@example.com")
    reporter_id, reporter = create_user(client, "moderation-reporter@example.com")
    set_profile(client, reported, "m")
    set_profile(client, reporter, "f")
    liked = client.post("/api/interactions", headers=reported, json={
        "target_id": reporter_id, "action": "like"
    })
    assert liked.status_code == 201
    matched = client.post("/api/interactions", headers=reporter, json={
        "target_id": reported_id, "action": "like"
    })
    assert matched.status_code == 201
    match_id = matched.get_json()["match"]["id"]

    report = client.post("/api/reports", headers=reporter, json={
        "reported_user_id": reported_id, "match_id": match_id,
        "reason": "Harassment", "description": "Test moderation action.",
    })
    assert report.status_code == 201
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    queued = client.get("/api/admin/reports", headers={"X-Admin-Token": "test-admin-token"})
    report_id = next(item["id"] for item in queued.get_json()["reports"]
                     if item["reported_user_id"] == reported_id)
    actioned = client.post(
        f"/api/admin/reports/{report_id}",
        headers={"X-Admin-Token": "test-admin-token"},
        json={"status": "actioned"},
    )
    assert actioned.status_code == 200
    assert client.get("/api/matches", headers=reporter).get_json()["matches"] == []
    assert client.get("/api/likes/incoming", headers=reporter).get_json()["likes"] == []
    # Existing JWTs and fresh logins are both rejected after moderation suspension.
    assert client.get("/api/me", headers=reported).status_code == 401
    assert client.post("/api/auth/login", json={
        "email": "moderated-user@example.com", "password": "correct-horse-battery",
    }).status_code == 403
    with client.application.app_context():
        row = db.session.get(Match, match_id)
        assert row.ended_reason == "moderation"
        assert row.ended_at is not None



def test_activated_sex_cannot_be_cleared_by_omitting_it(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"mine": ["Directness"]},
    })
    assert updated.status_code == 200
    assert updated.get_json()["profile"]["details"]["sex"] == "f"


def test_profile_trait_fields_reject_invalid_shapes(client):
    _, headers = create_user(client, "invalid-traits@example.com")
    set_profile(client, headers, "m")
    invalid = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "m", "mine": "not-a-list"},
    })
    assert invalid.status_code == 400


def test_profile_photos_accept_raster_data_and_reject_svg_or_mismatched_payloads(client):
    _, headers = create_user(client, "profile-photo-validation@example.com")
    set_profile(client, headers, "f")

    svg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"/>').decode("ascii")
    rejected_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/svg+xml;base64,{svg}"],
    })
    assert rejected_svg.status_code == 400

    disguised_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{svg}"],
    })
    assert disguised_svg.status_code == 400

    valid_jpeg = base64.b64encode(b"\xff\xd8\xff\xe0test-image").decode("ascii")
    accepted = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{valid_jpeg}"],
    })
    assert accepted.status_code == 200



def test_clients_cannot_set_internal_moderation_state(client):
    _, headers = create_user(client, "no-self-suspend@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f", "_moderation_suspended": True},
    })
    assert updated.status_code == 200
    assert "_moderation_suspended" not in updated.get_json()["profile"]["details"]
    assert client.get("/api/me", headers=headers).status_code == 200



def test_api_traffic_expires_stale_matches_globally(client):
    user_a_id, user_a = create_user(client, "sweeper-a@example.com")
    user_b_id, user_b = create_user(client, "sweeper-b@example.com")
    set_profile(client, user_a, "f")
    set_profile(client, user_b, "m")
    client.post("/api/interactions", headers=user_a, json={
        "target_id": user_b_id, "action": "like"
    })
    result = client.post("/api/interactions", headers=user_b, json={
        "target_id": user_a_id, "action": "like"
    })
    match_id = result.get_json()["match"]["id"]
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        match.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()

    assert client.get("/api/me", headers=user_a).status_code == 200
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        assert match.ended_reason == "expired"
        assert match.ended_at is not None



def test_brevo_email_verification_and_password_reset(client, monkeypatch):
    sent = []

    def fake_send(recipient, subject, html_content, text_content):
        sent.append((recipient, subject, html_content, text_content))

    from app import routes
    monkeypatch.setattr(routes, "send_transactional_email", fake_send)
    client.application.config["EMAIL_VERIFICATION_REQUIRED"] = True

    registered = client.post("/api/auth/register", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
        "name": "Email Flow",
    })
    assert registered.status_code == 201
    assert registered.get_json()["verification_pending"] is True
    assert len(sent) == 1
    assert sent[0][0] == "email-flow@example.com"
    verify_token = sent[0][3].split("verify_email=", 1)[1].split()[0]

    blocked_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert blocked_login.status_code == 403
    assert blocked_login.get_json()["verification_required"] is True

    verified = client.post("/api/auth/email/verify", json={"token": verify_token})
    assert verified.status_code == 200
    assert verified.get_json()["status"] == "email_verified"
    login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert login.status_code == 200

    forgot = client.post("/api/auth/password/forgot", json={
        "email": "email-flow@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 2
    reset_token = sent[1][3].split("reset_password=", 1)[1].split()[0]

    reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "a-different-secure-password",
    })
    assert reset.status_code == 200
    assert reset.get_json()["status"] == "password_reset"
    assert client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    }).status_code == 401
    old_headers = {"Authorization": f"Bearer {login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=old_headers).status_code == 401
    renewed_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "a-different-secure-password",
    })
    assert renewed_login.status_code == 200
    new_headers = {"Authorization": f"Bearer {renewed_login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200

    reused = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "another-secure-password",
    })
    assert reused.status_code == 400


def test_password_change_invalidates_pending_reset_links(client, monkeypatch):
    sent = []

    from app import routes
    monkeypatch.setattr(
        routes, "send_transactional_email",
        lambda recipient, subject, html_content, text_content:
            sent.append((recipient, subject, html_content, text_content)),
    )
    _, headers = create_user(client, "invalidate-reset@example.com")
    forgot = client.post("/api/auth/password/forgot", json={
        "email": "invalidate-reset@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 1
    reset_token = sent[0][3].split("reset_password=", 1)[1].split()[0]

    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery",
        "new_password": "a-new-secure-password",
    })
    assert changed.status_code == 200

    stale_reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "attacker-chosen-password",
    })
    assert stale_reset.status_code == 400
    assert client.post("/api/auth/login", json={
        "email": "invalidate-reset@example.com",
        "password": "a-new-secure-password",
    }).status_code == 200



def test_admin_endpoints_fail_closed_without_valid_admin_token(client, monkeypatch):
    monkeypatch.delenv("ADMIN_REVIEW_TOKEN", raising=False)
    for path in ("/api/admin/reports", "/api/admin/verifications"):
        assert client.get(path).status_code == 404

    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "correct-secret")
    wrong = {"X-Admin-Token": "incorrect-secret"}
    assert client.get("/api/admin/reports", headers=wrong).status_code == 404
    assert client.get("/api/admin/verifications", headers=wrong).status_code == 404
    assert client.post("/api/admin/reports/1", headers=wrong,
                       json={"status": "reviewed"}).status_code == 404
    assert client.post("/api/admin/verifications/1", headers=wrong,
                       json={"status": "rejected"}).status_code == 404
    too_long = "x" * 257
    registration = client.post("/api/auth/register", json={
        "email": "too-long-password@example.com",
        "password": too_long,
        "name": "Long Password",
    })
    assert registration.status_code == 400

    user_id, headers = create_user(client, "long-login-password@example.com")
    login = client.post("/api/auth/login", json={
        "email": "long-login-password@example.com",
        "password": too_long,
    })
    assert login.status_code == 401


def test_password_change_requires_current_password(client):
    _, headers = create_user(client, "password-change@example.com")
    wrong = client.put("/api/me/password", headers=headers, json={
        "current_password": "incorrect-password", "new_password": "a-new-long-password"
    })
    assert wrong.status_code == 401
    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery", "new_password": "a-new-long-password"
    })
    assert changed.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401
    relogin = client.post("/api/auth/login", json={
        "email": "password-change@example.com", "password": "a-new-long-password"
    })
    assert relogin.status_code == 200
    new_headers = {"Authorization": f"Bearer {relogin.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200


def test_blocking_a_pending_like_releases_the_recipient_slot(client):
    target_id, target = create_user(client, "block-slot-target@example.com")
    actors = [create_user(client, f"block-slot-{i}@example.com") for i in range(6)]
    fillers = [create_user(client, f"block-slot-filler{i}@example.com") for i in range(5)]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in fillers:
        set_profile(client, headers, "f")
    for actor_id, headers in actors[:5]:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert client.post(f"/api/users/{actors[0][0]}/block", headers=target, json={}).status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 4
    sixth = client.post("/api/interactions", headers=actors[5][1], json={
        "target_id": target_id, "action": "like"
    })
    assert sixth.status_code == 201

    # Unblocking must not resurrect the removed pending like and overfill slots.
    unblocked = client.delete(
        f"/api/users/{actors[0][0]}/block", headers=target
    )
    assert unblocked.status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    incoming_ids = {
        item["profile"]["id"]
        for item in client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    }
    assert actors[0][0] not in incoming_ids
    retry = client.post("/api/interactions", headers=actors[0][1], json={
        "target_id": target_id, "action": "like"
    })
    assert retry.status_code == 409


def test_sex_cannot_be_changed_after_profile_activation(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "m")
    changed = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f"}
    })
    assert changed.status_code == 400




def test_discovery_cohort_is_independent_of_viewer_blocks(client):
    _, male1 = create_user(client, "cohort-block-m1@example.com")
    _, male2 = create_user(client, "cohort-block-m2@example.com")
    female1_id, female1 = create_user(client, "cohort-block-f1@example.com")
    _, female2 = create_user(client, "cohort-block-f2@example.com")
    set_profile(client, male1, "m")
    set_profile(client, male2, "m")
    set_profile(client, female1, "f")
    set_profile(client, female2, "f")

    blocked = client.post(f"/api/users/{female1_id}/block", headers=male1, json={})
    assert blocked.status_code == 200
    result = client.get("/api/discover", headers=male1).get_json()
    assert result["balance"]["discoverable_female"] == 2
    assert result["balance"]["discoverable_male"] == 2
    assert len(result["profiles"]) == 1
    assert result["profiles"][0]["id"] != female1_id


def test_profile_outside_balanced_cohort_cannot_discover(client):
    _, oldest_male = create_user(client, "cohort-old-m@example.com")
    _, surplus_male = create_user(client, "cohort-surplus-m@example.com")
    female_id, female = create_user(client, "cohort-only-f@example.com")
    set_profile(client, oldest_male, "m")
    set_profile(client, surplus_male, "m")
    set_profile(client, female, "f")

    result = client.get("/api/discover", headers=surplus_male).get_json()
    assert result["profiles"] == []
    assert result["balance"]["your_profile_in_cohort"] is False
    assert result["balance"]["status"] == "waiting"
    bypass = client.post("/api/interactions", headers=surplus_male, json={
        "target_id": female_id, "action": "like"
    })
    assert bypass.status_code == 409


def test_interactions_enforce_both_users_must_have_and_age_preferences(client):
    _, actor = create_user(client, "mutual-filter-actor@example.com")
    target_id, target = create_user(client, "mutual-filter-target@example.com")
    set_profile(client, actor, "m", preferences={"mustHave": []})
    set_profile(client, target, "f", preferences={"mustHave": ["Directness"]})

    rejected = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected.status_code == 409

    # The target's age range also has to accept the actor.
    set_profile(client, target, "f", preferences={"mustHave": [], "minAge": 35, "maxAge": 45})
    rejected_age = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected_age.status_code == 409


def test_health_check_reports_database_failure(client, monkeypatch):
    class BrokenSession:
        def execute(self, statement):
            raise SQLAlchemyError("database unavailable")

        def rollback(self):
            pass

    monkeypatch.setattr("app.routes.db.session", BrokenSession())
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.get_json()["database"] == "unavailable"


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith(("postgresql://", "postgresql+")),
    reason="Row-lock concurrency guarantees require PostgreSQL.",
)
def test_concurrent_likes_cannot_exceed_five_interest_slots(client):
    target_id, target = create_user(client, "concurrent-target@example.com")
    actors = [create_user(client, f"concurrent-actor{i}@example.com") for i in range(6)]
    female_fillers = [
        create_user(client, f"concurrent-filler{i}@example.com") for i in range(5)
    ]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in female_fillers:
        set_profile(client, headers, "f")

    def send_like(actor):
        actor_id, headers = actor
        # Each thread gets its own Flask test client and database session.
        with client.application.test_client() as thread_client:
            return thread_client.post(
                "/api/interactions",
                headers=headers,
                json={"target_id": target_id, "action": "like"},
            ).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(send_like, actors))

    assert statuses.count(201) == 5
    assert statuses.count(409) == 1
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert len(client.get("/api/likes/incoming", headers=target).get_json()["likes"]) == 5



def test_actioned_report_removes_user_from_matching_and_releases_slots(client, monkeypatch):
    reported_id, reported = create_user(client, "moderated-user@example.com")
    reporter_id, reporter = create_user(client, "moderation-reporter@example.com")
    set_profile(client, reported, "m")
    set_profile(client, reporter, "f")
    liked = client.post("/api/interactions", headers=reported, json={
        "target_id": reporter_id, "action": "like"
    })
    assert liked.status_code == 201
    matched = client.post("/api/interactions", headers=reporter, json={
        "target_id": reported_id, "action": "like"
    })
    assert matched.status_code == 201
    match_id = matched.get_json()["match"]["id"]

    report = client.post("/api/reports", headers=reporter, json={
        "reported_user_id": reported_id, "match_id": match_id,
        "reason": "Harassment", "description": "Test moderation action.",
    })
    assert report.status_code == 201
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    queued = client.get("/api/admin/reports", headers={"X-Admin-Token": "test-admin-token"})
    report_id = next(item["id"] for item in queued.get_json()["reports"]
                     if item["reported_user_id"] == reported_id)
    actioned = client.post(
        f"/api/admin/reports/{report_id}",
        headers={"X-Admin-Token": "test-admin-token"},
        json={"status": "actioned"},
    )
    assert actioned.status_code == 200
    assert client.get("/api/matches", headers=reporter).get_json()["matches"] == []
    assert client.get("/api/likes/incoming", headers=reporter).get_json()["likes"] == []
    # Existing JWTs and fresh logins are both rejected after moderation suspension.
    assert client.get("/api/me", headers=reported).status_code == 401
    assert client.post("/api/auth/login", json={
        "email": "moderated-user@example.com", "password": "correct-horse-battery",
    }).status_code == 403
    with client.application.app_context():
        row = db.session.get(Match, match_id)
        assert row.ended_reason == "moderation"
        assert row.ended_at is not None



def test_activated_sex_cannot_be_cleared_by_omitting_it(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"mine": ["Directness"]},
    })
    assert updated.status_code == 200
    assert updated.get_json()["profile"]["details"]["sex"] == "f"


def test_profile_trait_fields_reject_invalid_shapes(client):
    _, headers = create_user(client, "invalid-traits@example.com")
    set_profile(client, headers, "m")
    invalid = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "m", "mine": "not-a-list"},
    })
    assert invalid.status_code == 400


def test_profile_photos_accept_raster_data_and_reject_svg_or_mismatched_payloads(client):
    _, headers = create_user(client, "profile-photo-validation@example.com")
    set_profile(client, headers, "f")

    svg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"/>').decode("ascii")
    rejected_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/svg+xml;base64,{svg}"],
    })
    assert rejected_svg.status_code == 400

    disguised_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{svg}"],
    })
    assert disguised_svg.status_code == 400

    valid_jpeg = base64.b64encode(b"\xff\xd8\xff\xe0test-image").decode("ascii")
    accepted = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{valid_jpeg}"],
    })
    assert accepted.status_code == 200



def test_clients_cannot_set_internal_moderation_state(client):
    _, headers = create_user(client, "no-self-suspend@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f", "_moderation_suspended": True},
    })
    assert updated.status_code == 200
    assert "_moderation_suspended" not in updated.get_json()["profile"]["details"]
    assert client.get("/api/me", headers=headers).status_code == 200



def test_api_traffic_expires_stale_matches_globally(client):
    user_a_id, user_a = create_user(client, "sweeper-a@example.com")
    user_b_id, user_b = create_user(client, "sweeper-b@example.com")
    set_profile(client, user_a, "f")
    set_profile(client, user_b, "m")
    client.post("/api/interactions", headers=user_a, json={
        "target_id": user_b_id, "action": "like"
    })
    result = client.post("/api/interactions", headers=user_b, json={
        "target_id": user_a_id, "action": "like"
    })
    match_id = result.get_json()["match"]["id"]
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        match.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()

    assert client.get("/api/me", headers=user_a).status_code == 200
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        assert match.ended_reason == "expired"
        assert match.ended_at is not None



def test_brevo_email_verification_and_password_reset(client, monkeypatch):
    sent = []

    def fake_send(recipient, subject, html_content, text_content):
        sent.append((recipient, subject, html_content, text_content))

    from app import routes
    monkeypatch.setattr(routes, "send_transactional_email", fake_send)
    client.application.config["EMAIL_VERIFICATION_REQUIRED"] = True

    registered = client.post("/api/auth/register", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
        "name": "Email Flow",
    })
    assert registered.status_code == 201
    assert registered.get_json()["verification_pending"] is True
    assert len(sent) == 1
    assert sent[0][0] == "email-flow@example.com"
    verify_token = sent[0][3].split("verify_email=", 1)[1].split()[0]

    blocked_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert blocked_login.status_code == 403
    assert blocked_login.get_json()["verification_required"] is True

    verified = client.post("/api/auth/email/verify", json={"token": verify_token})
    assert verified.status_code == 200
    assert verified.get_json()["status"] == "email_verified"
    login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert login.status_code == 200

    forgot = client.post("/api/auth/password/forgot", json={
        "email": "email-flow@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 2
    reset_token = sent[1][3].split("reset_password=", 1)[1].split()[0]

    reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "a-different-secure-password",
    })
    assert reset.status_code == 200
    assert reset.get_json()["status"] == "password_reset"
    assert client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    }).status_code == 401
    old_headers = {"Authorization": f"Bearer {login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=old_headers).status_code == 401
    renewed_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "a-different-secure-password",
    })
    assert renewed_login.status_code == 200
    new_headers = {"Authorization": f"Bearer {renewed_login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200

    reused = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "another-secure-password",
    })
    assert reused.status_code == 400


def test_password_change_invalidates_pending_reset_links(client, monkeypatch):
    sent = []

    from app import routes
    monkeypatch.setattr(
        routes, "send_transactional_email",
        lambda recipient, subject, html_content, text_content:
            sent.append((recipient, subject, html_content, text_content)),
    )
    _, headers = create_user(client, "invalidate-reset@example.com")
    forgot = client.post("/api/auth/password/forgot", json={
        "email": "invalidate-reset@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 1
    reset_token = sent[0][3].split("reset_password=", 1)[1].split()[0]

    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery",
        "new_password": "a-new-secure-password",
    })
    assert changed.status_code == 200

    stale_reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "attacker-chosen-password",
    })
    assert stale_reset.status_code == 400
    assert client.post("/api/auth/login", json={
        "email": "invalidate-reset@example.com",
        "password": "a-new-secure-password",
    }).status_code == 200



def test_admin_endpoints_fail_closed_without_valid_admin_token(client, monkeypatch):
    monkeypatch.delenv("ADMIN_REVIEW_TOKEN", raising=False)
    for path in ("/api/admin/reports", "/api/admin/verifications"):
        assert client.get(path).status_code == 404

    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "correct-secret")
    wrong = {"X-Admin-Token": "incorrect-secret"}
    assert client.get("/api/admin/reports", headers=wrong).status_code == 404
    assert client.get("/api/admin/verifications", headers=wrong).status_code == 404
    assert client.post("/api/admin/reports/1", headers=wrong,
                       json={"status": "reviewed"}).status_code == 404
    assert client.post("/api/admin/verifications/1", headers=wrong,
                       json={"status": "rejected"}).status_code == 404
    m1_id, m1 = create_user(client, "ratio-m1@example.com")
    _, m2 = create_user(client, "ratio-m2@example.com")
    f1_id, f1 = create_user(client, "ratio-f1@example.com")
    f2_id, f2 = create_user(client, "ratio-f2@example.com")
    set_profile(client, m1, "m")
    set_profile(client, m2, "m")
    set_profile(client, f1, "f")
    set_profile(client, f2, "f")

    # Loading the discovery list is not itself an impression. Only the
    # card actually displayed to the user is recorded.
    first_male_view = client.get("/api/discover", headers=m1).get_json()
    first_female_view = client.get("/api/discover", headers=f1).get_json()
    assert len(first_male_view["profiles"]) == 2
    assert len(first_female_view["profiles"]) == 2
    with client.application.app_context():
        assert ProfileImpression.query.count() == 0
    for profile in first_male_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=m1, json={}).status_code == 200
    for profile in first_female_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=f1, json={}).status_code == 200

    # Repeated display reports are idempotent, not extra impressions.
    for profile in first_male_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=m1, json={}).status_code == 200
    for profile in first_female_view["profiles"]:
        assert client.post(f"/api/discover/{profile['id']}/view", headers=f1, json={}).status_code == 200

    assert client.post("/api/interactions", headers=m1, json={
        "target_id": f1_id, "action": "like"
    }).status_code == 201
    assert client.post("/api/interactions", headers=m1, json={
        "target_id": f2_id, "action": "pass"
    }).status_code == 201
    assert client.post("/api/interactions", headers=f1, json={
        "target_id": m1_id, "action": "like"
    }).status_code == 201

    balance = client.get("/api/discover", headers=m1).get_json()["balance"]
    metrics = balance["like_pass"]
    assert metrics["female_average"] == 100.0
    assert metrics["male_average"] == 50.0
    assert metrics["female_users_counted"] == 1
    assert metrics["male_users_counted"] == 1
    assert metrics["female_profiles_counted"] == 1
    assert metrics["male_profiles_counted"] == 1
    assert metrics["everyone_average"] == 75.0
    assert metrics["everyone_users_counted"] == 2
    assert metrics["you_rate"] == 50.0

    with client.application.app_context():
        assert ProfileImpression.query.count() == 4


def test_historical_swipes_count_as_decisions_without_impression_backfill(client):
    male_id, male = create_user(client, "legacy-ratio-male@example.com")
    female_id, female = create_user(client, "legacy-ratio-female@example.com")
    set_profile(client, male, "m")
    set_profile(client, female, "f")

    # Historical decisions remain in the numerator/denominator; exposure
    # records and their one-time backfill are irrelevant to this metric.
    with client.application.app_context():
        db.session.add(Swipe(
            from_user_id=male_id, to_user_id=female_id, action="like"
        ))
        db.session.commit()

    metrics = client.get("/api/discover", headers=male).get_json()["balance"]["like_pass"]
    assert metrics["female_average"] is None
    assert metrics["female_users_counted"] == 0
    assert metrics["male_average"] == 100.0
    assert metrics["male_users_counted"] == 1
    assert metrics["everyone_average"] == 100.0
    assert metrics["everyone_users_counted"] == 1
    assert metrics["you_rate"] == 100.0
    with client.application.app_context():
        assert ProfileImpression.query.count() == 0
        assert ProfileImpressionBackfill.query.count() == 0


def test_exposure_priority_uses_only_mutually_confirmed_meetings(client):
    m1_id, m1 = create_user(client, "priority-viewer@example.com")
    m2_id, m2 = create_user(client, "priority-other-male@example.com")
    f1_id, f1 = create_user(client, "priority-successful-female@example.com")
    f2_id, f2 = create_user(client, "priority-unconfirmed-female@example.com")
    set_profile(client, m1, "m")
    set_profile(client, m2, "m")
    set_profile(client, f1, "f")
    set_profile(client, f2, "f")

    with client.application.app_context():
        confirmed = Match(
            user_low_id=min(m2_id, f1_id), user_high_id=max(m2_id, f1_id),
            ended_at=utcnow(), ended_reason="unmatched",
        )
        one_sided = Match(
            user_low_id=min(m2_id, f2_id), user_high_id=max(m2_id, f2_id),
            ended_at=utcnow(), ended_reason="unmatched",
        )
        db.session.add_all([confirmed, one_sided])
        db.session.flush()
        db.session.add_all([
            MatchOutcome(match_id=confirmed.id, user_id=m2_id, outcome="met"),
            MatchOutcome(match_id=confirmed.id, user_id=f1_id, outcome="met"),
            MatchOutcome(match_id=one_sided.id, user_id=m2_id, outcome="met"),
        ])
        db.session.commit()

    result = client.get("/api/discover", headers=m1).get_json()
    assert [p["id"] for p in result["profiles"]] == [f1_id, f2_id]

def test_discovery_volume_thresholds_and_twenty_percent_protection(client):
    viewer_id, viewer = create_user(client, "volume-viewer@example.com")
    other_male_1, _ = create_user(client, "volume-male-1@example.com")
    other_male_2, _ = create_user(client, "volume-male-2@example.com")
    no_meet_id, no_meet = create_user(client, "volume-no-meet@example.com")
    threshold_id, threshold = create_user(client, "volume-at-threshold@example.com")
    protected_id, protected = create_user(client, "volume-protected@example.com")
    set_profile(client, viewer, "m")
    set_profile(client, no_meet, "f")
    set_profile(client, threshold, "f")
    set_profile(client, protected, "f")
    # These two additional male profiles keep all three candidates in the
    # equal-sized discovery cohort.
    with client.application.app_context():
        for uid in (other_male_1, other_male_2):
            profile = db.session.get(Profile, uid)
            profile.details = {"sex": "m"}
        # History-only accounts need no profiles and therefore do not enter discovery.
        history_users = []
        for i in range(97):
            user = User(email=f"volume-history-{i}@example.com")
            user.set_password("unused-history-password")
            db.session.add(user)
            history_users.append(user)
        db.session.flush()
        specs = [
            (no_meet_id, 21, 0),
            (threshold_id, 25, 1),
            (protected_id, 51, 11),
        ]
        cursor = 0
        for target_id, total, successes in specs:
            for index in range(total):
                partner_id = history_users[cursor].id
                cursor += 1
                match = Match(
                    user_low_id=min(target_id, partner_id),
                    user_high_id=max(target_id, partner_id),
                    ended_at=utcnow(), ended_reason="unmatched",
                )
                db.session.add(match)
                db.session.flush()
                if index < successes:
                    db.session.add_all([
                        MatchOutcome(match_id=match.id, user_id=target_id, outcome="met"),
                        MatchOutcome(match_id=match.id, user_id=partner_id, outcome="met"),
                    ])
        db.session.commit()

    result = client.get("/api/discover", headers=viewer).get_json()
    ordered = [p["id"] for p in result["profiles"]]
    # 11/51 is protected and rewarded; 1/25 is below 20% but still
    # below its 25-match penalty threshold; 0/21 has crossed its 20 threshold.
    assert ordered == [protected_id, threshold_id, no_meet_id]


def test_discovery_applies_must_have_and_mutual_red_flag_filters(client):
    _, viewer = create_user(client, "dealbreaker-viewer@example.com")
    good_id, good = create_user(client, "dealbreaker-good@example.com")
    bad_id, bad = create_user(client, "dealbreaker-bad@example.com")
    _, other_male = create_user(client, "dealbreaker-other-male@example.com")
    set_profile(client, viewer, "m", red=["Workaholic"],
                preferences={"mustHave": ["Directness"]})
    set_profile(client, good, "f", mine=["Directness"])
    set_profile(client, bad, "f", mine=["Directness", "Workaholic"])
    set_profile(client, other_male, "m")
    result = client.get("/api/discover", headers=viewer).get_json()
    assert len(result["profiles"]) == 1
    assert result["profiles"][0]["id"] == good_id
    # Passing an incompatible profile through the API must not fabricate an
    # impression that could distort the sex-level like-rate denominator.
    rejected_pass = client.post("/api/interactions", headers=viewer, json={
        "target_id": bad_id, "action": "pass"
    })
    assert rejected_pass.status_code == 409


def test_block_hides_profiles_and_ends_existing_match(client):
    a_id, a = create_user(client, "blocker@example.com")
    b_id, b = create_user(client, "blocked@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]
    response = client.post(f"/api/users/{b_id}/block", headers=a, json={})
    assert response.status_code == 200
    with client.application.app_context():
        assert ProfileImpression.query.filter(
            ((ProfileImpression.viewer_id == a_id) & (ProfileImpression.profile_id == b_id))
            | ((ProfileImpression.viewer_id == b_id) & (ProfileImpression.profile_id == a_id))
        ).count() == 0
    assert client.get("/api/matches", headers=a).get_json()["matches"] == []
    assert client.get("/api/matches", headers=b).get_json()["matches"] == []
    assert client.get(f"/api/matches/{match_id}/messages", headers=a).status_code == 410
    assert client.post(f"/api/matches/{match_id}/messages", headers=b,
                       json={"body": "Still there?"}).status_code == 410
    assert client.post(f"/api/users/{b_id}/block", headers=a, json={}).status_code == 200
    assert client.get("/api/blocks", headers=a).get_json()["blocked"][0]["id"] == b_id
    assert client.delete(f"/api/users/{b_id}/block", headers=a).status_code == 200


def test_unblock_allows_a_clean_new_match_without_restoring_old_messages(client):
    a_id, a = create_user(client, "reconnect-a@example.com")
    b_id, b = create_user(client, "reconnect-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    assert client.post("/api/interactions", headers=a,
                       json={"target_id": b_id, "action": "like"}).status_code == 201
    first = client.post("/api/interactions", headers=b,
                        json={"target_id": a_id, "action": "like"})
    assert first.status_code == 201
    old_match_id = first.get_json()["match"]["id"]
    assert client.post(f"/api/matches/{old_match_id}/messages", headers=a,
                       json={"body": "Old conversation"}).status_code == 201
    assert client.post(f"/api/users/{b_id}/block", headers=a, json={}).status_code == 200
    assert client.delete(f"/api/users/{b_id}/block", headers=a).status_code == 200
    assert client.post("/api/interactions", headers=a,
                       json={"target_id": b_id, "action": "like"}).status_code == 201
    second = client.post("/api/interactions", headers=b,
                         json={"target_id": a_id, "action": "like"})
    assert second.status_code == 201
    assert second.get_json()["match"]["id"] == old_match_id
    messages = client.get(f"/api/matches/{old_match_id}/messages", headers=a)
    assert messages.status_code == 200
    assert messages.get_json()["messages"] == []
    assert client.post(f"/api/matches/{old_match_id}/messages", headers=b,
                       json={"body": "A fresh start"}).status_code == 201


def test_report_is_stored_and_admin_can_review(client, monkeypatch):
    reporter_id, reporter = create_user(client, "reporter@example.com")
    reported_id, _ = create_user(client, "reported@example.com")
    response = client.post("/api/reports", headers=reporter, json={
        "reported_user_id": reported_id, "reason": "Harassment",
        "description": "Repeated unwanted messages.",
    })
    assert response.status_code == 201
    with client.application.app_context():
        assert Report.query.count() == 1
        db.session.add(ProfileImpression(viewer_id=reporter_id, profile_id=reported_id))
        db.session.commit()
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    queue = client.get("/api/admin/reports", headers={"X-Admin-Token": "test-admin-token"})
    assert len(queue.get_json()["reports"]) == 1
    report_id = queue.get_json()["reports"][0]["id"]
    reviewed = client.post(f"/api/admin/reports/{report_id}",
                           headers={"X-Admin-Token": "test-admin-token"},
                           json={"status": "actioned"})
    assert reviewed.status_code == 200
    with client.application.app_context():
        hidden = db.session.get(Profile, reported_id)
        assert hidden.is_visible is False
        assert ProfileImpression.query.filter(
            (ProfileImpression.viewer_id == reported_id)
            | (ProfileImpression.profile_id == reported_id)
        ).count() == 0


def test_verification_cannot_be_self_granted_and_requires_admin_review(client, monkeypatch):
    user_id, headers = create_user(client, "verify@example.com")
    set_profile(client, headers, "m", verify=True)
    profile = client.get("/api/me", headers=headers).get_json()["profile"]
    assert profile["details"]["verifyConfirmed"] is False
    request_result = client.post("/api/verification/request", headers=headers,
                                 json={"method": "Live Selfie Liveness Check"})
    assert request_result.status_code == 201
    assert request_result.get_json()["status"] == "pending"
    request_id = request_result.get_json()["request_id"]
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    missing_note = client.post(f"/api/admin/verifications/{request_id}",
                               headers={"X-Admin-Token": "test-admin-token"},
                               json={"status": "approved"})
    assert missing_note.status_code == 400
    duplicate = client.post("/api/verification/request", headers=headers,
                            json={"method": "Government ID / Passport Verification"})
    assert duplicate.status_code == 200
    assert duplicate.get_json()["request_id"] == request_id
    reviewed = client.post(f"/api/admin/verifications/{request_id}",
                           headers={"X-Admin-Token": "test-admin-token"},
                           json={"status": "approved", "note": "Evidence checked manually."})
    assert reviewed.status_code == 200
    profile = client.get("/api/me", headers=headers).get_json()["profile"]
    assert profile["details"]["verifyConfirmed"] is True


def test_blind_date_creates_a_real_match_without_prior_swipes(client):
    male_id, male = create_user(client, "blind-male@example.com")
    female_id, female = create_user(client, "blind-female@example.com")
    set_profile(client, male, "m")
    set_profile(client, female, "f")
    response = client.post("/api/discover/blind-date", headers=male, json={})
    assert response.status_code == 201, response.get_json()
    assert client.get("/api/matches", headers=male).get_json()["matches"][0]["id"] == response.get_json()["match_id"]
    assert client.get("/api/matches", headers=female).get_json()["matches"][0]["id"] == response.get_json()["match_id"]
    with client.application.app_context():
        assert ProfileImpression.query.count() == 2


def test_ended_match_cannot_receive_messages(client):
    a_id, a = create_user(client, "ended-a@example.com")
    b_id, b = create_user(client, "ended-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]

    ended = client.post(f"/api/matches/{match_id}/end", headers=a, json={})
    assert ended.status_code == 200
    rejected = client.post(f"/api/matches/{match_id}/messages", headers=b,
                           json={"body": "This must not arrive."})
    assert rejected.status_code == 410
    assert client.get(f"/api/matches/{match_id}/messages", headers=a).status_code == 410


def test_message_at_or_after_48_hour_expiry_is_rejected(client):
    a_id, a = create_user(client, "expiry-a@example.com")
    b_id, b = create_user(client, "expiry-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    matched = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"})
    match_id = matched.get_json()["match"]["id"]

    with client.application.app_context():
        row = db.session.get(Match, match_id)
        row.last_message_at = utcnow() - timedelta(hours=48)
        db.session.commit()

    rejected = client.post(f"/api/matches/{match_id}/messages", headers=a,
                           json={"body": "Too late."})
    assert rejected.status_code == 410
    with client.application.app_context():
        row = db.session.get(Match, match_id)
        assert row.ended_at is not None
        assert row.ended_reason == "expired"


def test_expired_match_no_longer_occupies_a_slot(client):
    a_id, a = create_user(client, "expired-a@example.com")
    b_id, b = create_user(client, "expired-b@example.com")
    set_profile(client, a, "m")
    set_profile(client, b, "f")
    client.post("/api/interactions", headers=a, json={"target_id": b_id, "action": "like"})
    match = client.post("/api/interactions", headers=b, json={"target_id": a_id, "action": "like"}).get_json()["match"]
    with client.application.app_context():
        row = db.session.get(Match, match["id"])
        row.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()
    assert client.get("/api/me", headers=a).get_json()["incoming_interests"] == 0


def test_account_deletion_removes_user_data(client):
    user_id, headers = create_user(client, "delete-me@example.com")
    other_id, other = create_user(client, "keep-me@example.com")
    set_profile(client, headers, "m")
    set_profile(client, other, "f")
    client.post("/api/interactions", headers=headers, json={"target_id": other_id, "action": "like"})
    denied = client.delete("/api/me", headers=headers, json={"password": "wrong-password"})
    assert denied.status_code == 401
    deleted = client.delete("/api/me", headers=headers, json={"password": "correct-horse-battery"})
    assert deleted.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401


def test_auth_rejects_passwords_over_256_characters(client):
    too_long = "x" * 257
    registration = client.post("/api/auth/register", json={
        "email": "too-long-password@example.com",
        "password": too_long,
        "name": "Long Password",
    })
    assert registration.status_code == 400

    user_id, headers = create_user(client, "long-login-password@example.com")
    login = client.post("/api/auth/login", json={
        "email": "long-login-password@example.com",
        "password": too_long,
    })
    assert login.status_code == 401


def test_password_change_requires_current_password(client):
    _, headers = create_user(client, "password-change@example.com")
    wrong = client.put("/api/me/password", headers=headers, json={
        "current_password": "incorrect-password", "new_password": "a-new-long-password"
    })
    assert wrong.status_code == 401
    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery", "new_password": "a-new-long-password"
    })
    assert changed.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401
    relogin = client.post("/api/auth/login", json={
        "email": "password-change@example.com", "password": "a-new-long-password"
    })
    assert relogin.status_code == 200
    new_headers = {"Authorization": f"Bearer {relogin.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200


def test_blocking_a_pending_like_releases_the_recipient_slot(client):
    target_id, target = create_user(client, "block-slot-target@example.com")
    actors = [create_user(client, f"block-slot-{i}@example.com") for i in range(6)]
    fillers = [create_user(client, f"block-slot-filler{i}@example.com") for i in range(5)]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in fillers:
        set_profile(client, headers, "f")
    for actor_id, headers in actors[:5]:
        response = client.post("/api/interactions", headers=headers, json={
            "target_id": target_id, "action": "like"
        })
        assert response.status_code == 201
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert client.post(f"/api/users/{actors[0][0]}/block", headers=target, json={}).status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 4
    sixth = client.post("/api/interactions", headers=actors[5][1], json={
        "target_id": target_id, "action": "like"
    })
    assert sixth.status_code == 201

    # Unblocking must not resurrect the removed pending like and overfill slots.
    unblocked = client.delete(
        f"/api/users/{actors[0][0]}/block", headers=target
    )
    assert unblocked.status_code == 200
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    incoming_ids = {
        item["profile"]["id"]
        for item in client.get("/api/likes/incoming", headers=target).get_json()["likes"]
    }
    assert actors[0][0] not in incoming_ids
    retry = client.post("/api/interactions", headers=actors[0][1], json={
        "target_id": target_id, "action": "like"
    })
    assert retry.status_code == 409


def test_sex_cannot_be_changed_after_profile_activation(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "m")
    changed = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f"}
    })
    assert changed.status_code == 400




def test_discovery_cohort_is_independent_of_viewer_blocks(client):
    _, male1 = create_user(client, "cohort-block-m1@example.com")
    _, male2 = create_user(client, "cohort-block-m2@example.com")
    female1_id, female1 = create_user(client, "cohort-block-f1@example.com")
    _, female2 = create_user(client, "cohort-block-f2@example.com")
    set_profile(client, male1, "m")
    set_profile(client, male2, "m")
    set_profile(client, female1, "f")
    set_profile(client, female2, "f")

    blocked = client.post(f"/api/users/{female1_id}/block", headers=male1, json={})
    assert blocked.status_code == 200
    result = client.get("/api/discover", headers=male1).get_json()
    assert result["balance"]["discoverable_female"] == 2
    assert result["balance"]["discoverable_male"] == 2
    assert len(result["profiles"]) == 1
    assert result["profiles"][0]["id"] != female1_id


def test_profile_outside_balanced_cohort_cannot_discover(client):
    _, oldest_male = create_user(client, "cohort-old-m@example.com")
    _, surplus_male = create_user(client, "cohort-surplus-m@example.com")
    female_id, female = create_user(client, "cohort-only-f@example.com")
    set_profile(client, oldest_male, "m")
    set_profile(client, surplus_male, "m")
    set_profile(client, female, "f")

    result = client.get("/api/discover", headers=surplus_male).get_json()
    assert result["profiles"] == []
    assert result["balance"]["your_profile_in_cohort"] is False
    assert result["balance"]["status"] == "waiting"
    bypass = client.post("/api/interactions", headers=surplus_male, json={
        "target_id": female_id, "action": "like"
    })
    assert bypass.status_code == 409


def test_interactions_enforce_both_users_must_have_and_age_preferences(client):
    _, actor = create_user(client, "mutual-filter-actor@example.com")
    target_id, target = create_user(client, "mutual-filter-target@example.com")
    set_profile(client, actor, "m", preferences={"mustHave": []})
    set_profile(client, target, "f", preferences={"mustHave": ["Directness"]})

    rejected = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected.status_code == 409

    # The target's age range also has to accept the actor.
    set_profile(client, target, "f", preferences={"mustHave": [], "minAge": 35, "maxAge": 45})
    rejected_age = client.post("/api/interactions", headers=actor, json={
        "target_id": target_id, "action": "like"
    })
    assert rejected_age.status_code == 409


def test_health_check_reports_database_failure(client, monkeypatch):
    class BrokenSession:
        def execute(self, statement):
            raise SQLAlchemyError("database unavailable")

        def rollback(self):
            pass

    monkeypatch.setattr("app.routes.db.session", BrokenSession())
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.get_json()["database"] == "unavailable"


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith(("postgresql://", "postgresql+")),
    reason="Row-lock concurrency guarantees require PostgreSQL.",
)
def test_concurrent_likes_cannot_exceed_five_interest_slots(client):
    target_id, target = create_user(client, "concurrent-target@example.com")
    actors = [create_user(client, f"concurrent-actor{i}@example.com") for i in range(6)]
    female_fillers = [
        create_user(client, f"concurrent-filler{i}@example.com") for i in range(5)
    ]
    set_profile(client, target, "f")
    for _, headers in actors:
        set_profile(client, headers, "m")
    for _, headers in female_fillers:
        set_profile(client, headers, "f")

    def send_like(actor):
        actor_id, headers = actor
        # Each thread gets its own Flask test client and database session.
        with client.application.test_client() as thread_client:
            return thread_client.post(
                "/api/interactions",
                headers=headers,
                json={"target_id": target_id, "action": "like"},
            ).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(send_like, actors))

    assert statuses.count(201) == 5
    assert statuses.count(409) == 1
    assert client.get("/api/me", headers=target).get_json()["incoming_interests"] == 5
    assert len(client.get("/api/likes/incoming", headers=target).get_json()["likes"]) == 5



def test_actioned_report_removes_user_from_matching_and_releases_slots(client, monkeypatch):
    reported_id, reported = create_user(client, "moderated-user@example.com")
    reporter_id, reporter = create_user(client, "moderation-reporter@example.com")
    set_profile(client, reported, "m")
    set_profile(client, reporter, "f")
    liked = client.post("/api/interactions", headers=reported, json={
        "target_id": reporter_id, "action": "like"
    })
    assert liked.status_code == 201
    matched = client.post("/api/interactions", headers=reporter, json={
        "target_id": reported_id, "action": "like"
    })
    assert matched.status_code == 201
    match_id = matched.get_json()["match"]["id"]

    report = client.post("/api/reports", headers=reporter, json={
        "reported_user_id": reported_id, "match_id": match_id,
        "reason": "Harassment", "description": "Test moderation action.",
    })
    assert report.status_code == 201
    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "test-admin-token")
    queued = client.get("/api/admin/reports", headers={"X-Admin-Token": "test-admin-token"})
    report_id = next(item["id"] for item in queued.get_json()["reports"]
                     if item["reported_user_id"] == reported_id)
    actioned = client.post(
        f"/api/admin/reports/{report_id}",
        headers={"X-Admin-Token": "test-admin-token"},
        json={"status": "actioned"},
    )
    assert actioned.status_code == 200
    assert client.get("/api/matches", headers=reporter).get_json()["matches"] == []
    assert client.get("/api/likes/incoming", headers=reporter).get_json()["likes"] == []
    # Existing JWTs and fresh logins are both rejected after moderation suspension.
    assert client.get("/api/me", headers=reported).status_code == 401
    assert client.post("/api/auth/login", json={
        "email": "moderated-user@example.com", "password": "correct-horse-battery",
    }).status_code == 403
    with client.application.app_context():
        row = db.session.get(Match, match_id)
        assert row.ended_reason == "moderation"
        assert row.ended_at is not None



def test_activated_sex_cannot_be_cleared_by_omitting_it(client):
    _, headers = create_user(client, "immutable-sex@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"mine": ["Directness"]},
    })
    assert updated.status_code == 200
    assert updated.get_json()["profile"]["details"]["sex"] == "f"


def test_profile_trait_fields_reject_invalid_shapes(client):
    _, headers = create_user(client, "invalid-traits@example.com")
    set_profile(client, headers, "m")
    invalid = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "m", "mine": "not-a-list"},
    })
    assert invalid.status_code == 400


def test_profile_photos_accept_raster_data_and_reject_svg_or_mismatched_payloads(client):
    _, headers = create_user(client, "profile-photo-validation@example.com")
    set_profile(client, headers, "f")

    svg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"/>').decode("ascii")
    rejected_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/svg+xml;base64,{svg}"],
    })
    assert rejected_svg.status_code == 400

    disguised_svg = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{svg}"],
    })
    assert disguised_svg.status_code == 400

    valid_jpeg = base64.b64encode(b"\xff\xd8\xff\xe0test-image").decode("ascii")
    accepted = client.put("/api/me/profile", headers=headers, json={
        "photo_urls": [f"data:image/jpeg;base64,{valid_jpeg}"],
    })
    assert accepted.status_code == 200



def test_clients_cannot_set_internal_moderation_state(client):
    _, headers = create_user(client, "no-self-suspend@example.com")
    set_profile(client, headers, "f")
    updated = client.put("/api/me/profile", headers=headers, json={
        "details": {"sex": "f", "_moderation_suspended": True},
    })
    assert updated.status_code == 200
    assert "_moderation_suspended" not in updated.get_json()["profile"]["details"]
    assert client.get("/api/me", headers=headers).status_code == 200



def test_api_traffic_expires_stale_matches_globally(client):
    user_a_id, user_a = create_user(client, "sweeper-a@example.com")
    user_b_id, user_b = create_user(client, "sweeper-b@example.com")
    set_profile(client, user_a, "f")
    set_profile(client, user_b, "m")
    client.post("/api/interactions", headers=user_a, json={
        "target_id": user_b_id, "action": "like"
    })
    result = client.post("/api/interactions", headers=user_b, json={
        "target_id": user_a_id, "action": "like"
    })
    match_id = result.get_json()["match"]["id"]
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        match.last_message_at = utcnow() - timedelta(hours=49)
        db.session.commit()

    assert client.get("/api/me", headers=user_a).status_code == 200
    with client.application.app_context():
        match = db.session.get(Match, match_id)
        assert match.ended_reason == "expired"
        assert match.ended_at is not None



def test_brevo_email_verification_and_password_reset(client, monkeypatch):
    sent = []

    def fake_send(recipient, subject, html_content, text_content):
        sent.append((recipient, subject, html_content, text_content))

    from app import routes
    monkeypatch.setattr(routes, "send_transactional_email", fake_send)
    client.application.config["EMAIL_VERIFICATION_REQUIRED"] = True

    registered = client.post("/api/auth/register", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
        "name": "Email Flow",
    })
    assert registered.status_code == 201
    assert registered.get_json()["verification_pending"] is True
    assert len(sent) == 1
    assert sent[0][0] == "email-flow@example.com"
    verify_token = sent[0][3].split("verify_email=", 1)[1].split()[0]

    blocked_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert blocked_login.status_code == 403
    assert blocked_login.get_json()["verification_required"] is True

    verified = client.post("/api/auth/email/verify", json={"token": verify_token})
    assert verified.status_code == 200
    assert verified.get_json()["status"] == "email_verified"
    login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    })
    assert login.status_code == 200

    forgot = client.post("/api/auth/password/forgot", json={
        "email": "email-flow@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 2
    reset_token = sent[1][3].split("reset_password=", 1)[1].split()[0]

    reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "a-different-secure-password",
    })
    assert reset.status_code == 200
    assert reset.get_json()["status"] == "password_reset"
    assert client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "correct-horse-battery",
    }).status_code == 401
    old_headers = {"Authorization": f"Bearer {login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=old_headers).status_code == 401
    renewed_login = client.post("/api/auth/login", json={
        "email": "email-flow@example.com",
        "password": "a-different-secure-password",
    })
    assert renewed_login.status_code == 200
    new_headers = {"Authorization": f"Bearer {renewed_login.get_json()['access_token']}"}
    assert client.get("/api/me", headers=new_headers).status_code == 200

    reused = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "another-secure-password",
    })
    assert reused.status_code == 400


def test_password_change_invalidates_pending_reset_links(client, monkeypatch):
    sent = []

    from app import routes
    monkeypatch.setattr(
        routes, "send_transactional_email",
        lambda recipient, subject, html_content, text_content:
            sent.append((recipient, subject, html_content, text_content)),
    )
    _, headers = create_user(client, "invalidate-reset@example.com")
    forgot = client.post("/api/auth/password/forgot", json={
        "email": "invalidate-reset@example.com",
    })
    assert forgot.status_code == 200
    assert len(sent) == 1
    reset_token = sent[0][3].split("reset_password=", 1)[1].split()[0]

    changed = client.put("/api/me/password", headers=headers, json={
        "current_password": "correct-horse-battery",
        "new_password": "a-new-secure-password",
    })
    assert changed.status_code == 200

    stale_reset = client.post("/api/auth/password/reset", json={
        "token": reset_token,
        "password": "attacker-chosen-password",
    })
    assert stale_reset.status_code == 400
    assert client.post("/api/auth/login", json={
        "email": "invalidate-reset@example.com",
        "password": "a-new-secure-password",
    }).status_code == 200



def test_admin_endpoints_fail_closed_without_valid_admin_token(client, monkeypatch):
    monkeypatch.delenv("ADMIN_REVIEW_TOKEN", raising=False)
    for path in ("/api/admin/reports", "/api/admin/verifications"):
        assert client.get(path).status_code == 404

    monkeypatch.setenv("ADMIN_REVIEW_TOKEN", "correct-secret")
    wrong = {"X-Admin-Token": "incorrect-secret"}
    assert client.get("/api/admin/reports", headers=wrong).status_code == 404
    assert client.get("/api/admin/verifications", headers=wrong).status_code == 404
    assert client.post("/api/admin/reports/1", headers=wrong,
                       json={"status": "reviewed"}).status_code == 404
    assert client.post("/api/admin/verifications/1", headers=wrong,
                       json={"status": "rejected"}).status_code == 404
