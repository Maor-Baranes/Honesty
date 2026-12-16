import os
from datetime import timedelta

from flask import Blueprint, jsonify, request
from flask_jwt_extended import create_access_token, get_jwt_identity, jwt_required
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import aliased

from . import db
from .models import User, Profile, Swipe, Match, Message, utcnow

api = Blueprint("api", __name__)
MAX_INTERESTS = 5
MATCH_TTL = timedelta(hours=48)


def current_user():
    return db.session.get(User, int(get_jwt_identity()))


def active_match_query(user_id):
    return Match.query.filter(
        Match.ended_at.is_(None),
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    )


def as_utc(value):
    # SQLite drops timezone metadata; interpret its stored timestamps as UTC.
    return value.replace(tzinfo=utcnow().tzinfo) if value.tzinfo is None else value


def interest_load(user_id):
    # Matches count once; their original incoming like is not counted separately.
    active_matches = active_match_query(user_id).count()
    incoming = aliased(Swipe)
    reciprocal = aliased(Swipe)
    pair_match = aliased(Match)
    pending = db.session.query(func.count(incoming.id)).filter(
        incoming.to_user_id == user_id,
        incoming.action == "like",
        ~db.session.query(reciprocal.id).filter(
            reciprocal.from_user_id == user_id,
            reciprocal.to_user_id == incoming.from_user_id,
        ).exists(),
        ~db.session.query(pair_match.id).filter(or_(
            and_(pair_match.user_low_id == user_id,
                 pair_match.user_high_id == incoming.from_user_id),
            and_(pair_match.user_low_id == incoming.from_user_id,
                 pair_match.user_high_id == user_id),
        )).exists(),
    ).scalar() or 0
    return active_matches + pending


def serialize_profile(profile):
    if profile is None:
        return None
    return {
        "id": profile.user_id,
        "name": profile.name,
        "age": profile.age,
        "bio": profile.bio,
        "city": profile.city,
        "country": profile.country,
        "photo_urls": profile.photo_urls or [],
        "preferences": profile.preferences or {},
        "details": profile.details or {},
    }


def serialize_match(match, viewer_id):
    other_id = match.user_high_id if match.user_low_id == viewer_id else match.user_low_id
    other = db.session.get(Profile, other_id)
    expires_at = as_utc(match.last_message_at) + MATCH_TTL
    return {
        "id": match.id,
        "other": serialize_profile(other),
        "created_at": as_utc(match.created_at).isoformat(),
        "last_message_at": as_utc(match.last_message_at).isoformat(),
        "expires_at": expires_at.isoformat(),
        "ended": match.ended_at is not None,
    }


@api.get("/health")
def health():
    return jsonify({"status": "ok", "service": "honesty-api"})



@api.post("/auth/email")
def email_only_auth():
    """Temporary testing login: email is the sole identifier; not safe for public use."""
    if os.getenv("ENABLE_UNSAFE_EMAIL_LOGIN", "false").lower() != "true":
        return jsonify({"error": "This temporary login method is disabled."}), 404
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    name = str(data.get("name", "")).strip()[:60]
    if "@" not in email or len(email) > 254:
        return jsonify({"error": "A valid email is required."}), 400
    user = User.query.filter_by(email=email).first()
    created = False
    if not user:
        import secrets
        user = User(email=email)
        user.set_password(secrets.token_urlsafe(48))
        user.profile = Profile(name=name or "New member")
        db.session.add(user)
        db.session.commit()
        created = True
    token = create_access_token(identity=str(user.id))
    return jsonify({"access_token": token, "user_id": user.id, "created": created})

@api.post("/auth/register")
def register():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if "@" not in email or len(email) > 254:
        return jsonify({"error": "A valid email is required."}), 400
    if len(password) < 10:
        return jsonify({"error": "Password must be at least 10 characters."}), 400
    if User.query.filter_by(email=email).first():
        return jsonify({"error": "An account with this email already exists."}), 409

    user = User(email=email)
    user.set_password(password)
    user.profile = Profile(name=str(data.get("name", "")).strip()[:60] or "New member")
    db.session.add(user)
    db.session.commit()
    token = create_access_token(identity=str(user.id))
    return jsonify({"access_token": token, "user_id": user.id}), 201


