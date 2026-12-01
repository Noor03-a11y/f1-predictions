from dotenv import load_dotenv
load_dotenv()
import os, secrets
from flask import Flask, request, session, redirect, url_for, render_template, abort
from werkzeug.middleware.proxy_fix import ProxyFix
from google.oauth2 import id_token
from google.auth.transport import requests as grequests
from psycopg.errors import UniqueViolation
from psycopg.types.json import Json
import db
from scoring import score_prediction

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)   # trust Render's https proxy
app.secret_key = os.environ.get("FLASK_SECRET", "dev-change-me")
CLIENT_ID = os.environ["GOOGLE_CLIENT_ID"]


# ---------- Auth ----------
@app.route("/")
def home():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return render_template("home.html", username=session["username"], role=session["role"])


@app.route("/login")
def login():
    callback = url_for("auth_callback", _external=True)   # localhost locally, onrender.com in prod
    return render_template("login.html", client_id=CLIENT_ID, callback=callback)


@app.route("/auth/callback", methods=["POST"])
def auth_callback():
    if request.cookies.get("g_csrf_token") != request.form.get("g_csrf_token"):
        abort(400, "CSRF check failed")
    try:
        info = id_token.verify_oauth2_token(
            request.form.get("credential"), grequests.Request(), CLIENT_ID)
    except ValueError:
        abort(401, "Invalid Google token")
    if not info.get("email_verified"):
        abort(401, "Email not verified")
    sub, email, name = info["sub"], info["email"], info.get("name", "")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT user_id, username, role FROM users WHERE google_sub = %s", (sub,))
        row = cur.fetchone()
    if row:
        session["user_id"], session["username"], session["role"] = row
        return redirect(url_for("home"))
    session["pending"] = {"sub": sub, "email": email, "name": name}
    return redirect(url_for("profile"))


@app.route("/profile", methods=["GET", "POST"])
def profile():
    pending = session.get("pending")
    if not pending:
        return redirect(url_for("login"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        if not username:
            return render_template("profile.html", suggest=pending["name"], error="Please enter a username.")
        try:
            with db.get_conn() as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO users (google_sub, email, username) VALUES (%s,%s,%s) "
                    "RETURNING user_id, username, role",
                    (pending["sub"], pending["email"], username))
                uid, uname, role = cur.fetchone()
                conn.commit()
        except UniqueViolation:
            return render_template("profile.html", suggest=username, error="That username is taken — try another.")
        session.pop("pending", None)
        session["user_id"], session["username"], session["role"] = uid, uname, role
        return redirect(url_for("home"))
    return render_template("profile.html", suggest=pending.get("name", ""), error=None)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- Tournaments ----------
def _new_join_code(cur):
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(6))
        cur.execute("SELECT 1 FROM tournaments WHERE join_code = %s", (code,))
        if not cur.fetchone():
            return code


def _is_member(cur, tid, uid):
    cur.execute("SELECT 1 FROM tournament_members WHERE tournament_id=%s AND user_id=%s", (tid, uid))
    return cur.fetchone() is not None


def _tournament(cur, tid):
    cur.execute("SELECT name, owner_user_id, scoring_config FROM tournaments WHERE tournament_id=%s", (tid,))
    return cur.fetchone()


