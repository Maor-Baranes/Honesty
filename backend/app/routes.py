import base64
import hashlib
import html
import hmac
import json
import logging
import os
import random
import re
import secrets
import warnings
from datetime import timedelta
from io import BytesIO

from PIL import Image, ImageOps
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import create_access_token, get_jwt_identity, jwt_required
from sqlalchemy import and_, case, func, or_, select, text, union_all
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import aliased

from . import db, limiter
from .models import User, Profile, Swipe, ProfileImpression, ProfileImpressionBackfill, Match, Message, Block, Report, MatchOutcome, VerificationRequest, EmailVerification, EmailActionToken, utcnow

api = Blueprint("api", __name__)
MAX_INTERESTS = 5
MATCH_TTL = timedelta(hours=48)


def is_allowed_profile_bio(value):
    """Enforce the no-social-links and no-hate rules on the server, not just the UI."""
    text = str(value or "")
    if re.search(
        r"(instagram|insta\b|ig:|tiktok|snapchat|snap:|twitter|x\.com|onlyfans|telegram|t\.me|whatsapp|wa\.me|facebook|youtube|@[a-z0-9_.]{2,}|https?://|www\.)",
        text, re.IGNORECASE,
    ):
        return False
    if re.search(r"\b(hate|kill all|subhuman|vermin|racial slur|death to)\b",
                 text, re.IGNORECASE):
        return False
    return True