@api.post("/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    user = User.query.filter_by(email=email).first()
    if not user or not user.check_password(str(data.get("password", ""))):
        return jsonify({"error": "Incorrect email or password."}), 401
    return jsonify({"access_token": create_access_token(identity=str(user.id)),
                    "user_id": user.id})


@api.get("/me")
@jwt_required()
def get_me():
    user = current_user()
    return jsonify({"user_id": user.id, "email": user.email,
                    "profile": serialize_profile(user.profile),
                    "incoming_interests": interest_load(user.id),
                    "interest_limit": MAX_INTERESTS})


@api.put("/me/profile")
@jwt_required()
def update_profile():
    user = current_user()
    data = request.get_json(silent=True) or {}
    profile = user.profile or Profile(user_id=user.id)
    if "name" in data:
        profile.name = str(data["name"]).strip()[:60]
    if "age" in data:
        try:
            age = int(data["age"])
        except (TypeError, ValueError):
            return jsonify({"error": "Age must be a number."}), 400
        if not 18 <= age <= 99:
            return jsonify({"error": "Honesty is for adults aged 18 and over."}), 400
        profile.age = age
    for field, limit in (("bio", 1000), ("city", 100), ("country", 100)):
        if field in data:
            setattr(profile, field, str(data[field]).strip()[:limit])
    for field in ("photo_urls", "preferences", "details"):
        if field in data:
            setattr(profile, field, data[field])
    if "is_visible" in data:
        profile.is_visible = bool(data["is_visible"])
    db.session.add(profile)
    db.session.commit()
    return jsonify({"profile": serialize_profile(profile)})


@api.get("/discover")
@jwt_required()
def discover():
    viewer_id = int(get_jwt_identity())
    already_seen = db.session.query(Swipe.to_user_id).filter(
        Swipe.from_user_id == viewer_id
    )
    profiles = Profile.query.filter(
        Profile.user_id != viewer_id,
        Profile.is_visible.is_(True),
        ~Profile.user_id.in_(already_seen),
    ).limit(100).all()
    visible = [serialize_profile(p) for p in profiles
               if interest_load(p.user_id) < MAX_INTERESTS]
    return jsonify({"profiles": visible})


@api.post("/interactions")
@jwt_required()
def interact():
    actor_id = int(get_jwt_identity())
    data = request.get_json(silent=True) or {}
    try:
        target_id = int(data.get("target_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "target_id must be an integer."}), 400
    action = data.get("action")
    if action not in ("like", "pass"):
        return jsonify({"error": "action must be 'like' or 'pass'."}), 400
    if target_id == actor_id or not db.session.get(User, target_id):
        return jsonify({"error": "Profile not found."}), 404

    try:
        # Lock both accounts in stable order to serialize cap checks and avoid lock-order deadlocks.
        db.session.execute(
            select(User).where(User.id.in_([actor_id, target_id]))
            .order_by(User.id).with_for_update()
        ).scalars().all()
        existing = Swipe.query.filter_by(from_user_id=actor_id, to_user_id=target_id).first()
        if existing:
            return jsonify({"error": "You've already made a decision on this profile."}), 409
        if action == "like" and interest_load(target_id) >= MAX_INTERESTS:
            db.session.rollback()
            return jsonify({"error": "This person has reached the limit of 5 incoming interests."}), 409

        swipe = Swipe(from_user_id=actor_id, to_user_id=target_id, action=action)
        db.session.add(swipe)
        db.session.flush()
        reciprocal = Swipe.query.filter_by(
            from_user_id=target_id, to_user_id=actor_id, action="like"
        ).first()
        match_data = None
        if action == "like" and reciprocal:
            low, high = sorted((actor_id, target_id))
            match = Match.query.filter_by(user_low_id=low, user_high_id=high).first()
            if not match:
                match = Match(user_low_id=low, user_high_id=high)
                db.session.add(match)
                db.session.flush()
            match_data = {"id": match.id}
        db.session.commit()
        return jsonify({"action": action, "match": match_data,
                        "incoming_interests": interest_load(target_id)}), 201
    except Exception:
        db.session.rollback()
        raise


@api.get("/likes/incoming")
@jwt_required()
def incoming_likes():
    user_id = int(get_jwt_identity())
    likes = Swipe.query.filter_by(to_user_id=user_id, action="like").order_by(
        Swipe.created_at.desc()
    ).all()
    results = []
    for swipe in likes:
        reciprocal = Swipe.query.filter_by(
            from_user_id=user_id,
            to_user_id=swipe.from_user_id,
        ).first()
        low, high = sorted((user_id, swipe.from_user_id))
        existing_match = Match.query.filter_by(
            user_low_id=low, user_high_id=high
        ).first()
        if reciprocal or existing_match:
            continue
        results.append({
            "swipe_id": swipe.id,
            "created_at": as_utc(swipe.created_at).isoformat(),
            "profile": serialize_profile(db.session.get(Profile, swipe.from_user_id)),
        })
    return jsonify({"likes": results, "incoming_interests": interest_load(user_id),
                    "interest_limit": MAX_INTERESTS})


@api.post("/likes/incoming/<int:swipe_id>/reject")
@jwt_required()
def reject_incoming_like(swipe_id):
    user_id = int(get_jwt_identity())
    incoming = Swipe.query.filter_by(id=swipe_id, to_user_id=user_id, action="like").first()
    if not incoming:
        return jsonify({"error": "Incoming like not found."}), 404

    sender_id = incoming.from_user_id
    try:
        # Serialize the rejection with likes/matches involving these two accounts.
        db.session.execute(
            select(User).where(User.id.in_([user_id, sender_id]))
            .order_by(User.id).with_for_update()
        ).scalars().all()
        incoming = Swipe.query.filter_by(id=swipe_id, to_user_id=user_id, action="like").first()
        if not incoming:
            db.session.rollback()
            return jsonify({"error": "This like is no longer pending."}), 409
        prior_decision = Swipe.query.filter_by(from_user_id=user_id, to_user_id=sender_id).first()
        if prior_decision:
            db.session.rollback()
            return jsonify({"error": "You have already responded to this person."}), 409

        # A pass in the reverse direction records the recipient's rejection.
        # The sender's original like remains immutable and cannot be repeated.
        db.session.add(Swipe(from_user_id=user_id, to_user_id=sender_id, action="pass"))
        db.session.commit()
        return jsonify({"status": "rejected", "incoming_interests": interest_load(user_id)})
    except Exception:
        db.session.rollback()
        raise


@api.get("/matches")
@jwt_required()
def list_matches():
    user_id = int(get_jwt_identity())
    now = utcnow()
    matches = active_match_query(user_id).all()
    for match in matches:
        if as_utc(match.last_message_at) + MATCH_TTL <= now:
            match.ended_at = now
            match.ended_reason = "expired"
    db.session.commit()
    matches = active_match_query(user_id).all()
    return jsonify({"matches": [serialize_match(m, user_id) for m in matches]})


def get_authorized_match(match_id, user_id):
    match = Match.query.filter(
        Match.id == match_id,
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    ).first()
    if match and match.ended_at is None and as_utc(match.last_message_at) + MATCH_TTL <= utcnow():
        match.ended_at = utcnow()
        match.ended_reason = "expired"
        db.session.commit()
    return match


@api.get("/matches/<int:match_id>/messages")
@jwt_required()
def get_messages(match_id):
    user_id = int(get_jwt_identity())
    match = get_authorized_match(match_id, user_id)
    if not match:
        return jsonify({"error": "Match not found."}), 404
    if match.ended_at:
        return jsonify({"error": "This conversation has expired."}), 410
    messages = Message.query.filter_by(match_id=match.id).order_by(Message.created_at.asc()).all()
    return jsonify({"messages": [{
        "id": m.id, "sender_id": m.sender_id, "body": m.body,
        "created_at": as_utc(m.created_at).isoformat()
    } for m in messages]})


@api.post("/matches/<int:match_id>/messages")
@jwt_required()
def send_message(match_id):
    user_id = int(get_jwt_identity())
    match = get_authorized_match(match_id, user_id)
    if not match:
        return jsonify({"error": "Match not found."}), 404
    if match.ended_at:
        return jsonify({"error": "This conversation has expired."}), 410
    data = request.get_json(silent=True) or {}
    body = str(data.get("body", "")).strip()
    if not body or len(body) > 2000:
        return jsonify({"error": "Message must contain 1–2000 characters."}), 400
    message = Message(match_id=match.id, sender_id=user_id, body=body)
    match.last_message_at = utcnow()
    db.session.add(message)
    db.session.commit()
    return jsonify({"id": message.id, "created_at": as_utc(message.created_at).isoformat()}), 201


@api.post("/matches/<int:match_id>/end")
@jwt_required()
def end_match(match_id):
    user_id = int(get_jwt_identity())
    match = get_authorized_match(match_id, user_id)
    if not match:
        return jsonify({"error": "Match not found."}), 404
    if match.ended_at is None:
        match.ended_at = utcnow()
        match.ended_reason = "unmatched"
        db.session.commit()
    return jsonify({"status": "ended"})
