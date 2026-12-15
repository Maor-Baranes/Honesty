from datetime import datetime, timedelta, timezone
from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///honesty.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db = SQLAlchemy(app)
CORS(app)

MAX_INTERESTS = 5
EXPIRY_HOURS = 48

def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(60), nullable=False)
    age = db.Column(db.Integer, nullable=False, default=25)
    bio = db.Column(db.String(500), default="")
    city = db.Column(db.String(80), default="")
    gender = db.Column(db.String(30), default="")
    interested_in = db.Column(db.String(120), default="")
    created_at = db.Column(db.DateTime, default=utcnow)

class Interaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    from_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    to_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    action = db.Column(db.String(10), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    __table_args__ = (db.UniqueConstraint("from_user_id", "to_user_id", name="uq_interaction_pair"),)

class Match(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_a_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    user_b_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    last_activity_at = db.Column(db.DateTime, default=utcnow)
    active = db.Column(db.Boolean, default=True)
    preferences_a = db.Column(db.String(20), nullable=True)
    preferences_b = db.Column(db.String(20), nullable=True)

class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    match_id = db.Column(db.Integer, db.ForeignKey("match.id"), nullable=False)
    sender_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    body = db.Column(db.String(2000), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

class Block(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    blocker_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    blocked_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    __table_args__ = (db.UniqueConstraint("blocker_id", "blocked_id", name="uq_block_pair"),)

class Report(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    reported_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    reason = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

def user_json(u):
    return {"id":u.id,"name":u.name,"age":u.age,"bio":u.bio,"city":u.city,"gender":u.gender}

def match_users(m):
    return User.query.filter(User.id.in_([m.user_a_id,m.user_b_id])).all()

def other_id(m, uid):
    return m.user_b_id if m.user_a_id == uid else m.user_a_id

def expire_if_idle(m):
    if m.active and m.last_activity_at and utcnow() - m.last_activity_at >= timedelta(hours=EXPIRY_HOURS):
        m.active = False
        db.session.commit()

def active_interest_count(uid):
    pending = Interaction.query.filter_by(to_user_id=uid, action="like").count()
    active_matches = Match.query.filter_by(active=True).filter(or_(Match.user_a_id==uid, Match.user_b_id==uid)).count()
    # A mutual incoming like is represented by an active match; exclude its pending interaction.
    mutual = 0
    incoming = Interaction.query.filter_by(to_user_id=uid, action="like").all()
    for i in incoming:
        reverse = Interaction.query.filter_by(from_user_id=uid,to_user_id=i.from_user_id,action="like").first()
        if reverse and Match.query.filter(or_(and_(Match.user_a_id==uid,Match.user_b_id==i.from_user_id),and_(Match.user_b_id==uid,Match.user_a_id==i.from_user_id))).filter_by(active=True).first():
            mutual += 1
    return max(0, pending - mutual) + active_matches

@app.get("/api/health")
def health():
    return jsonify({"ok":True,"service":"Honesty API"})

@app.get("/api/users")
def users():
    return jsonify([user_json(u) for u in User.query.order_by(User.id).all()])

@app.get("/api/users/<int:uid>")
def get_user(uid):
    u=User.query.get_or_404(uid)
    return jsonify(user_json(u))

@app.patch("/api/users/<int:uid>")
def update_user(uid):
    u=User.query.get_or_404(uid); data=request.get_json(silent=True) or {}
    for field in ("name","bio","city","gender","interested_in"):
        if field in data: setattr(u,field,str(data[field])[:500])
    if "age" in data:
        age=int(data["age"])
        if age < 18 or age > 100: return jsonify(error="Age must be between 18 and 100"),400
        u.age=age
    db.session.commit()
    return jsonify(user_json(u))

@app.get("/api/discover/<int:uid>")
def discover(uid):
    User.query.get_or_404(uid)
    seen=[x.to_user_id for x in Interaction.query.filter_by(from_user_id=uid).all()]
    blocked=[b.blocked_id for b in Block.query.filter(or_(Block.blocker_id==uid,Block.blocked_id==uid)).all()]
    blocked += [b.blocker_id for b in Block.query.filter_by(blocked_id=uid).all()]
    rows=User.query.filter(User.id!=uid,~User.id.in_(seen or [-1]),~User.id.in_(blocked or [-1])).all()
    return jsonify([user_json(x) for x in rows])

@app.get("/api/incoming/<int:uid>")
def incoming(uid):
    likes=Interaction.query.filter_by(to_user_id=uid,action="like").order_by(Interaction.created_at.desc()).all()
    result=[]
    for i in likes:
        u=User.query.get(i.from_user_id)
        if u: result.append({"interaction_id":i.id,"user":user_json(u)})
    return jsonify(result)

@app.post("/api/interactions")
def interact():
    data=request.get_json(silent=True) or {}
    try: a=int(data["from_user_id"]); b=int(data["to_user_id"]); action=data["action"]
    except (KeyError,TypeError,ValueError): return jsonify(error="from_user_id, to_user_id and action are required"),400
    if a==b or action not in ("like","pass"): return jsonify(error="Invalid interaction"),400
    if not User.query.get(a) or not User.query.get(b): return jsonify(error="User not found"),404
    if Block.query.filter(or_(and_(Block.blocker_id==a,Block.blocked_id==b),and_(Block.blocker_id==b,Block.blocked_id==a))).first(): return jsonify(error="Interaction unavailable"),403
    existing=Interaction.query.filter_by(from_user_id=a,to_user_id=b).first()
    if existing: return jsonify(error="Already interacted"),409
    reciprocal_like = Interaction.query.filter_by(from_user_id=b,to_user_id=a,action="like").first() if action=="like" else None
    # A reciprocal like converts an already-counted incoming like into a match; it does not consume another slot.
    if action=="like" and not reciprocal_like and active_interest_count(b)>=MAX_INTERESTS:
        return jsonify(error="This person has reached their five incoming interests limit"),409
    try:
        db.session.add(Interaction(from_user_id=a,to_user_id=b,action=action))
        db.session.flush()
        match_id=None
        if action=="like" and reciprocal_like:
            lo,hi=sorted((a,b))
            m=Match.query.filter_by(user_a_id=lo,user_b_id=hi).first()
            if not m:
                m=Match(user_a_id=lo,user_b_id=hi)
                db.session.add(m); db.session.flush()
            match_id=m.id
        db.session.commit()
        return jsonify({"ok":True,"match_id":match_id,"incoming_interest_count":active_interest_count(b)})
    except IntegrityError:
        db.session.rollback(); return jsonify(error="Interaction conflict; retry"),409

@app.get("/api/matches/<int:uid>")
def matches(uid):
    rows=Match.query.filter_by(active=True).filter(or_(Match.user_a_id==uid,Match.user_b_id==uid)).all()
    out=[]
    for m in rows:
        expire_if_idle(m)
        if not m.active: continue
        out.append({"id":m.id,"user":user_json(User.query.get(other_id(m,uid))),"last_activity_at":m.last_activity_at.isoformat()+"Z","preference":m.preferences_a if m.user_a_id==uid else m.preferences_b})
    return jsonify(out)

@app.get("/api/matches/<int:mid>/messages")
def get_messages(mid):
    m=Match.query.get_or_404(mid); expire_if_idle(m)
    if not m.active: return jsonify(error="This conversation expired after 48 hours of inactivity"),410
    return jsonify([{"id":x.id,"sender_id":x.sender_id,"body":x.body,"created_at":x.created_at.isoformat()+"Z"} for x in Message.query.filter_by(match_id=mid).order_by(Message.created_at).all()])

@app.post("/api/matches/<int:mid>/messages")
def send_message(mid):
    m=Match.query.get_or_404(mid); expire_if_idle(m)
    if not m.active: return jsonify(error="This conversation expired after 48 hours of inactivity"),410
    data=request.get_json(silent=True) or {}
    try: sender=int(data["sender_id"]); body=str(data["body"]).strip()
    except (KeyError,TypeError,ValueError): return jsonify(error="sender_id and body required"),400
    if sender not in (m.user_a_id,m.user_b_id) or not body: return jsonify(error="Invalid message"),400
    if len(body)>2000: return jsonify(error="Message too long"),400
    msg=Message(match_id=mid,sender_id=sender,body=body)
    m.last_activity_at=utcnow(); db.session.add(msg); db.session.commit()
    return jsonify({"id":msg.id,"sender_id":sender,"body":body,"created_at":msg.created_at.isoformat()+"Z"}),201

@app.put("/api/matches/<int:mid>/preferences")
def set_preferences(mid):
    m=Match.query.get_or_404(mid); data=request.get_json(silent=True) or {}
    try: uid=int(data["user_id"]); value=data["value"]
    except (KeyError,TypeError,ValueError): return jsonify(error="user_id and value required"),400
    if uid not in (m.user_a_id,m.user_b_id) or value not in ("Prefer","Avoid"): return jsonify(error="Preference must be Prefer or Avoid"),400
    if uid==m.user_a_id: m.preferences_a=value
    else: m.preferences_b=value
    db.session.commit(); return jsonify(ok=True)

@app.post("/api/block")
def block():
    d=request.get_json(silent=True) or {}
    try: a=int(d["blocker_id"]); b=int(d["blocked_id"])
    except (KeyError,TypeError,ValueError): return jsonify(error="blocker_id and blocked_id required"),400
    if a==b: return jsonify(error="Cannot block yourself"),400
    if not Block.query.filter_by(blocker_id=a,blocked_id=b).first(): db.session.add(Block(blocker_id=a,blocked_id=b))
    Match.query.filter(or_(and_(Match.user_a_id==a,Match.user_b_id==b),and_(Match.user_a_id==b,Match.user_b_id==a))).update({"active":False})
    db.session.commit(); return jsonify(ok=True)

@app.post("/api/report")
def report():
    d=request.get_json(silent=True) or {}
    try: a=int(d["reporter_id"]); b=int(d["reported_id"]); reason=str(d["reason"]).strip()
    except (KeyError,TypeError,ValueError): return jsonify(error="reporter_id, reported_id and reason required"),400
    if a==b or not reason: return jsonify(error="Invalid report"),400
    db.session.add(Report(reporter_id=a,reported_id=b,reason=reason[:500])); db.session.commit()
    return jsonify(ok=True),201

def seed():
    if User.query.count(): return
    db.session.add_all([
        User(name="Alex",age=25,city="Be'er Sheva",bio="Music, long conversations and good coffee.",gender="Man"),
        User(name="Maya",age=24,city="Be'er Sheva",bio="Curious, independent, and fond of old films.",gender="Woman"),
        User(name="Daniel",age=27,city="Omer",bio="Books, cooking and weekend walks.",gender="Man"),
        User(name="Noa",age=26,city="Be'er Sheva",bio="Art, music and spontaneous plans.",gender="Woman")
    ])
    db.session.commit()

with app.app_context():
    db.create_all()
    seed()

if __name__ == "__main__":
    app.run(host="0.0.0.0",port=5000,debug=True)
