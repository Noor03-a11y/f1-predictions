from dotenv import load_dotenv
load_dotenv()
import os
from flask import Flask, request, session, redirect, url_for, render_template, abort
from google.oauth2 import id_token
from google.auth.transport import requests as grequests
from psycopg.errors import UniqueViolation
import db

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "dev-change-me")
CLIENT_ID = os.environ["GOOGLE_CLIENT_ID"]

@app.route("/")
def home():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return render_template("home.html", username=session["username"], role=session["role"])

@app.route("/login")
def login():
    return render_template("login.html", client_id=CLIENT_ID)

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

if __name__ == "__main__":
    app.run(host="localhost", port=5000, debug=True)
