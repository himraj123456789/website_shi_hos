import os
import uuid
import sqlite3
import math
import re
from io import BytesIO
from flask import send_file

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
)

from datetime import datetime
from flask import (
    Flask, g, render_template, request, redirect, url_for, session, flash
)

# ------------- Configuration -------------
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "data.db")
PAGE_SIZE = 10
SECRET_KEY = "replace_this_with_a_random_secret_for_prod"

app = Flask(__name__)
app.secret_key = SECRET_KEY

# ------------- DB helpers -------------
def get_db():
    db = getattr(g, "_database", None)
    if db is None:
        need_create = not os.path.exists(DB_PATH)
        db = g._database = sqlite3.connect(DB_PATH, detect_types=sqlite3.PARSE_DECLTYPES)
        db.row_factory = sqlite3.Row
        if need_create:
            init_db(db)
    return db

def init_db(db):
    cur = db.cursor()
    # user submissions table with token column
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_no TEXT NOT NULL,
            name TEXT NOT NULL,
            project TEXT NOT NULL,
            created_at TEXT NOT NULL,
            token TEXT UNIQUE
        );
    """)
    # admin table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS admin (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL
        );
    """)
    # Insert default admin if not exists
    try:
        cur.execute("INSERT INTO admin (username, password) VALUES (?, ?)", ("admin", "admin"))
    except sqlite3.IntegrityError:
        pass
    db.commit()

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, "_database", None)
    if db is not None:
        db.close()

# ------------- Utilities -------------
def admin_required(f):
    from functools import wraps
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("admin_logged"):
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return wrapper

def valid_yyyy_mm_dd(s):
    return bool(re.match(r'^\d{4}-\d{2}-\d{2}$', s))

# ------------- Public (user) routes -------------
@app.route("/", methods=["GET"])
def index():
    projects = [chr(ord("A") + i) for i in range(10)]  # A..J
    return render_template("index.html", projects=projects)

import uuid

@app.route("/submit", methods=["POST"])
def submit():
    room_no = request.form.get("room_no", "").strip()
    name = request.form.get("name", "").strip()
    project = request.form.get("project", "").strip()
    if not (room_no and name and project):
        flash("Please fill all fields.", "danger")
        return redirect(url_for("index"))

    created_at = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    token = uuid.uuid4().hex  # 32-char hex token

    db = get_db()
    cur = db.cursor()
    cur.execute(
        "INSERT INTO user_submissions (room_no, name, project, created_at, token) VALUES (?, ?, ?, ?, ?)",
        (room_no, name, project, created_at, token),
    )
    db.commit()

    # redirect to a tokenized confirmation URL
    return redirect(url_for("confirmation_token", token=token))


@app.route("/confirmation/<token>", methods=["GET"])
def confirmation_token(token):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT * FROM user_submissions WHERE token = ?", (token,))
    row = cur.fetchone()
    if not row:
        flash("Confirmation not found.", "warning")
        return redirect(url_for('index'))
    return render_template("confirmation.html", row=row)


# ------------- Admin routes -------------
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT * FROM admin WHERE username = ? AND password = ?", (username, password))
        admin = cur.fetchone()
        if admin:
            session["admin_logged"] = True
            session["admin_username"] = username
            flash("Logged in as admin.", "success")
            return redirect(url_for("admin_dashboard"))
        else:
            flash("Invalid credentials.", "danger")
    return render_template("admin/login.html")

@app.route("/admin/logout")
@admin_required
def admin_logout():
    session.pop("admin_logged", None)
    session.pop("admin_username", None)
    flash("Logged out.", "info")
    return redirect(url_for("admin_login"))

@app.route("/admin")
@admin_required
def admin_dashboard():
    return render_template("admin/dashboard.html")

@app.route("/admin/change-password", methods=["GET", "POST"])
@admin_required
def admin_change_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        username = session.get("admin_username")
        if not (current and new):
            flash("Fill both fields.", "danger")
            return redirect(url_for("admin_change_password"))
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT * FROM admin WHERE username = ? AND password = ?", (username, current))
        if not cur.fetchone():
            flash("Current password is incorrect.", "danger")
        else:
            cur.execute("UPDATE admin SET password = ? WHERE username = ?", (new, username))
            db.commit()
            flash("Password changed successfully.", "success")
            return redirect(url_for("admin_dashboard"))
    return render_template("admin/change_password.html")

@app.route("/admin/submissions/export_pdf", methods=["GET"])
@admin_required