@app.route("/tournaments")
def tournaments():
    if "user_id" not in session:
        return redirect(url_for("login"))
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT t.tournament_id, t.name, t.join_code, m.role, t.scoring_config
            FROM tournament_members m
            JOIN tournaments t ON t.tournament_id = m.tournament_id
            WHERE m.user_id = %s ORDER BY t.created_at DESC
        """, (session["user_id"],))
        mine = cur.fetchall()
    return render_template("tournaments.html", mine=mine,
                           username=session["username"], msg=request.args.get("msg"))


@app.route("/tournaments/create", methods=["POST"])
def create_tournament():
    if "user_id" not in session:
        return redirect(url_for("login"))
    name = request.form.get("name", "").strip()
    if not name:
        return redirect(url_for("tournaments", msg="Enter a tournament name."))
    positions = int(request.form.get("positions", 10))
    if positions not in (3, 5, 10):
        positions = 10
    bonuses = {}
    if not request.form.get("no_bonus"):
        if request.form.get("b_winner"): bonuses["winner"] = 3
        if request.form.get("b_podium"): bonuses["podium"] = 5
        if request.form.get("b_full_house"): bonuses["full_house"] = positions
    config = {"positions": positions, "position_points": 1, "bonuses": bonuses}
    uid = session["user_id"]
    with db.get_conn() as conn, conn.cursor() as cur:
        code = _new_join_code(cur)
        cur.execute("INSERT INTO tournaments (name, join_code, owner_user_id, scoring_config) "
                    "VALUES (%s,%s,%s,%s) RETURNING tournament_id", (name, code, uid, Json(config)))
        tid = cur.fetchone()[0]
        cur.execute("INSERT INTO tournament_members (tournament_id, user_id, role) VALUES (%s,%s,'owner')", (tid, uid))
        conn.commit()
    return redirect(url_for("tournaments", msg=f"Created '{name}' — share code {code}"))


@app.route("/tournaments/join", methods=["POST"])
def join_tournament():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return _do_join(request.form.get("code", "").strip().upper())


@app.route("/join/<code>")
def join_by_link(code):
    if "user_id" not in session:
        return redirect(url_for("login"))
    return _do_join(code.strip().upper())


def _do_join(code):
    uid = session["user_id"]
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT tournament_id, name FROM tournaments WHERE join_code = %s", (code,))
        row = cur.fetchone()
        if not row:
            return redirect(url_for("tournaments", msg="No tournament with that code."))
        tid, name = row
        try:
            cur.execute("INSERT INTO tournament_members (tournament_id, user_id) VALUES (%s,%s)", (tid, uid))
            conn.commit()
            msg = f"Joined '{name}'!"
        except UniqueViolation:
            msg = f"You're already in '{name}'."
    return redirect(url_for("tournaments", msg=msg))


# ---------- Predict ----------
def _load_predict_ctx(cur, tid):
    cur.execute("SELECT name, scoring_config FROM tournaments WHERE tournament_id=%s", (tid,))
    tname, config = cur.fetchone()
    positions = int(config.get("positions", 10))
    cur.execute("SELECT name FROM races WHERE locked = false ORDER BY round")
    races = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT driver FROM drivers ORDER BY driver")
    drivers = [r[0] for r in cur.fetchall()]
    return tname, positions, races, drivers


@app.route("/t/<int:tid>/predict", methods=["GET"])
def predict(tid):
    if "user_id" not in session:
        return redirect(url_for("login"))
    with db.get_conn() as conn, conn.cursor() as cur:
        if not _is_member(cur, tid, session["user_id"]):
            abort(403, "You're not in this tournament.")
        tname, positions, races, drivers = _load_predict_ctx(cur, tid)
    return render_template("predict.html", tid=tid, tname=tname, positions=positions,
                           races=races, drivers=drivers, username=session["username"],
                           msg=None, selected=[""] * positions, race_selected="")


@app.route("/t/<int:tid>/predict", methods=["POST"])
def submit_prediction(tid):
    if "user_id" not in session:
        return redirect(url_for("login"))
    uid = session["user_id"]
    with db.get_conn() as conn, conn.cursor() as cur:
        if not _is_member(cur, tid, uid):
            abort(403, "You're not in this tournament.")
        tname, positions, races, drivers = _load_predict_ctx(cur, tid)
    race = request.form.get("race")
    picks = [request.form.get(f"p{i}") for i in range(1, positions + 1)]

    def rerender(msg):
        return render_template("predict.html", tid=tid, tname=tname, positions=positions,
                               races=races, drivers=drivers, username=session["username"],
                               msg=msg, selected=picks, race_selected=race or "")

    if not race or not all(picks):
        return rerender(f"❌ Pick a race and all {positions} drivers.")
    if len(set(picks)) != positions:
        return rerender(f"❌ All {positions} drivers must be different.")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT locked FROM races WHERE name = %s", (race,))
        row = cur.fetchone()
        if not row or row[0]:
            return rerender("❌ That race is locked.")
        try:
            cur.execute("INSERT INTO predictions (tournament_id, user_id, race, picks) "
                        "VALUES (%s,%s,%s,%s)", (tid, uid, race, picks))
            conn.commit()
        except UniqueViolation:
            return rerender("⚠️ You already predicted this race in this tournament.")
    return rerender("✅ Prediction submitted!")


# ---------- Standings + scoring ----------
@app.route("/t/<int:tid>/standings")
def standings(tid):
    if "user_id" not in session:
        return redirect(url_for("login"))
    uid = session["user_id"]
    with db.get_conn() as conn, conn.cursor() as cur:
        if not _is_member(cur, tid, uid):
            abort(403, "You're not in this tournament.")
        tname, owner_id, config = _tournament(cur, tid)
        cur.execute("""
            SELECT u.username, COALESCE(SUM(p.score), 0) AS pts, COUNT(p.score) AS scored
            FROM tournament_members m
            JOIN users u ON u.user_id = m.user_id
            LEFT JOIN predictions p ON p.user_id = m.user_id AND p.tournament_id = m.tournament_id
            WHERE m.tournament_id = %s
            GROUP BY u.username ORDER BY pts DESC, u.username
        """, (tid,))
        board = cur.fetchall()
        cur.execute("SELECT DISTINCT race FROM predictions WHERE tournament_id=%s ORDER BY race", (tid,))
        races = [r[0] for r in cur.fetchall()]
    return render_template("standings.html", tid=tid, tname=tname, board=board, races=races,
                           is_owner=(uid == owner_id), username=session["username"],
                           msg=request.args.get("msg"))


@app.route("/t/<int:tid>/score", methods=["POST"])
def score_race(tid):
    if "user_id" not in session:
        return redirect(url_for("login"))
    uid = session["user_id"]
    race = request.form.get("race")
    with db.get_conn() as conn, conn.cursor() as cur:
        tname, owner_id, config = _tournament(cur, tid)
        if uid != owner_id:
            abort(403, "Only the tournament owner can score.")
        cur.execute("SELECT finish FROM results WHERE race = %s", (race,))
        row = cur.fetchone()
        if not row or not row[0]:
            return redirect(url_for("standings", tid=tid, msg=f"No results yet for {race}."))
        finish = row[0]
        cur.execute("SELECT pred_id, picks FROM predictions WHERE tournament_id=%s AND race=%s", (tid, race))
        preds = cur.fetchall()
        for pred_id, picks in preds:
            pts = score_prediction(picks, finish, config)
            cur.execute("UPDATE predictions SET score=%s WHERE pred_id=%s", (pts, pred_id))
        conn.commit()
    return redirect(url_for("standings", tid=tid, msg=f"Scored {race} — {len(preds)} predictions."))


if __name__ == "__main__":
    app.run(host="localhost", port=5000, debug=True)