def normalize_profile_photo(value):
    """Validate and re-encode a profile photo, removing EXIF/location metadata."""
    if not is_safe_profile_photo(value):
        return None
    _, _, encoded = value.partition(",")
    raw = base64.b64decode(encoded, validate=True)
    try:
        with Image.open(BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source)
            # Rebuild pixels into a fresh image so EXIF, GPS, comments and
            # embedded source metadata are never copied into public profiles.
            if image.mode in ("RGBA", "LA") or (
                image.mode == "P" and "transparency" in image.info
            ):
                rgba = image.convert("RGBA")
                clean = Image.new("RGB", rgba.size, "white")
                clean.paste(rgba, mask=rgba.getchannel("A"))
            else:
                clean = image.convert("RGB")
            clean.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            # Pillow conversions can carry the source info dictionary forward.
            # Clear it explicitly before encoding to prevent metadata reattachment.
            clean.info.clear()
            output = BytesIO()
            quality = 88
            while True:
                output.seek(0)
                output.truncate(0)
                clean.save(
                    output, format="JPEG", quality=quality,
                    optimize=True, progressive=True,
                )
                if output.tell() <= 1_100_000 or quality <= 72:
                    break
                quality -= 4
            if output.tell() > 1_100_000:
                return None
        return "data:image/jpeg;base64," + base64.b64encode(
            output.getvalue()
        ).decode("ascii")
    except (OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        return None

def is_safe_profile_photo(value):
    """Accept only bounded base64 raster images; SVG and arbitrary data URLs are unsafe."""
    if not isinstance(value, str) or len(value) > 1_500_000:
        return False
    header, separator, encoded = value.partition(",")
    if not separator or header not in {
        "data:image/jpeg;base64",
        "data:image/png;base64",
        "data:image/webp;base64",
    }:
        return False
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        return False
    if not raw:
        return False
    expected_format = {
        "data:image/jpeg;base64": "JPEG",
        "data:image/png;base64": "PNG",
        "data:image/webp;base64": "WEBP",
    }[header]
    try:
        # Signatures alone accept truncated or malformed files.
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw)) as image:
                if image.format != expected_format:
                    return False
                width, height = image.size
                if width < 1 or height < 1 or width > 4096 or height > 4096:
                    return False
                if width * height > 12_000_000 or getattr(image, "n_frames", 1) != 1:
                    return False
                image.verify()
            with Image.open(BytesIO(raw)) as image:
                image.load()
        return True
    except (OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        return False


@api.before_request
def expire_stale_matches():
    # Opportunistic global cleanup: expired matches are swept on API traffic,
    # so both participants' slots/history are updated even if neither opens chat.
    if request.endpoint == "api.health":
        return None
    cutoff = utcnow() - MATCH_TTL
    stale = Match.query.filter(
        Match.ended_at.is_(None),
        Match.last_message_at <= cutoff,
    ).order_by(Match.last_message_at.asc()).limit(100).with_for_update(skip_locked=True).all()
    if stale:
        now = utcnow()
        for match in stale:
            if match.ended_at is None and as_utc(match.last_message_at) + MATCH_TTL <= now:
                match.ended_at = now
                match.ended_reason = "expired"
        db.session.commit()
    return None


def create_user_access_token(user):
    # Bind sessions to the current password hash without putting that hash
    # itself in the readable JWT payload.
    secret = str(current_app.config["JWT_SECRET_KEY"]).encode("utf-8")
    password_version = hmac.new(
        secret, user.password_hash.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return create_access_token(
        identity=str(user.id),
        additional_claims={"pwdv": password_version},
    )


def current_user():
    return db.session.get(User, int(get_jwt_identity()))


def active_match_query(user_id):
    # Expired conversations stop occupying slots even before either user opens Matches.
    cutoff = utcnow() - MATCH_TTL
    return Match.query.filter(
        Match.ended_at.is_(None),
        Match.last_message_at > cutoff,
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    )


def is_blocked_either_way(user_a, user_b):
    return Block.query.filter(or_(
        and_(Block.blocker_id == user_a, Block.blocked_id == user_b),
        and_(Block.blocker_id == user_b, Block.blocked_id == user_a),
    )).first() is not None


def record_profile_impression(viewer_id, profile_id):
    if viewer_id == profile_id:
        return
    dialect = db.session.get_bind().dialect.name
    values = {"viewer_id": viewer_id, "profile_id": profile_id}
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        if not ProfileImpression.query.filter_by(**values).first():
            db.session.add(ProfileImpression(**values))
        return
    statement = insert(ProfileImpression).values(**values).on_conflict_do_nothing(
        index_elements=["viewer_id", "profile_id"]
    )
    db.session.execute(statement)


def like_pass_metrics(profile_ids=None, viewer_id=None):
    # Each user's rate is likes / (likes + passes). Group averages are
    # unweighted means of individual rates; users with no decisions are omitted.
    # Impressions and discovery exposure never enter this metric.
    decision_query = db.session.query(
        Swipe.from_user_id,
        Swipe.action,
        func.count(Swipe.id),
    ).group_by(Swipe.from_user_id, Swipe.action)
    if profile_ids is not None:
        ids = list(profile_ids)
        if not ids:
            return {
                "everyone_average": None, "female_average": None,
                "male_average": None, "you_rate": None,
                "everyone_users_counted": 0,
                "female_users_counted": 0, "male_users_counted": 0,
                "female_profiles_counted": 0, "male_profiles_counted": 0,
            }
        decision_query = decision_query.filter(Swipe.from_user_id.in_(ids))

    decisions = {}
    for user_id, action, count in decision_query.all():
        row = decisions.setdefault(user_id, {"likes": 0, "passes": 0})
        if action == "like":
            row["likes"] += count
        elif action == "pass":
            row["passes"] += count

    profiles = Profile.query.filter(Profile.user_id.in_(list(decisions))).all() if decisions else []
    rates = {"f": [], "m": []}
    all_rates = []
    for profile in profiles:
        row = decisions.get(profile.user_id, {})
        total = row.get("likes", 0) + row.get("passes", 0)
        if not total:
            continue
        rate = 100.0 * row.get("likes", 0) / total
        all_rates.append(rate)
        sex = (profile.details or {}).get("sex")
        if sex in rates:
            rates[sex].append(rate)

    female_count = len(rates["f"])
    male_count = len(rates["m"])
    return {
        "everyone_average": round(sum(all_rates) / len(all_rates), 2) if all_rates else None,
        "female_average": round(sum(rates["f"]) / female_count, 2) if female_count else None,
        "male_average": round(sum(rates["m"]) / male_count, 2) if male_count else None,
        "you_rate": (
            round(100.0 * decisions[viewer_id]["likes"] /
                  (decisions[viewer_id]["likes"] + decisions[viewer_id]["passes"]), 2)
            if viewer_id in decisions and
               decisions[viewer_id]["likes"] + decisions[viewer_id]["passes"] > 0
            else None
        ),
        "everyone_users_counted": len(all_rates),
        "female_users_counted": female_count,
        "male_users_counted": male_count,
        # Retain old response keys for compatibility with existing clients.
        "female_profiles_counted": female_count,
        "male_profiles_counted": male_count,
    }


def successful_meeting_counts():
    # A match is successful only if both participants independently reported
    # "met". One-sided or conflicting reports never count.
    confirmed_matches = db.session.query(
        MatchOutcome.match_id.label("match_id")
    ).filter(
        MatchOutcome.outcome == "met"
    ).group_by(
        MatchOutcome.match_id
    ).having(
        func.count(MatchOutcome.user_id) == 2
    ).subquery()

    participants = db.session.query(
        Match.user_low_id.label("user_id"),
        Match.id.label("match_id"),
    ).join(confirmed_matches, confirmed_matches.c.match_id == Match.id).union_all(
        db.session.query(
            Match.user_high_id.label("user_id"),
            Match.id.label("match_id"),
        ).join(confirmed_matches, confirmed_matches.c.match_id == Match.id)
    ).subquery()

    return db.session.query(
        participants.c.user_id.label("user_id"),
        func.count(participants.c.match_id).label("success_count"),
    ).group_by(participants.c.user_id).subquery()

def total_match_counts():
    # Count every historical match, including ended and expired conversations.
    participants = db.session.query(
        Match.user_low_id.label("user_id"), Match.id.label("match_id")
    ).union_all(
        db.session.query(
            Match.user_high_id.label("user_id"), Match.id.label("match_id")
        )
    ).subquery()
    return db.session.query(
        participants.c.user_id.label("user_id"),
        func.count(participants.c.match_id).label("total_count"),
    ).group_by(participants.c.user_id).subquery()


def balanced_discovery_ids(viewer_id):
    # Only the largest equal-sized cohort (oldest complete visible profiles) is
    # discoverable. Surplus profiles remain registered but are not exposed until
    # the smaller side catches up.
    profiles = Profile.query.join(User, User.id == Profile.user_id).filter(
        Profile.is_visible.is_(True),
    ).order_by(User.created_at.asc(), Profile.user_id.asc()).all()
    eligible = {"f": [], "m": []}
    for profile in profiles:
        sex = (profile.details or {}).get("sex")
        if sex in eligible:
            eligible[sex].append(profile.user_id)
    cohort_size = min(len(eligible["f"]), len(eligible["m"]))
    return set(eligible["f"][:cohort_size] + eligible["m"][:cohort_size])


def passes_must_haves(viewer, candidate):
    viewer_details = viewer.details or {}
    candidate_details = candidate.details or {}
    viewer_traits = set((viewer_details.get("mine") or []) + (viewer_details.get("flaws") or []))
    candidate_traits = set((candidate_details.get("mine") or []) + (candidate_details.get("flaws") or []))
    viewer_red = set(viewer_details.get("red") or [])
    candidate_red = set(candidate_details.get("red") or [])
    if viewer_red.intersection(candidate_traits):
        return False
    if candidate_red.intersection(viewer_traits):
        return False
    required = (viewer.preferences or {}).get("mustHave") or []
    return all(item in set(candidate_details.get("mine") or []) for item in required)


def passes_age_preferences(viewer, candidate):
    viewer_preferences = viewer.preferences or {}
    candidate_preferences = candidate.preferences or {}
    viewer_min = int(viewer_preferences.get("minAge", 18))
    viewer_max = int(viewer_preferences.get("maxAge", 45))
    candidate_min = int(candidate_preferences.get("minAge", 18))
    candidate_max = int(candidate_preferences.get("maxAge", 45))
    return (
        viewer_min <= candidate.age <= viewer_max
        and candidate_min <= viewer.age <= candidate_max
    )


def passes_mutual_preferences(viewer, candidate):
    viewer_sex = (viewer.details or {}).get("sex")
    candidate_sex = (candidate.details or {}).get("sex")
    if viewer_sex in ("f", "m") and candidate_sex in ("f", "m"):
        if viewer_sex == candidate_sex:
            return False
    return (
        viewer.is_visible
        and candidate.is_visible
        and passes_age_preferences(viewer, candidate)
        and passes_must_haves(viewer, candidate)
        and passes_must_haves(candidate, viewer)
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
        ~db.session.query(Block.id).filter(or_(
            and_(Block.blocker_id == user_id, Block.blocked_id == incoming.from_user_id),
            and_(Block.blocker_id == incoming.from_user_id, Block.blocked_id == user_id),
        )).exists(),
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


def bulk_interest_loads(user_ids):
    """Return slot counts for many users with two grouped queries, not N+1s."""
    ids = sorted({int(user_id) for user_id in user_ids})
    if not ids:
        return {}
    cutoff = utcnow() - MATCH_TTL
    participants = db.session.query(
        Match.user_low_id.label("user_id")
    ).filter(
        Match.ended_at.is_(None), Match.last_message_at > cutoff
    ).union_all(
        db.session.query(Match.user_high_id.label("user_id")).filter(
            Match.ended_at.is_(None), Match.last_message_at > cutoff
        )
    ).subquery()
    active_counts = dict(db.session.query(
        participants.c.user_id, func.count()
    ).filter(participants.c.user_id.in_(ids)).group_by(
        participants.c.user_id
    ).all())

    incoming = aliased(Swipe)
    reciprocal = aliased(Swipe)
    pair_match = aliased(Match)
    pending_counts = dict(db.session.query(
        incoming.to_user_id, func.count(incoming.id)
    ).filter(
        incoming.to_user_id.in_(ids),
        incoming.action == "like",
        ~db.session.query(Block.id).filter(or_(
            and_(Block.blocker_id == incoming.to_user_id,
                 Block.blocked_id == incoming.from_user_id),
            and_(Block.blocker_id == incoming.from_user_id,
                 Block.blocked_id == incoming.to_user_id),
        )).exists(),
        ~db.session.query(reciprocal.id).filter(
            reciprocal.from_user_id == incoming.to_user_id,
            reciprocal.to_user_id == incoming.from_user_id,
        ).exists(),
        ~db.session.query(pair_match.id).filter(or_(
            and_(pair_match.user_low_id == incoming.to_user_id,
                 pair_match.user_high_id == incoming.from_user_id),
            and_(pair_match.user_low_id == incoming.from_user_id,
                 pair_match.user_high_id == incoming.to_user_id),
        )).exists(),
    ).group_by(incoming.to_user_id).all())
    return {
        user_id: int(active_counts.get(user_id, 0)) + int(pending_counts.get(user_id, 0))
        for user_id in ids
    }


def blocked_user_ids(user_id):
    """All users blocked by or blocking this user, fetched in one query."""
    rows = db.session.query(Block.blocked_id.label("other_id")).filter(
        Block.blocker_id == user_id
    ).union(
        db.session.query(Block.blocker_id.label("other_id")).filter(
            Block.blocked_id == user_id
        )
    ).all()
    return {row[0] for row in rows}


def latest_verification_statuses(user_ids):
    """Fetch each user's latest verification status in one window-function query."""
    ids = sorted({int(user_id) for user_id in user_ids})
    if not ids:
        return {}
    ranked = db.session.query(
        VerificationRequest.user_id.label("user_id"),
        VerificationRequest.status.label("status"),
        func.row_number().over(
            partition_by=VerificationRequest.user_id,
            order_by=(VerificationRequest.submitted_at.desc(),
                      VerificationRequest.id.desc()),
        ).label("position"),
    ).filter(VerificationRequest.user_id.in_(ids)).subquery()
    return dict(db.session.query(
        ranked.c.user_id, ranked.c.status
    ).filter(ranked.c.position == 1).all())


PUBLIC_PROFILE_DETAIL_FIELDS = frozenset({
    "sex", "verifyMethod", "about", "curJob", "dreamJob", "passion",
    "religion", "diet", "reason", "when", "firstConv", "genConv",
    "talkT", "knowT", "green", "red", "mine", "flaws",
})


def serialize_profile(profile, *, include_private=False, verification_status=None):
    if profile is None:
        return None
    # Apply the allowlist at read time too, so previously stored legacy or
    # malicious keys can never leak or impersonate server-owned fields.
    details = {
        key: value for key, value in (profile.details or {}).items()
        if key in PUBLIC_PROFILE_DETAIL_FIELDS
    }
    details.pop("_moderation_suspended", None)
    if verification_status is None:
        latest_verification = VerificationRequest.query.filter_by(
            user_id=profile.user_id
        ).order_by(VerificationRequest.submitted_at.desc(),
                   VerificationRequest.id.desc()).first()
        verification_status = latest_verification.status if latest_verification else "unverified"
    # Verification is server-controlled; profile JSON can never grant the badge.
    details["verifyConfirmed"] = verification_status == "approved"
    details["verificationStatus"] = verification_status
    result = {
        "id": profile.user_id,
        "name": profile.name,
        "age": profile.age,
        "bio": profile.bio,
        "city": profile.city,
        "country": profile.country,
        "photo_urls": profile.photo_urls or [],
        "details": details,
        "is_visible": profile.is_visible,
        "verification_status": verification_status,
    }
    # Search preferences reveal private dealbreakers, age range, distance and
    # discovery mode. Expose them only on the authenticated owner's profile.
    if include_private:
        result["preferences"] = profile.preferences or {}
    return result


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
    try:
        db.session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify({"status": "unavailable", "service": "honesty-api",
                        "database": "unavailable"}), 503
    return jsonify({"status": "ok", "service": "honesty-api",
                    "database": "ok"})



@api.post("/auth/email")
def email_only_auth():
    """Temporary testing login: email is the sole identifier; not safe for public use."""
    # This passwordless testing route must never be available on a public
    # production service, even if someone accidentally sets the feature flag.
    if os.getenv("RENDER_SERVICE_ID") or os.getenv(
        "ENABLE_UNSAFE_EMAIL_LOGIN", "false"
    ).lower() != "true":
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
    token = create_user_access_token(user)
    return jsonify({"access_token": token, "user_id": user.id, "created": created})

def email_delivery_configured():
    return bool(os.getenv("EMAIL_API") and os.getenv("BREVO_SENDER"))


def send_transactional_email(recipient, subject, html_content, text_content):
    api_key = os.getenv("EMAIL_API", "").strip()
    sender = os.getenv("BREVO_SENDER", "").strip()
    if not api_key or not sender:
        raise RuntimeError("Email delivery is not configured.")
    payload = {
        "sender": {
            "name": os.getenv("BREVO_SENDER_NAME", "Honesty").strip() or "Honesty",
            "email": sender,
        },
        "to": [{"email": recipient}],
        "subject": subject,
        "htmlContent": html_content,
        "textContent": text_content,
    }
    req = Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"),
        headers={"api-key": api_key, "accept": "application/json",
                 "content-type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=12) as response:
            if response.status not in (200, 201, 202):
                raise RuntimeError("Email provider rejected the message.")
    except HTTPError as exc:
        # Brevo's response body contains the actionable rejection reason
        # (for example, an unverified sender or invalid API key). Never log
        # request headers or the API key.
        try:
            provider_error = exc.read().decode("utf-8", errors="replace")[:2000]
        except Exception:
            provider_error = ""
        current_app.logger.warning(
            "Brevo email delivery failed (HTTP %s): %s",
            exc.code, provider_error or exc.reason,
        )
        raise RuntimeError("Email delivery failed. Please try again.") from exc
    except (URLError, TimeoutError) as exc:
        current_app.logger.warning("Brevo email delivery failed: %s", exc)
        raise RuntimeError("Email delivery failed. Please try again.") from exc


def issue_email_action_token(user, purpose):
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    lifetime = timedelta(hours=24) if purpose in ("verify", "delete") else timedelta(hours=1)

    if purpose == "delete":
        frontend = os.getenv(
            "FRONTEND_DELETE_URL",
            "https://maor-baranes.github.io/Honesty/delete-account.html",
        ).strip()
        parameter = "token"
    else:
        frontend = os.getenv(
            "FRONTEND_URL", "https://maor-baranes.github.io/Honesty/"
        ).strip()
        parameter = "verify_email" if purpose == "verify" else "reset_password"
    separator = "&" if "?" in frontend else "?"
    link = f"{frontend}{separator}{parameter}={raw_token}"
    safe_link = html.escape(link, quote=True)
    if purpose == "verify":
        subject = "Verify your Honesty email"
        heading = "Verify your email"
        message = "Confirm your email address to activate your Honesty account."
        button = "Verify email"
    elif purpose == "delete":
        subject = "Confirm your Honesty account deletion"
        heading = "Confirm account deletion"
        message = "Confirm this request to permanently delete your Honesty account and associated data."
        button = "Delete my account"
    else:
        subject = "Reset your Honesty password"
        heading = "Reset your password"
        message = "Use this link to choose a new password. It expires in one hour."
        button = "Reset password"
    body = (
        f"<div style='font-family:Arial,sans-serif;max-width:560px;margin:auto'>"
        f"<h2>{heading}</h2><p>{message}</p>"
        f"<p><a href='{safe_link}' style='display:inline-block;padding:12px 18px;"
        f"background:#222;color:#fff;text-decoration:none;border-radius:6px'>{button}</a></p>"
        f"<p>If you did not request this, you can ignore this email.</p>"
        f"<p style='font-size:12px;color:#777'>If the button does not work, copy this link:<br>{safe_link}</p>"
        f"</div>"
    )
    # Send first. Only replace the previous token after Brevo accepts the
    # message, so a provider failure cannot invalidate an already-sent link.
    send_transactional_email(
        user.email, subject, body,
        f"{heading}\n{message}\n{link}\nIf you did not request this, ignore this email.",
    )
    EmailActionToken.query.filter_by(user_id=user.id, purpose=purpose).delete(
        synchronize_session=False
    )
    db.session.add(EmailActionToken(
        user_id=user.id,
        purpose=purpose,
        token_hash=token_hash,
        expires_at=utcnow() + lifetime,
    ))
    db.session.commit()


def email_verification_required():
    return bool(current_app.config.get("EMAIL_VERIFICATION_REQUIRED", True))


@api.post("/auth/register")
@limiter.limit("8 per hour")
def register():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if "@" not in email or len(email) > 254:
        return jsonify({"error": "A valid email is required."}), 400
    if len(password) < 10 or len(password) > 256:
        return jsonify({"error": "Password must be 10–256 characters."}), 400
    if User.query.filter_by(email=email).first():
        return jsonify({"error": "An account with this email already exists."}), 409

    user = User(email=email)
    user.set_password(password)
    user.profile = Profile(name=str(data.get("name", "")).strip()[:60] or "New member")
    db.session.add(user)
    try:
        db.session.flush()
        if email_verification_required():
            db.session.add(EmailVerification(user_id=user.id, verified_at=None))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "An account with this email already exists."}), 409

    if email_verification_required():
        try:
            issue_email_action_token(user, "verify")
        except RuntimeError:
            current_app.logger.exception("Verification email could not be sent for user %s", user.id)
            return jsonify({
                "verification_pending": True,
                "error": "Your account was created, but the verification email could not be sent. Use Resend verification email to try again.",
            }), 503
        return jsonify({
            "verification_pending": True,
            "message": "Account created. Check your email for a verification link.",
        }), 201

    token = create_user_access_token(user)
    return jsonify({"access_token": token, "user_id": user.id}), 201


@api.post("/auth/login")
@limiter.limit("12 per hour")
@limiter.limit("8 per hour", key_func=__import__("app").get_email_rate_limit_key)
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if len(password) > 256:
        return jsonify({"error": "Incorrect email or password."}), 401
    user = User.query.filter_by(email=email).first()
    if not user or not user.check_password(password):
        return jsonify({"error": "Incorrect email or password."}), 401
    if user.profile and (user.profile.details or {}).get("_moderation_suspended"):
        return jsonify({"error": "This account is unavailable."}), 403
    verification = db.session.get(EmailVerification, user.id)
    if email_verification_required() and (not verification or not verification.verified_at):
        return jsonify({
            "error": "Please verify your email before logging in.",
            "verification_required": True,
        }), 403
    return jsonify({"access_token": create_user_access_token(user),
                    "user_id": user.id})


@api.post("/auth/email/verify")
@limiter.limit("20 per hour")
def verify_email():
    data = request.get_json(silent=True) or {}
    raw_token = str(data.get("token", "")).strip()
    if not raw_token or len(raw_token) > 256:
        return jsonify({"error": "This verification link is invalid or expired."}), 400
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    action = EmailActionToken.query.filter_by(
        token_hash=token_hash, purpose="verify", consumed_at=None
    ).with_for_update().first()
    if not action or as_utc(action.expires_at) <= utcnow():
        return jsonify({"error": "This verification link is invalid or expired."}), 400
    status = db.session.get(EmailVerification, action.user_id)
    if not status:
        status = EmailVerification(user_id=action.user_id)
        db.session.add(status)
    status.verified_at = utcnow()
    action.consumed_at = utcnow()
    db.session.query(EmailActionToken).filter(
        EmailActionToken.user_id == action.user_id,
        EmailActionToken.purpose == "verify",
        EmailActionToken.id != action.id,
        EmailActionToken.consumed_at.is_(None),
    ).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({"status": "email_verified", "message": "Email verified. You can now log in."})


@api.post("/auth/email/resend")
@limiter.limit("3 per hour")
@limiter.limit("2 per hour", key_func=__import__("app").get_email_rate_limit_key)
def resend_verification_email():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    user = None
    if email:
        user = db.session.execute(
            select(User).where(User.email == email).with_for_update()
        ).scalars().first()
    status = db.session.get(EmailVerification, user.id) if user else None
    if not user:
        current_app.logger.warning("Verification resend: no matching account")
    elif status is not None and status.verified_at is not None:
        current_app.logger.warning("Verification resend: account %s is already verified", user.id)
    else:
        current_app.logger.warning(
            "Verification resend: attempting delivery for account %s (status row missing: %s)",
            user.id, status is None,
        )
        try:
            # Accounts created before email verification was introduced have
            # no status row. Create one now so resend can issue their first link.
            if status is None:
                status = EmailVerification(user_id=user.id, verified_at=None)
                db.session.add(status)
                db.session.flush()
            issue_email_action_token(user, "verify")
            current_app.logger.warning("Verification resend: provider accepted email for account %s", user.id)
        except RuntimeError:
            db.session.rollback()
            current_app.logger.exception("Verification resend failed for user %s", user.id)
            return jsonify({"error": "The verification email could not be sent. Please try again shortly."}), 503
    return jsonify({"message": "If the account needs verification, an email will be sent shortly."})


@api.post("/auth/password/forgot")
@limiter.limit("3 per hour")
@limiter.limit("2 per hour", key_func=__import__("app").get_email_rate_limit_key)
def forgot_password():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    user = User.query.filter_by(email=email).first() if email else None
    status = db.session.get(EmailVerification, user.id) if user else None
    eligible_for_reset = (
        not email_verification_required()
        or bool(status and status.verified_at)
    )
    if user and eligible_for_reset:
        try:
            issue_email_action_token(user, "reset")
        except RuntimeError:
            current_app.logger.exception("Password reset email failed for user %s", user.id)
    return jsonify({"message": "If an eligible account exists, a password-reset email will be sent shortly."})


@api.post("/auth/account-deletion/request")
@limiter.limit("3 per hour")
@limiter.limit("2 per hour", key_func=__import__("app").get_email_rate_limit_key)
def request_account_deletion():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    if "@" in email and len(email) <= 254:
        user = db.session.execute(
            select(User).where(User.email == email).with_for_update()
        ).scalars().first()
        if user:
            try:
                issue_email_action_token(user, "delete")
            except RuntimeError:
                # Keep the response identical for known and unknown addresses.
                current_app.logger.exception(
                    "Account deletion email could not be sent for user %s", user.id
                )
    return jsonify({
        "message": "If an account with that email exists, a confirmation link will be sent shortly."
    })


@api.post("/auth/password/reset")
@limiter.limit("5 per hour")
def reset_password():
    data = request.get_json(silent=True) or {}
    raw_token = str(data.get("token", "")).strip()
    password = str(data.get("password", ""))
    if len(password) < 10 or len(password) > 256:
        return jsonify({"error": "Password must be 10–256 characters."}), 400
    if not raw_token or len(raw_token) > 256:
        return jsonify({"error": "This password-reset link is invalid or expired."}), 400
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    action = EmailActionToken.query.filter_by(
        token_hash=token_hash, purpose="reset", consumed_at=None
    ).with_for_update().first()
    if not action or as_utc(action.expires_at) <= utcnow():
        return jsonify({"error": "This password-reset link is invalid or expired."}), 400
    user = db.session.execute(
        select(User).where(User.id == action.user_id).with_for_update()
    ).scalars().first()
    if not user:
        return jsonify({"error": "This password-reset link is invalid or expired."}), 400
    user.set_password(password)
    action.consumed_at = utcnow()
    db.session.query(EmailActionToken).filter(
        EmailActionToken.user_id == user.id,
        EmailActionToken.purpose == "reset",
        EmailActionToken.id != action.id,
        EmailActionToken.consumed_at.is_(None),
    ).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({"status": "password_reset", "message": "Password reset. You can now log in."})


@api.put("/me/password")
@jwt_required()
@limiter.limit("5 per hour")
def change_password():
    user_id = int(get_jwt_identity())
    db.session.execute(
        select(User).where(User.id == user_id).with_for_update()
    ).scalars().first()
    user = current_user()
    if not user:
        return jsonify({"error": "Account not found."}), 404
    data = request.get_json(silent=True) or {}
    current_password = str(data.get("current_password", ""))
    new_password = str(data.get("new_password", ""))
    if not user.check_password(current_password):
        return jsonify({"error": "Current password is incorrect."}), 401
    if len(new_password) < 10 or len(new_password) > 256:
        return jsonify({"error": "New password must be 10–256 characters."}), 400
    user.set_password(new_password)
    # A previously issued reset link must not remain usable after the user
    # has independently changed their password.
    db.session.query(EmailActionToken).filter(
        EmailActionToken.user_id == user.id,
        EmailActionToken.purpose == "reset",
        EmailActionToken.consumed_at.is_(None),
    ).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({"status": "password_changed", "access_token": create_user_access_token(user)})


@api.get("/me")
@jwt_required()
def get_me():
    user = current_user()
    if not user:
        return jsonify({"error": "Account not found."}), 404
    return jsonify({"user_id": user.id, "email": user.email,
                    "profile": serialize_profile(user.profile, include_private=True),
                    "incoming_interests": interest_load(user.id),
                    "interest_limit": MAX_INTERESTS})


@api.put("/me/profile")
@jwt_required()
def update_profile():
    user_id = int(get_jwt_identity())
    db.session.execute(
        select(User).where(User.id == user_id).with_for_update()
    ).scalars().first()
    user = current_user()
    if not user:
        return jsonify({"error": "Account not found."}), 404
    data = request.get_json(silent=True) or {}
    profile = user.profile or Profile(user_id=user.id)
    existing_details = profile.details or {}
    moderation_suspended = bool(existing_details.get("_moderation_suspended"))
    existing_sex = existing_details.get("sex")
    incoming_details = data.get("details", {})
    if not isinstance(incoming_details, dict):
        return jsonify({"error": "Profile details must be an object."}), 400
    if existing_sex and incoming_details.get("sex", existing_sex) != existing_sex:
        return jsonify({"error": "Sex cannot be changed after profile activation."}), 400
    if (
        not existing_sex
        and incoming_details.get("sex") in ("f", "m")
        and "age" not in data
    ):
        return jsonify({"error": "Enter your age and confirm that you are at least 18."}), 400
    if existing_sex and "name" in data and str(data["name"]).strip() != profile.name:
        return jsonify({"error": "Name cannot be changed after profile activation."}), 400
    if existing_sex and "age" in data:
        try:
            if int(data["age"]) != profile.age:
                return jsonify({"error": "Age cannot be changed after profile activation."}), 400
        except (TypeError, ValueError):
            return jsonify({"error": "Age must be a number."}), 400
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
            value = str(data[field]).strip()[:limit]
            if field == "bio" and not is_allowed_profile_bio(value):
                return jsonify({
                    "error": "Profile bios cannot contain social-media handles, links, or hateful content."
                }), 400
            setattr(profile, field, value)
    if "photo_urls" in data:
        photos = data["photo_urls"]
        if not isinstance(photos, list) or len(photos) > 2:
            return jsonify({"error": "Use up to two valid JPEG, PNG, or WebP profile photos."}), 400
        normalized_photos = [normalize_profile_photo(photo) for photo in photos]
        if any(photo is None for photo in normalized_photos):
            return jsonify({"error": "Use up to two valid JPEG, PNG, or WebP profile photos under the size limit."}), 400
        profile.photo_urls = normalized_photos
    if "preferences" in data:
        preferences = data["preferences"]
        if not isinstance(preferences, dict):
            return jsonify({"error": "Preferences must be an object."}), 400
        must_have = preferences.get("mustHave", [])
        if not isinstance(must_have, list) or len(must_have) > 15 or any(
            not isinstance(item, str) or len(item) > 80 for item in must_have
        ):
            return jsonify({"error": "Must-have preferences are invalid."}), 400
        try:
            min_age = int(preferences.get("minAge", 18))
            max_age = int(preferences.get("maxAge", 45))
            max_km = int(preferences.get("maxKm", 50))
        except (TypeError, ValueError):
            return jsonify({"error": "Age and distance preferences must be numbers."}), 400
        if min_age < 18 or max_age > 99 or min_age > max_age:
            return jsonify({"error": "Age preference range must be between 18 and 99."}), 400
        if max_km < 2 or max_km > 200:
            return jsonify({"error": "Maximum distance must be between 2 and 200 km."}), 400
        mode = preferences.get("mode", "swipe")
        if mode not in ("swipe", "compat", "blind"):
            return jsonify({"error": "Choose a supported discovery mode."}), 400
        profile.preferences = {
            "minAge": min_age,
            "maxAge": max_age,
            "maxKm": max_km,
            "mode": mode,
            "mustHave": list(dict.fromkeys(must_have)),
        }
    if "details" in data:
        details = data["details"]
        if not isinstance(details, dict):
            return jsonify({"error": "Profile details must be an object."}), 400
        if details.get("sex") not in (None, "", "f", "m"):
            return jsonify({"error": "Sex must be Female or Male."}), 400
        details = dict(details)
        # Only profile fields consumed by the public profile renderer may be
        # persisted. In particular, never accept client-controlled identity,
        # verification, or search-preference fields inside this JSON object.
        details = {key: value for key, value in details.items()
                   if key in PUBLIC_PROFILE_DETAIL_FIELDS}
        details.pop("verifyConfirmed", None)
        details.pop("verificationStatus", None)
        details.pop("_moderation_suspended", None)
        # Once activated, sex is immutable even if a client omits the field.
        if existing_sex:
            details["sex"] = existing_sex
        if "verifyMethod" in details and details["verifyMethod"] not in (
            "Live Selfie Liveness Check",
            "Government ID / Passport Verification",
            "Skip for now (Unverified badge)",
        ):
            return jsonify({"error": "Choose a supported verification method."}), 400
        for field, limit in (
            ("about", 1000), ("curJob", 120), ("dreamJob", 120),
            ("passion", 160), ("religion", 80), ("diet", 80),
            ("reason", 80), ("when", 100),
        ):
            if field in details and (
                not isinstance(details[field], str) or len(details[field]) > limit
            ):
                return jsonify({"error": f"{field} must be short text."}), 400
        if "about" in details and not is_allowed_profile_bio(details["about"]):
            return jsonify({
                "error": "Profile bios cannot contain social-media handles, links, or hateful content."
            }), 400
        for field in ("firstConv", "genConv"):
            matrix = details.get(field) or {}
            allowed_topics = {"sexual", "sarcasm", "serious"}
            if not isinstance(matrix, dict) or any(
                key not in allowed_topics or value not in ("Prefer", "Avoid")
                for key, value in matrix.items()
            ):
                return jsonify({
                    "error": f"{field} must contain only supported topics with Prefer/Avoid values."
                }), 400
            details[field] = {
                key: matrix.get(key, "Prefer")
                for key in ("sexual", "sarcasm", "serious")
            }
        for field in ("mine", "flaws", "red", "green", "talkT", "knowT"):
            values = details.get(field, [])
            if not isinstance(values, list) or len(values) > 40 or any(
                not isinstance(item, str) or len(item) > 80 for item in values
            ):
                return jsonify({"error": f"{field} must be a list of up to 40 short text values."}), 400
            details[field] = list(dict.fromkeys(item.strip() for item in values if item.strip()))
        # This server-owned flag cannot be cleared by profile edits.
        if moderation_suspended:
            details["_moderation_suspended"] = True
        profile.details = details
    if "is_visible" in data:
        if not isinstance(data["is_visible"], bool):
            return jsonify({"error": "is_visible must be true or false."}), 400
        profile.is_visible = data["is_visible"] and not moderation_suspended
    if moderation_suspended:
        profile.is_visible = False
    db.session.add(profile)
    db.session.commit()
    return jsonify({"profile": serialize_profile(profile, include_private=True)})


@api.get("/discover")
@jwt_required()
def discover():
    viewer_id = int(get_jwt_identity())
    viewer = db.session.get(Profile, viewer_id)
    if not viewer or (viewer.details or {}).get("sex") not in ("f", "m"):
        return jsonify({"profiles": [], "balance": {"status": "complete_profile_required"}})
    already_seen = db.session.query(Swipe.to_user_id).filter(
        Swipe.from_user_id == viewer_id
    )
    cohort_ids = balanced_discovery_ids(viewer_id)
    cohort_size = len(cohort_ids) // 2
    if viewer_id not in cohort_ids:
        return jsonify({"profiles": [], "balance": {
            "status": "waiting", "discoverable_female": cohort_size,
            "discoverable_male": cohort_size,
            "your_profile_in_cohort": False,
            "like_pass": like_pass_metrics(viewer_id=viewer_id),
        }})
    # Scan in bounded batches until 300 eligible cards are found. Applying
    # age/dealbreaker/block/slot filters after a single LIMIT would otherwise
    # let 300 incompatible early IDs hide every compatible profile after them.
    visible_profiles = []
    blocked_ids = blocked_user_ids(viewer_id)
    success_counts = successful_meeting_counts()
    match_counts = total_match_counts()
    scan_offset = 0
    while len(visible_profiles) < 300:
        # Match-volume penalty begins after 20 matches, plus five for every
        # pair of confirmed meetings. A >=20% mutually-confirmed meeting rate
        # earns priority and protects the profile from the volume penalty.
        success_count = func.coalesce(success_counts.c.success_count, 0)
        total_count = func.coalesce(match_counts.c.total_count, 0)
        success_ratio = success_count / func.nullif(total_count, 0)
        protected = (total_count > 0) & (success_count * 5 >= total_count)
        threshold = 20 + 5 * func.cast((success_count + 1) / 2, db.Integer)
        excess_matches = case(
            (total_count > threshold, total_count - threshold), else_=0
        )
        batch = Profile.query.outerjoin(
            success_counts, success_counts.c.user_id == Profile.user_id
        ).outerjoin(
            match_counts, match_counts.c.user_id == Profile.user_id
        ).filter(
            Profile.user_id != viewer_id,
            Profile.user_id.in_(cohort_ids),
            Profile.is_visible.is_(True),
            ~Profile.user_id.in_(already_seen),
        ).order_by(
            # Qualified users (>=20%) are rewarded; among them, higher
            # success ratios rank first. Others are ordered by excess volume.
            protected.desc(),
            case((protected, func.coalesce(success_ratio, 0)), else_=0).desc(),
            excess_matches.asc(),
            success_count.asc(),
            total_count.asc(),
            Profile.user_id.asc(),
        ).offset(scan_offset).limit(300).all()
        if not batch:
            break
        scan_offset += len(batch)
        slot_counts = bulk_interest_loads(profile.user_id for profile in batch)
        for profile in batch:
            if (
                profile.user_id not in blocked_ids
                and slot_counts.get(profile.user_id, 0) < MAX_INTERESTS
                and passes_mutual_preferences(viewer, profile)
            ):
                visible_profiles.append(profile)
                if len(visible_profiles) >= 300:
                    break
    verification_statuses = latest_verification_statuses(
        profile.user_id for profile in visible_profiles
    )
    visible = [
        serialize_profile(
            profile,
            verification_status=verification_statuses.get(profile.user_id, "unverified"),
        )
        for profile in visible_profiles
    ]
    counts = {"f": cohort_size, "m": cohort_size}
    return jsonify({"profiles": visible, "balance": {
        "status": "balanced" if cohort_ids else "waiting",
        "discoverable_female": counts["f"], "discoverable_male": counts["m"],
        "your_profile_in_cohort": viewer_id in cohort_ids,
        "like_pass": like_pass_metrics(viewer_id=viewer_id),
    }})


@api.post("/discover/<int:target_id>/view")
@jwt_required()
@limiter.limit("300 per hour")
def record_discovery_view(target_id):
    viewer_id = int(get_jwt_identity())
    if target_id == viewer_id:
        return jsonify({"error": "Profile not found."}), 404
    try:
        # Serialize impression writes with blocking, profile visibility changes
        # and account deletion so a stale card cannot survive those actions.
        locked_users = db.session.execute(
            select(User).where(User.id.in_([viewer_id, target_id]))
            .order_by(User.id).with_for_update()
        ).scalars().all()
        if len(locked_users) != 2:
            db.session.rollback()
            return jsonify({"error": "This profile is no longer available to view."}), 409
        viewer = db.session.get(Profile, viewer_id)
        candidate = db.session.get(Profile, target_id)
        if (
            not viewer or not candidate
            or viewer_id not in balanced_discovery_ids(viewer_id)
            or target_id not in balanced_discovery_ids(viewer_id)
            or not passes_mutual_preferences(viewer, candidate)
            or is_blocked_either_way(viewer_id, target_id)
            or interest_load(target_id) >= MAX_INTERESTS
            or Swipe.query.filter_by(from_user_id=viewer_id, to_user_id=target_id).first()
        ):
            db.session.rollback()
            return jsonify({"error": "This profile is no longer available to view."}), 409
        record_profile_impression(viewer_id, target_id)
        db.session.commit()
        return jsonify({"status": "recorded"})
    except Exception:
        db.session.rollback()
        raise


@api.post("/interactions")
@jwt_required()
@limiter.limit("120 per hour")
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
        if is_blocked_either_way(actor_id, target_id):
            db.session.rollback()
            return jsonify({"error": "This profile is unavailable."}), 404
        actor_profile = db.session.get(Profile, actor_id)
        target_profile = db.session.get(Profile, target_id)
        if not actor_profile or not target_profile:
            db.session.rollback()
            return jsonify({"error": "Complete both profiles before interacting."}), 409
        # Both likes and passes must correspond to a profile the user was
        # actually eligible to see. Otherwise API callers could manufacture
        # exposure records for hidden, full, or incompatible profiles.
        cohort_ids = balanced_discovery_ids(actor_id)
        if (
            actor_id not in cohort_ids
            or target_id not in cohort_ids
            or (actor_profile.details or {}).get("sex") not in ("f", "m")
            or (target_profile.details or {}).get("sex") not in ("f", "m")
            or not passes_mutual_preferences(actor_profile, target_profile)
        ):
            db.session.rollback()
            return jsonify({"error": "This profile does not meet discovery eligibility or both users' preferences."}), 409
        # A full recipient cannot accept another like, but a pass should
        # still be allowed for a card the user was already shown before the
        # recipient filled their final slot.
        if action == "like" and interest_load(target_id) >= MAX_INTERESTS:
            db.session.rollback()
            return jsonify({"error": "This person has reached the limit of 5 incoming interests."}), 409
        existing = Swipe.query.filter_by(from_user_id=actor_id, to_user_id=target_id).first()
        if existing:
            return jsonify({"error": "You've already made a decision on this profile."}), 409
        reciprocal = Swipe.query.filter_by(
            from_user_id=target_id, to_user_id=actor_id, action="like"
        ).first()
        # A recorded swipe is also an exposure, even if the client reached
        # this endpoint without first reporting the displayed card.
        record_profile_impression(actor_id, target_id)
        swipe = Swipe(from_user_id=actor_id, to_user_id=target_id, action=action)
        db.session.add(swipe)
        db.session.flush()
        match_data = None
        if action == "like" and reciprocal:
            low, high = sorted((actor_id, target_id))
            match = Match.query.filter_by(user_low_id=low, user_high_id=high).first()
            if not match:
                match = Match(user_low_id=low, user_high_id=high)
                db.session.add(match)
                db.session.flush()
            elif match.ended_at is not None and match.ended_reason == "blocked":
                # Swipe history is deleted on block so people can reconnect
                # after an unblock. Reuse the unique pair row, but never revive
                # the previous conversation or its meeting outcomes.
                Report.query.filter_by(match_id=match.id).update(
                    {Report.match_id: None}, synchronize_session=False
                )
                Message.query.filter_by(match_id=match.id).delete(
                    synchronize_session=False
                )
                MatchOutcome.query.filter_by(match_id=match.id).delete(
                    synchronize_session=False
                )
                match.created_at = utcnow()
                match.last_message_at = match.created_at
                match.ended_at = None
                match.ended_reason = None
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
        if reciprocal or existing_match or is_blocked_either_way(user_id, swipe.from_user_id):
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
        record_profile_impression(user_id, sender_id)
        db.session.add(Swipe(from_user_id=user_id, to_user_id=sender_id, action="pass"))
        db.session.commit()
        return jsonify({"status": "rejected", "incoming_interests": interest_load(user_id)})
    except Exception:
        db.session.rollback()
        raise


@api.post("/users/<int:target_id>/block")
@jwt_required()
def block_user(target_id):
    user_id = int(get_jwt_identity())
    if target_id == user_id or not db.session.get(User, target_id):
        return jsonify({"error": "Profile not found."}), 404
    try:
        # Use the same account locks as likes and rejections. This makes a block
        # atomic with respect to a concurrent like or match involving either user.
        locked_users = db.session.execute(
            select(User).where(User.id.in_([user_id, target_id]))
            .order_by(User.id).with_for_update()
        ).scalars().all()
        if len(locked_users) != 2:
            db.session.rollback()
            return jsonify({"error": "Profile not found."}), 404
        existing = Block.query.filter_by(
            blocker_id=user_id, blocked_id=target_id
        ).first()
        if not existing:
            db.session.add(Block(blocker_id=user_id, blocked_id=target_id))
        low, high = sorted((user_id, target_id))
        match = Match.query.filter_by(
            user_low_id=low, user_high_id=high
        ).first()
        if match:
            # Even a previously expired conversation must become a blocked
            # lifecycle record so an eventual unblock can start a clean match.
            match.ended_at = utcnow()
            match.ended_reason = "blocked"
        # Remove both directions of swipe history. Otherwise an old pending
        # like can reappear after unblocking and push the recipient above the
        # five-slot cap when a replacement like arrived in the meantime.
        Swipe.query.filter(or_(
            and_(Swipe.from_user_id == user_id, Swipe.to_user_id == target_id),
            and_(Swipe.from_user_id == target_id, Swipe.to_user_id == user_id),
        )).delete(synchronize_session=False)
        ProfileImpression.query.filter(or_(
            and_(ProfileImpression.viewer_id == user_id, ProfileImpression.profile_id == target_id),
            and_(ProfileImpression.viewer_id == target_id, ProfileImpression.profile_id == user_id),
        )).delete(synchronize_session=False)
        db.session.commit()
        return jsonify({"status": "blocked"})
    except Exception:
        db.session.rollback()
        raise


@api.delete("/users/<int:target_id>/block")
@jwt_required()
def unblock_user(target_id):
    user_id = int(get_jwt_identity())
    if target_id == user_id or not db.session.get(User, target_id):
        return jsonify({"error": "Profile not found."}), 404
    try:
        db.session.execute(
            select(User).where(User.id.in_([user_id, target_id]))
            .order_by(User.id).with_for_update()
        ).scalars().all()
        Block.query.filter_by(blocker_id=user_id, blocked_id=target_id).delete()
        db.session.commit()
        return jsonify({"status": "unblocked"})
    except Exception:
        db.session.rollback()
        raise


@api.get("/blocks")
@jwt_required()
def list_blocks():
    user_id = int(get_jwt_identity())
    rows = Block.query.filter_by(blocker_id=user_id).order_by(Block.created_at.desc()).all()
    profiles = [serialize_profile(db.session.get(Profile, row.blocked_id)) for row in rows]
    return jsonify({"blocked": [p for p in profiles if p]})


@api.post("/reports")
@jwt_required()
@limiter.limit("5 per day")
@limiter.limit("5 per day", key_func=__import__("app").get_authenticated_rate_limit_key)
def create_report():
    user_id = int(get_jwt_identity())
    data = request.get_json(silent=True) or {}
    try:
        reported_id = int(data.get("reported_user_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "reported_user_id is required."}), 400
    if reported_id == user_id or not db.session.get(User, reported_id):
        return jsonify({"error": "Reported profile not found."}), 404
    reason = str(data.get("reason", "")).strip()[:80]
    description = str(data.get("description", "")).strip()[:2000]
    if not reason:
        return jsonify({"error": "Choose a report reason."}), 400
    match_id = data.get("match_id")
    if match_id is None:
        return jsonify({"error": "Reports must be associated with a conversation you participated in."}), 400
    if match_id is not None:
        try:
            match_id = int(match_id)
        except (TypeError, ValueError):
            return jsonify({"error": "match_id must be an integer."}), 400
        match = get_authorized_match(match_id, user_id)
        if not match or reported_id not in (match.user_low_id, match.user_high_id):
            return jsonify({"error": "That report is not associated with your match."}), 403
    db.session.add(Report(reporter_id=user_id, reported_user_id=reported_id,
                          match_id=match_id, reason=reason, description=description))
    db.session.commit()
    return jsonify({"status": "received"}), 201


@api.post("/verification/request")
@jwt_required()
@limiter.limit("3 per day")
@limiter.limit("3 per day", key_func=__import__("app").get_authenticated_rate_limit_key)
def request_verification():
    user_id = int(get_jwt_identity())
    # Serialize duplicate submissions for the same account.
    db.session.execute(
        select(User).where(User.id == user_id).with_for_update()
    ).scalars().first()
    data = request.get_json(silent=True) or {}
    method = str(data.get("method", "")).strip()
    allowed = {"Live Selfie Liveness Check", "Government ID / Passport Verification"}
    if method not in allowed:
        return jsonify({"error": "Choose a supported verification method."}), 400
    current = VerificationRequest.query.filter_by(user_id=user_id).order_by(
        VerificationRequest.submitted_at.desc()
    ).first()
    if current and current.status == "pending":
        return jsonify({"status": "pending", "request_id": current.id})
    if current and current.status == "approved":
        return jsonify({"status": "approved", "request_id": current.id})
    row = VerificationRequest(user_id=user_id, method=method)
    db.session.add(row)
    db.session.commit()
    return jsonify({"status": "pending", "request_id": row.id}), 201


def require_admin():
    expected = os.getenv("ADMIN_REVIEW_TOKEN", "")
    supplied = request.headers.get("X-Admin-Token", "")
    return bool(expected) and hmac.compare_digest(expected, supplied)


def admin_queue_page():
    try:
        limit = int(request.args.get("limit", 50))
        after_id = int(request.args.get("after_id", 0))
    except (TypeError, ValueError):
        return None
    if not 1 <= limit <= 100 or after_id < 0:
        return None
    return limit, after_id


@api.get("/admin/reports")
@limiter.limit("10 per minute")
def admin_reports():
    if not require_admin():
        return jsonify({"error": "Not found."}), 404
    page = admin_queue_page()
    if page is None:
        return jsonify({"error": "Use a limit from 1 to 100 and a non-negative after_id."}), 400
    limit, after_id = page
    query = Report.query.filter_by(status="open")
    if after_id:
        query = query.filter(Report.id > after_id)
    rows = query.order_by(Report.id.asc()).limit(limit + 1).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    profile_ids = {
        user_id for row in rows
        for user_id in (row.reporter_id, row.reported_user_id)
        if user_id is not None
    }
    profiles = {
        profile.user_id: profile
        for profile in Profile.query.filter(Profile.user_id.in_(profile_ids)).all()
    } if profile_ids else {}
    return jsonify({
        "reports": [{
            "id": row.id,
            "reporter_id": row.reporter_id,
            "reporter_name": profiles[row.reporter_id].name if row.reporter_id in profiles else None,
            "reported_user_id": row.reported_user_id,
            "reported_name": profiles[row.reported_user_id].name if row.reported_user_id in profiles else None,
            "match_id": row.match_id,
            "reason": row.reason,
            "description": row.description,
            "created_at": as_utc(row.created_at).isoformat(),
        } for row in rows],
        "has_more": has_more,
        "next_cursor": rows[-1].id if has_more and rows else None,
    })


@api.post("/admin/reports/<int:report_id>")
@limiter.limit("10 per minute")
def review_report(report_id):
    if not require_admin():
        return jsonify({"error": "Not found."}), 404
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("reviewed", "dismissed", "actioned"):
        return jsonify({"error": "Invalid report status."}), 400
    # Match account deletion's User -> Report lock order. Locking the report
    # first can deadlock against deletion, which holds the user row while
    # clearing report foreign keys.
    initial = db.session.get(Report, report_id)
    if not initial or initial.status != "open":
        return jsonify({"error": "Open report not found."}), 404
    reported_user_id = initial.reported_user_id if status == "actioned" else None
    if reported_user_id:
        db.session.execute(
            select(User).where(User.id == reported_user_id).with_for_update()
        ).scalars().first()
    row = Report.query.filter_by(id=report_id).with_for_update().first()
    if not row or row.status != "open":
        return jsonify({"error": "Open report not found."}), 404
    row.status = status
    if status == "actioned" and row.reported_user_id == reported_user_id and reported_user_id:
        reported_profile = db.session.get(Profile, reported_user_id)
        if reported_profile:
            reported_profile.is_visible = False
            reported_profile.details = {
                **(reported_profile.details or {}),
                "_moderation_suspended": True,
            }
        active_matches = Match.query.filter(
            Match.ended_at.is_(None),
            or_(Match.user_low_id == reported_user_id,
                Match.user_high_id == reported_user_id),
        ).order_by(Match.id).with_for_update().all()
        for match in active_matches:
            match.ended_at = utcnow()
            match.ended_reason = "moderation"
        # Remove this account's likes/passes so it cannot continue occupying
        # other people's incoming-interest slots or remain in their like queues.
        Swipe.query.filter(or_(
            Swipe.from_user_id == reported_user_id,
            Swipe.to_user_id == reported_user_id,
        )).delete(synchronize_session=False)
        ProfileImpression.query.filter(or_(
            ProfileImpression.viewer_id == reported_user_id,
            ProfileImpression.profile_id == reported_user_id,
        )).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({"status": row.status})


@api.get("/admin/verifications")
@limiter.limit("10 per minute")
def admin_verifications():
    if not require_admin():
        return jsonify({"error": "Not found."}), 404
    page = admin_queue_page()
    if page is None:
        return jsonify({"error": "Use a limit from 1 to 100 and a non-negative after_id."}), 400
    limit, after_id = page
    query = VerificationRequest.query.filter_by(status="pending")
    if after_id:
        query = query.filter(VerificationRequest.id > after_id)
    rows = query.order_by(VerificationRequest.id.asc()).limit(limit + 1).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    user_ids = {row.user_id for row in rows}
    users = {
        user.id: user for user in User.query.filter(User.id.in_(user_ids)).all()
    } if user_ids else {}
    profiles = {
        profile.user_id: profile
        for profile in Profile.query.filter(Profile.user_id.in_(user_ids)).all()
    } if user_ids else {}
    return jsonify({
        "requests": [{
            "id": row.id,
            "user_id": row.user_id,
            "method": row.method,
            "email": users[row.user_id].email if row.user_id in users else None,
            "profile_name": profiles[row.user_id].name if row.user_id in profiles else None,
            "submitted_at": as_utc(row.submitted_at).isoformat(),
        } for row in rows],
        "has_more": has_more,
        "next_cursor": rows[-1].id if has_more and rows else None,
    })


@api.post("/admin/verifications/<int:request_id>")
@limiter.limit("10 per minute")
def review_verification(request_id):
    if not require_admin():
        return jsonify({"error": "Not found."}), 404
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("approved", "rejected"):
        return jsonify({"error": "status must be approved or rejected."}), 400
    # Account deletion locks User before deleting verification rows; use the
    # same order here to avoid a User <-> VerificationRequest deadlock.
    initial = db.session.get(VerificationRequest, request_id)
    if not initial or initial.status != "pending":
        return jsonify({"error": "Pending request not found."}), 404
    db.session.execute(
        select(User).where(User.id == initial.user_id).with_for_update()
    ).scalars().first()
    row = VerificationRequest.query.filter_by(id=request_id).with_for_update().first()
    if not row or row.status != "pending":
        return jsonify({"error": "Pending request not found."}), 404
    note = str(data.get("note", "")).strip()[:500]
    if status == "approved" and not note:
        return jsonify({"error": "A reviewer note is required when approving identity verification."}), 400
    row.status = status
    row.reviewer_note = note
    row.reviewed_at = utcnow()
    db.session.commit()
    return jsonify({"status": row.status})


def delete_user_account(user):
    user_id = user.id
    match_ids = [row.id for row in Match.query.filter(or_(
        Match.user_low_id == user_id, Match.user_high_id == user_id
    )).all()]
    if match_ids:
        # Preserve moderation/audit reports while removing their match link.
        Report.query.filter(Report.match_id.in_(match_ids)).update(
            {Report.match_id: None}, synchronize_session=False
        )
        MatchOutcome.query.filter(MatchOutcome.match_id.in_(match_ids)).delete(synchronize_session=False)
        Message.query.filter(Message.match_id.in_(match_ids)).delete(synchronize_session=False)
    MatchOutcome.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    Match.query.filter(or_(Match.user_low_id == user_id, Match.user_high_id == user_id)).delete(synchronize_session=False)
    Swipe.query.filter(or_(Swipe.from_user_id == user_id, Swipe.to_user_id == user_id)).delete(synchronize_session=False)
    ProfileImpression.query.filter(or_(
        ProfileImpression.viewer_id == user_id,
        ProfileImpression.profile_id == user_id,
    )).delete(synchronize_session=False)
    Block.query.filter(or_(Block.blocker_id == user_id, Block.blocked_id == user_id)).delete(synchronize_session=False)
    Report.query.filter(Report.reporter_id == user_id).update({Report.reporter_id: None}, synchronize_session=False)
    Report.query.filter(Report.reported_user_id == user_id).update({Report.reported_user_id: None}, synchronize_session=False)
    VerificationRequest.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    EmailVerification.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    EmailActionToken.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    db.session.delete(user)
    db.session.commit()


@api.delete("/me")
@jwt_required()
@limiter.limit("3 per hour")
def delete_account():
    user_id = int(get_jwt_identity())
    data = request.get_json(silent=True) or {}
    try:
        # Lock and refresh the account before checking its password. Checking
        # before the lock permits a password change to race with deletion:
        # an old password could be accepted after a newer one was committed.
        user = db.session.execute(
            select(User).where(User.id == user_id).with_for_update()
            .execution_options(populate_existing=True)
        ).scalars().first()
        if not user:
            db.session.rollback()
            return jsonify({"error": "Account not found."}), 404
        if not user.check_password(str(data.get("password", ""))):
            db.session.rollback()
            return jsonify({"error": "Enter your current password to delete this account."}), 401
        delete_user_account(user)
        return jsonify({"status": "deleted"})
    except Exception:
        db.session.rollback()
        raise


@api.post("/auth/account-deletion/confirm")
@limiter.limit("5 per hour")
def confirm_account_deletion():
    data = request.get_json(silent=True) or {}
    raw_token = str(data.get("token", "")).strip()
    if not raw_token or len(raw_token) > 256:
        return jsonify({"error": "This account-deletion link is invalid or expired."}), 400
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    initial = EmailActionToken.query.filter_by(
        token_hash=token_hash, purpose="delete", consumed_at=None
    ).first()
    if not initial or as_utc(initial.expires_at) <= utcnow():
        return jsonify({"error": "This account-deletion link is invalid or expired."}), 400
    try:
        # Keep the same User -> EmailActionToken lock order as other account
        # lifecycle operations, and re-check the token after acquiring locks.
        user = db.session.execute(
            select(User).where(User.id == initial.user_id).with_for_update()
            .execution_options(populate_existing=True)
        ).scalars().first()
        action = EmailActionToken.query.filter_by(
            id=initial.id, token_hash=token_hash, purpose="delete", consumed_at=None
        ).with_for_update().first()
        if not user or not action or as_utc(action.expires_at) <= utcnow():
            db.session.rollback()
            return jsonify({"error": "This account-deletion link is invalid or expired."}), 400
        delete_user_account(user)
        return jsonify({"status": "deleted"})
    except Exception:
        db.session.rollback()
        raise


@api.post("/discover/blind-date")
@jwt_required()
@limiter.limit("10 per hour")
def blind_date():
    user_id = int(get_jwt_identity())
    viewer = db.session.get(Profile, user_id)
    if not viewer:
        return jsonify({"error": "Complete your profile first."}), 400
    if interest_load(user_id) >= MAX_INTERESTS:
        return jsonify({"error": "Your five interest slots are full."}), 409
    already_seen = db.session.query(Swipe.to_user_id).filter(Swipe.from_user_id == user_id)
    cohort_ids = balanced_discovery_ids(user_id)
    if user_id not in cohort_ids:
        return jsonify({"error": "Your profile is waiting for a balanced discovery cohort."}), 409
    candidates = Profile.query.filter(
        Profile.user_id != user_id,
        Profile.user_id.in_(cohort_ids),
        Profile.is_visible.is_(True),
        ~Profile.user_id.in_(already_seen),
    ).all()
    candidate_ids = [p.user_id for p in candidates]
    blocked_ids = blocked_user_ids(user_id)
    slot_counts = bulk_interest_loads(candidate_ids)
    reciprocal_ids = {
        row[0] for row in db.session.query(Swipe.from_user_id).filter(
            Swipe.from_user_id.in_(candidate_ids),
            Swipe.to_user_id == user_id,
        ).all()
    }
    candidates = [
        profile for profile in candidates
        if profile.user_id not in blocked_ids
        and profile.user_id not in reciprocal_ids
        and slot_counts.get(profile.user_id, 0) < MAX_INTERESTS
        and passes_mutual_preferences(viewer, profile)
    ]
    if not candidates:
        return jsonify({"error": "No eligible blind-date participants are available right now."}), 404
    candidate = random.choice(candidates)
    low, high = sorted((user_id, candidate.user_id))
    try:
        db.session.execute(
            select(User).where(User.id.in_([user_id, candidate.user_id]))
            .order_by(User.id).with_for_update()
        ).scalars().all()
        # Candidate selection happens before acquiring the account locks. Refresh
        # both profiles and repeat every eligibility check after locking so a
        # concurrent profile edit, visibility change, or cohort rebalance cannot
        # turn a stale candidate into an unintended match.
        db.session.expire(viewer)
        db.session.expire(candidate)
        viewer = db.session.get(Profile, user_id)
        candidate = db.session.get(Profile, candidate.user_id)
        cohort_ids = balanced_discovery_ids(user_id)
        if (
            not viewer or not candidate
            or user_id not in cohort_ids
            or candidate.user_id not in cohort_ids
            or not passes_mutual_preferences(viewer, candidate)
            or not viewer.is_visible or not candidate.is_visible
            or is_blocked_either_way(user_id, candidate.user_id)
        ):
            db.session.rollback()
            return jsonify({"error": "That participant is no longer eligible."}), 409
        if interest_load(user_id) >= MAX_INTERESTS or interest_load(candidate.user_id) >= MAX_INTERESTS:
            db.session.rollback()
            return jsonify({"error": "A participant has filled all five interest slots."}), 409
        if Swipe.query.filter_by(from_user_id=user_id, to_user_id=candidate.user_id).first() or Swipe.query.filter_by(
            from_user_id=candidate.user_id, to_user_id=user_id
        ).first():
            db.session.rollback()
            return jsonify({"error": "That participant is no longer available."}), 409
        record_profile_impression(user_id, candidate.user_id)
        record_profile_impression(candidate.user_id, user_id)
        db.session.add(Swipe(from_user_id=user_id, to_user_id=candidate.user_id, action="like"))
        db.session.add(Swipe(from_user_id=candidate.user_id, to_user_id=user_id, action="like"))
        match = Match(user_low_id=low, user_high_id=high)
        db.session.add(match)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return jsonify({"match_id": match.id, "status": "matched"}), 201


@api.get("/matches/history")
@jwt_required()
def match_history():
    user_id = int(get_jwt_identity())
    now = utcnow()
    stale = Match.query.filter(
        Match.ended_at.is_(None),
        Match.last_message_at <= now - MATCH_TTL,
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    ).with_for_update().all()
    for match in stale:
        # Recheck after acquiring the row lock: a concurrent message may have
        # extended the conversation while this request was waiting.
        if match.ended_at is None and as_utc(match.last_message_at) + MATCH_TTL <= utcnow():
            match.ended_at = utcnow()
            match.ended_reason = "expired"
    if stale:
        db.session.commit()

    rows = Match.query.filter(
        Match.ended_at.is_not(None),
        Match.ended_reason.in_(("expired", "unmatched")),
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    ).order_by(Match.ended_at.desc()).limit(50).all()
    results = []
    for match in rows:
        other_id = match.user_high_id if match.user_low_id == user_id else match.user_low_id
        outcome = MatchOutcome.query.filter_by(match_id=match.id, user_id=user_id).first()
        reports = MatchOutcome.query.filter_by(match_id=match.id).all()
        met_reports = sum(1 for report in reports if report.outcome == "met")
        meeting_status = (
            "confirmed" if len(reports) == 2 and met_reports == 2
            else "not_confirmed" if len(reports) == 2
            else "awaiting" if outcome and outcome.outcome == "met"
            else "unreported"
        )
        results.append({
            "id": match.id,
            "other": serialize_profile(db.session.get(Profile, other_id)),
            "ended_at": as_utc(match.ended_at).isoformat(),
            "reason": match.ended_reason,
            "outcome": outcome.outcome if outcome else None,
            "meeting_status": meeting_status,
        })
    return jsonify({"history": results})


@api.post("/matches/<int:match_id>/outcome")
@jwt_required()
def record_match_outcome(match_id):
    user_id = int(get_jwt_identity())
    match = Match.query.filter(
        Match.id == match_id,
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    ).with_for_update().first()
    if not match:
        return jsonify({"error": "Match not found."}), 404
    if match.ended_at is None and as_utc(match.last_message_at) + MATCH_TTL <= utcnow():
        match.ended_at = utcnow()
        match.ended_reason = "expired"
        db.session.commit()
    if match.ended_at is None or match.ended_reason not in ("expired", "unmatched"):
        return jsonify({"error": "Outcomes can be recorded after an expired or ended conversation."}), 409
    data = request.get_json(silent=True) or {}
    outcome = data.get("outcome")
    if outcome not in ("met", "did_not_work"):
        return jsonify({"error": "outcome must be 'met' or 'did_not_work'."}), 400
    existing = MatchOutcome.query.filter_by(match_id=match.id, user_id=user_id).first()
    if existing:
        return jsonify({"error": "You have already recorded an outcome for this conversation."}), 409
    db.session.add(MatchOutcome(match_id=match.id, user_id=user_id, outcome=outcome))
    db.session.commit()
    return jsonify({"status": "recorded", "outcome": outcome}), 201


@api.get("/matches")
@jwt_required()
def list_matches():
    user_id = int(get_jwt_identity())
    now = utcnow()
    matches = Match.query.filter(
        Match.ended_at.is_(None),
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    ).with_for_update().all()
    for match in matches:
        # Row locks serialize expiry with message sends and explicit endings.
        if match.ended_at is None and as_utc(match.last_message_at) + MATCH_TTL <= utcnow():
            match.ended_at = utcnow()
            match.ended_reason = "expired"
    db.session.commit()
    matches = active_match_query(user_id).all()
    return jsonify({"matches": [serialize_match(m, user_id) for m in matches]})


def get_authorized_match(match_id, user_id):
    # The row lock is shared by message sends, reads, expiry and explicit ending.
    match = Match.query.filter(
        Match.id == match_id,
        or_(Match.user_low_id == user_id, Match.user_high_id == user_id),
    ).with_for_update().first()
    if match and match.ended_at is None and as_utc(match.last_message_at) + MATCH_TTL <= utcnow():
        match.ended_at = utcnow()
        match.ended_reason = "expired"
        db.session.commit()
    if match and match.ended_at is None and is_blocked_either_way(match.user_low_id, match.user_high_id):
        match.ended_at = utcnow()
        match.ended_reason = "blocked"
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
    try:
        limit = int(request.args.get("limit", 100))
    except (TypeError, ValueError):
        return jsonify({"error": "Message limit must be an integer."}), 400
    if not 1 <= limit <= 200:
        return jsonify({"error": "Message limit must be between 1 and 200."}), 400

    before_raw = request.args.get("before_id")
    after_raw = request.args.get("after_id")
    if before_raw is not None and after_raw is not None:
        return jsonify({"error": "Use before_id or after_id, not both."}), 400
    cursor = None
    if before_raw is not None or after_raw is not None:
        try:
            cursor = int(before_raw if before_raw is not None else after_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "Message cursor must be an integer."}), 400
        if cursor < 1:
            return jsonify({"error": "Message cursor must be positive."}), 400

    query = Message.query.filter_by(match_id=match.id)
    if before_raw is not None:
        rows = query.filter(Message.id < cursor).order_by(
            Message.id.desc()
        ).limit(limit + 1).all()
        has_more = len(rows) > limit
        messages = list(reversed(rows[:limit]))
    elif after_raw is not None:
        rows = query.filter(Message.id > cursor).order_by(
            Message.id.asc()
        ).limit(limit + 1).all()
        has_more = len(rows) > limit
        messages = rows[:limit]
    else:
        rows = query.order_by(Message.id.desc()).limit(limit + 1).all()
        has_more = len(rows) > limit
        messages = list(reversed(rows[:limit]))

    return jsonify({
        "messages": [{
            "id": m.id, "sender_id": m.sender_id, "body": m.body,
            "created_at": as_utc(m.created_at).isoformat()
        } for m in messages],
        "has_more": has_more,
        "oldest_message_id": messages[0].id if messages else None,
        "newest_message_id": messages[-1].id if messages else None,
    })


@api.post("/matches/<int:match_id>/messages")
@jwt_required()
@limiter.limit("180 per minute")
@limiter.limit("120 per minute", key_func=__import__("app").get_authenticated_rate_limit_key)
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
