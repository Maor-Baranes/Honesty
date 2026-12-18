from datetime import datetime, timezone
from werkzeug.security import generate_password_hash, check_password_hash

from . import db


def utcnow():
    return datetime.now(timezone.utc)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    profile = db.relationship("Profile", back_populates="user", uselist=False,
                              cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Profile(db.Model):
    __tablename__ = "profiles"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                        primary_key=True)
    name = db.Column(db.String(60), nullable=False, default="")
    age = db.Column(db.Integer, nullable=False, default=18)
    bio = db.Column(db.String(1000), nullable=False, default="")
    city = db.Column(db.String(100), nullable=False, default="")
    country = db.Column(db.String(100), nullable=False, default="")
    photo_urls = db.Column(db.JSON, nullable=False, default=list)
    preferences = db.Column(db.JSON, nullable=False, default=dict)
    details = db.Column(db.JSON, nullable=False, default=dict)
    is_visible = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow,
                           onupdate=utcnow)
    user = db.relationship("User", back_populates="profile")


class Swipe(db.Model):
    __tablename__ = "swipes"
    __table_args__ = (db.UniqueConstraint("from_user_id", "to_user_id",
                                          name="uq_swipe_direction"),)

    id = db.Column(db.Integer, primary_key=True)
    from_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    to_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    action = db.Column(db.String(8), nullable=False)  # like | pass
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class ProfileImpression(db.Model):
    __tablename__ = "profile_impressions"
    __table_args__ = (db.UniqueConstraint("viewer_id", "profile_id",
                                          name="uq_profile_impression_pair"),)

    id = db.Column(db.Integer, primary_key=True)
    viewer_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                          nullable=False, index=True)
    profile_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class ProfileImpressionBackfill(db.Model):
    __tablename__ = "profile_impression_backfill"

    id = db.Column(db.Integer, primary_key=True)
    completed_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class Match(db.Model):
    __tablename__ = "matches"
    __table_args__ = (db.UniqueConstraint("user_low_id", "user_high_id",
                                          name="uq_match_pair"),)

    id = db.Column(db.Integer, primary_key=True)
    user_low_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                            nullable=False, index=True)
    user_high_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    last_message_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    ended_at = db.Column(db.DateTime(timezone=True), nullable=True)
    ended_reason = db.Column(db.String(30), nullable=True)


class Message(db.Model):
    __tablename__ = "messages"

    id = db.Column(db.Integer, primary_key=True)
    match_id = db.Column(db.Integer, db.ForeignKey("matches.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                          nullable=False, index=True)
    body = db.Column(db.String(2000), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class Block(db.Model):
    __tablename__ = "blocks"
    __table_args__ = (db.UniqueConstraint("blocker_id", "blocked_id",
                                          name="uq_block_direction"),)

    id = db.Column(db.Integer, primary_key=True)
    blocker_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    blocked_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class Report(db.Model):
    __tablename__ = "reports"

    id = db.Column(db.Integer, primary_key=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"),
                            nullable=True, index=True)
    reported_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"),
                                 nullable=True, index=True)
    match_id = db.Column(db.Integer, db.ForeignKey("matches.id", ondelete="SET NULL"),
                         nullable=True, index=True)
    reason = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(2000), nullable=False, default="")
    status = db.Column(db.String(20), nullable=False, default="open")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class MatchOutcome(db.Model):
    __tablename__ = "match_outcomes"
    __table_args__ = (db.UniqueConstraint("match_id", "user_id",
                                          name="uq_match_outcome_user"),)

    id = db.Column(db.Integer, primary_key=True)
    match_id = db.Column(db.Integer, db.ForeignKey("matches.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    outcome = db.Column(db.String(20), nullable=False)  # met | did_not_work
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class VerificationRequest(db.Model):
    __tablename__ = "verification_requests"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    method = db.Column(db.String(80), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="pending")
    reviewer_note = db.Column(db.String(500), nullable=False, default="")
    submitted_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)


class EmailVerification(db.Model):
    __tablename__ = "email_verifications"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                        primary_key=True)
    verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class EmailActionToken(db.Model):
    __tablename__ = "email_action_tokens"
    __table_args__ = (
        db.Index("ix_email_action_user_purpose", "user_id", "purpose"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    purpose = db.Column(db.String(24), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    consumed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
