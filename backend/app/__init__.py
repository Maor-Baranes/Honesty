import os
import hashlib
from datetime import timedelta

from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_jwt_extended import JWTManager, get_jwt_identity
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from dotenv import load_dotenv
import ipaddress
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

load_dotenv()

def get_email_rate_limit_key():
    # Per-account rate-limit key for authentication and email actions.
    # Hash normalized email so raw identifiers are not stored by the limiter.
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    if not email:
        return get_client_ip()
    return "email:" + hashlib.sha256(email.encode("utf-8")).hexdigest()


def get_authenticated_rate_limit_key():
    # Keep authenticated write limits attached to the account, not its IP.
    # Hash the identity so limiter storage does not expose account identifiers.
    try:
        identity = get_jwt_identity()
    except (RuntimeError, Exception):
        identity = None
    if identity is None:
        return get_client_ip()
    digest = hashlib.sha256(str(identity).encode("utf-8")).hexdigest()
    return "user:" + digest


def get_client_ip():
    # Render routes web traffic through Cloudflare. Unlike X-Forwarded-For,
    # which can preserve caller-supplied values, CF-Connecting-IP is set by
    # Cloudflare to the visitor address. Never trust the leftmost XFF entry
    # for security-sensitive rate-limit keys.
    candidate = request.headers.get("CF-Connecting-IP", "").strip()
    if candidate:
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    return get_remote_address()


db = SQLAlchemy()
migrate = Migrate()
jwt = JWTManager()
limiter = Limiter(
    key_func=get_client_ip,
    default_limits=["1200 per hour", "20000 per day"],
    storage_uri=os.getenv("RATELIMIT_STORAGE_URI", "memory://"),
    headers_enabled=True,
)


def env_bool(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def validate_production_config(config, environ=None):
    """Fail closed on Render rather than silently using public development secrets."""
    environ = os.environ if environ is None else environ
    if environ.get("RENDER_SERVICE_ID") and not config.get("TESTING"):
        required_secrets = {
            "SECRET_KEY": "dev-only-change-me",
            "JWT_SECRET_KEY": "dev-jwt-only-change-me",
        }
        for key, development_value in required_secrets.items():
            value = config.get(key)
            if not value or value == development_value:
                raise RuntimeError(
                    f"{key} must be explicitly configured with a production secret on Render."
                )
        database_uri = str(config.get("SQLALCHEMY_DATABASE_URI", ""))
        if not database_uri.startswith("postgresql+"):
            raise RuntimeError(
                "DATABASE_URL must point to PostgreSQL on Render; SQLite is not persistent."
            )
        if environ.get("ENABLE_UNSAFE_EMAIL_LOGIN", "").strip().lower() == "true":
            raise RuntimeError(
                "ENABLE_UNSAFE_EMAIL_LOGIN is forbidden on Render; passwordless email login is unsafe."
            )
        if not config.get("EMAIL_VERIFICATION_REQUIRED", True):
            raise RuntimeError(
                "EMAIL_VERIFICATION_REQUIRED must remain enabled on Render."
            )
    return True


def create_app(test_config=None):
    app = Flask(__name__)
    database_url = os.getenv("DATABASE_URL", "sqlite:///honesty.db")
    # Neon supplies postgresql:// URLs; this project installs psycopg v3.
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)

    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "dev-only-change-me"),
        JWT_SECRET_KEY=os.getenv("JWT_SECRET_KEY", "dev-jwt-only-change-me"),
        JWT_ACCESS_TOKEN_EXPIRES=timedelta(hours=12),
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_ENGINE_OPTIONS={
            "pool_pre_ping": True,
            "pool_timeout": 10,
            "pool_recycle": 300,
            "connect_args": {"connect_timeout": 10},
        } if database_url.startswith("postgresql+") else {},
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,
        EMAIL_VERIFICATION_REQUIRED=env_bool(
            "EMAIL_VERIFICATION_REQUIRED",
            not bool(test_config and test_config.get("TESTING")),
        ),
    )
    if test_config:
        app.config.update(test_config)
    validate_production_config(app.config)

    db.init_app(app)
    migrate.init_app(app, db)
    jwt.init_app(app)
    limiter.init_app(app)

    origins = [x.strip() for x in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5500,http://127.0.0.1:5500,https://maor-baranes.github.io"
    ).split(",") if x.strip()]
    # Capacitor's local Android WebView is served from https://localhost.
    origins = list(dict.fromkeys(origins + ["https://localhost", "capacitor://localhost"]))
    CORS(app, resources={r"/api/*": {"origins": origins}})

    from . import models  # noqa: F401

    @jwt.token_in_blocklist_loader
    def reject_invalid_user_tokens(jwt_header, jwt_payload):
        import hashlib
        import hmac
        from .models import Profile, User
        try:
            user_id = int(jwt_payload.get("sub"))
        except (TypeError, ValueError):
            return True
        user = db.session.get(User, user_id)
        if user is None:
            return True
        # Tokens are bound to the current password hash via a server-keyed
        # digest. Password change/reset therefore revokes every prior session
        # without storing a second credential or exposing the password hash.
        secret = str(app.config["JWT_SECRET_KEY"]).encode("utf-8")
        expected = hmac.new(secret, user.password_hash.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(str(jwt_payload.get("pwdv", "")), expected):
            return True
        profile = db.session.get(Profile, user_id)
        return bool((profile.details or {}).get("_moderation_suspended")) if profile else False

    # Create newly introduced auxiliary tables on existing deployments without
    # altering existing tables. Existing column changes remain migration-managed.
    with app.app_context():
        db.create_all()

    from .routes import api
    app.register_blueprint(api, url_prefix="/api")

    @app.after_request
    def secure_api_responses(response):
        if request.path.startswith("/api/"):
            # API responses can contain JWTs, profile data, and private chats.
            # Prevent browsers and intermediary caches from retaining them.
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/")
    def root():
        # Render's default service probe requests /. Make that probe verify the
        # database too, rather than reporting healthy while the API is unusable.
        try:
            db.session.execute(text("SELECT 1"))
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify({
                "app": "Honesty API",
                "status": "unavailable",
                "database": "unavailable",
                "docs": "/api/health",
            }), 503
        return jsonify({
            "app": "Honesty API",
            "status": "ok",
            "database": "ok",
            "docs": "/api/health",
        })

    return app