def admin_submissions_export_pdf():
    # same filtering inputs as admin_submissions
    start = request.args.get("start", "").strip()
    end = request.args.get("end", "").strip()
    project = request.args.get("project", "").strip()

    # valid project list (A..J) — keep consistent with your other code
    valid_projects = [chr(ord("A") + i) for i in range(10)]

    where_clauses = []
    params = []
    if start and valid_yyyy_mm_dd(start):
        where_clauses.append("date(created_at) >= date(?)")
        params.append(start)
    if end and valid_yyyy_mm_dd(end):
        where_clauses.append("date(created_at) <= date(?)")
        params.append(end)
    if project and project in valid_projects:
        where_clauses.append("project = ?")
        params.append(project)

    where = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    db = get_db()
    cur = db.cursor()
    q = f"SELECT * FROM user_submissions {where} ORDER BY created_at DESC"
    cur.execute(q, params)
    rows = cur.fetchall()

    # Build PDF
    buffer = BytesIO()
    # Use landscape A4 if table is wider; change to A4 for portrait
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=18, rightMargin=18, topMargin=18, bottomMargin=18)
    styles = getSampleStyleSheet()
    elements = []

    # Title info and filter summary
    title = "User Submissions"
    elements.append(Paragraph(title, styles["Title"]))
    # small filter summary
    filter_parts = []
    if start:
        filter_parts.append(f"From: {start}")
    if end:
        filter_parts.append(f"To: {end}")
    if project:
        filter_parts.append(f"Project: {project}")
    if filter_parts:
        elements.append(Paragraph("Filters: " + " | ".join(filter_parts), styles["Normal"]))
    elements.append(Spacer(1, 12))

    # Table header and rows
    data = [["#", "Room", "Name", "Project", "Submitted at (UTC)"]]
    for r in rows:
        data.append([str(r["id"]), r["room_no"], r["name"], r["project"], r["created_at"]])

    # If no rows, add a single message row
    if len(data) == 1:
        data.append(["", "", "No results for the selected filters", "", ""])

    # Create Table
    table = Table(data, repeatRows=1, hAlign="LEFT")
    # Table styling
    table_style = TableStyle([
        ("GRID", (0,0), (-1,-1), 0.5, colors.grey),
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#d3d3d3")),
        ("ALIGN", (0,0), (0,-1), "RIGHT"),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,-1), 8),
        ("LEFTPADDING", (0,0), (-1,-1), 6),
        ("RIGHTPADDING", (0,0), (-1,-1), 6),
        ("TOPPADDING", (0,0), (-1,-1), 4),
        ("BOTTOMPADDING", (0,0), (-1,-1), 4),
    ])
    table.setStyle(table_style)
    elements.append(table)

    # Build PDF
    doc.build(elements)
    buffer.seek(0)

    filename = "submissions"
    # append filters to filename for clarity
    suffix = []
    if start: suffix.append(f"from_{start}")
    if end: suffix.append(f"to_{end}")
    if project: suffix.append(f"proj_{project}")
    if suffix:
        filename = f"{filename}_{'_'.join(suffix)}"
    filename = f"{filename}.pdf"
    print("hello world ")
    print(filename)
    return send_file(buffer, as_attachment=True, download_name=filename, mimetype="application/pdf")


@app.route("/admin/submissions", methods=["GET"])
@admin_required
def admin_submissions():
    # filters from querystring
    start = request.args.get("start", "").strip()
    end = request.args.get("end", "").strip()
    project = request.args.get("project", "").strip()   # NEW: project filter
    page = request.args.get("page", "1")
    try:
        page = max(1, int(page))
    except ValueError:
        page = 1

    # valid project list (A..J)
    valid_projects = [chr(ord("A") + i) for i in range(10)]

    where_clauses = []
    params = []

    if start and valid_yyyy_mm_dd(start):
        where_clauses.append("date(created_at) >= date(?)")
        params.append(start)
    if end and valid_yyyy_mm_dd(end):
        where_clauses.append("date(created_at) <= date(?)")
        params.append(end)
    # project filter (exact match) only if it's one of allowed values
    if project and project in valid_projects:
        where_clauses.append("project = ?")
        params.append(project)

    where = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    db = get_db()
    cur = db.cursor()

    # count total results for pagination
    count_q = f"SELECT COUNT(*) as cnt FROM user_submissions {where}"
    cur.execute(count_q, params)
    total = cur.fetchone()["cnt"] or 0

    pages = max(1, math.ceil(total / PAGE_SIZE)) if total > 0 else 1
    if page > pages:
        page = pages

    offset = (page - 1) * PAGE_SIZE
    q = f"SELECT * FROM user_submissions {where} ORDER BY created_at DESC LIMIT ? OFFSET ?"
    q_params = params + [PAGE_SIZE, offset]
    cur.execute(q, q_params)
    rows = cur.fetchall()

    # keep filter values for template link generation
    return render_template(
        "admin/submissions.html",
        rows=rows,
        page=page,
        pages=pages,
        total=total,
        start=start,
        end=end,
        project=project,            # NEW: pass selected project
        valid_projects=valid_projects  # NEW: pass list for dropdown
    )

# ------------- Boot / init DB if needed -------------
if __name__ == "__main__":
    # ensure DB/tables exist
    db = sqlite3.connect(DB_PATH)
    init_db(db)
    db.close()
    app.run(debug=True, port=8000)
