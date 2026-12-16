import os
import math
import io
import csv
import qrcode
import secrets
import hashlib
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo
from functools import wraps

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash,
    jsonify,
    send_file,
    make_response,
    Response
)
from markupsafe import Markup
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy import or_

from phase3_tools import (
    linear_search,
    insertion_sort,
    build_attendance_summary,
    build_recent_activity_stack
)


def local_now():
    return datetime.now(ZoneInfo("Asia/Manila")).replace(tzinfo=None)


app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY",
    "change-this-before-deployment"
)

database_url = os.environ.get(
    "DATABASE_URL",
    "sqlite:///attendance.db"
)

# Explicitly use psycopg2 driver so it matches your requirements.txt
if database_url.startswith("postgres://"):
    database_url = database_url.replace(
        "postgres://",
        "postgresql+psycopg2://",
        1
    )
elif database_url.startswith("postgresql://"):
    database_url = database_url.replace(
        "postgresql://",
        "postgresql+psycopg2://",
        1
    )

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

TEACHER_CODE = os.environ.get("TEACHER_CODE", "TEACHER2026")
LATE_GRACE_MINUTES = 15

VALID_SECTIONS = [
    f"{c} {y}-{s}"
    for c in ("BTLED", "BSENT", "BSIT")
    for y in range(1, 5)
    for s in range(1, 4)
]

SECURITY_QUESTIONS = [
    "What is the name of your first pet?",
    "What elementary school did you attend?",
    "What is your mother's maiden name?",
    "What city or municipality were you born in?",
    "What is the name of your favorite childhood teacher?",
    "What was the title of your favorite book or movie as a child?"
]

# Campus GPS Coordinates & Radius
CAMPUS_LATITUDE = float(os.environ.get("CAMPUS_LATITUDE", "14.148458"))
CAMPUS_LONGITUDE = float(os.environ.get("CAMPUS_LONGITUDE", "121.311829"))
CAMPUS_RADIUS_METERS = float(os.environ.get("CAMPUS_RADIUS_METERS", "10000"))


# ==========================================
# DATABASE MODELS
# ==========================================

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    section = db.Column(db.String(80), default="")
    default_grace_minutes = db.Column(db.Integer, default=15)
    security_question = db.Column(db.String(150), default="")
    security_answer_hash = db.Column(db.String(200), default="")


class DeviceCooldown(db.Model):
    """Tracks the last student account used by a browser/device token."""
    id = db.Column(db.Integer, primary_key=True)
    device_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    last_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    cooldown_until = db.Column(db.DateTime, nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=local_now)

    last_user = db.relationship("User")


# ==========================================
# STUDENT DEVICE ACCOUNT COOLDOWN
# ==========================================

DEVICE_COOKIE_NAME = "student_device_token"
ACCOUNT_SWITCH_COOLDOWN_MINUTES = 30


def get_device_token():
    """Get this browser's device token, or create one for a new browser."""
    token = request.cookies.get(DEVICE_COOKIE_NAME)
    if not token:
        token = secrets.token_urlsafe(32)
    return token


def hash_device_token(token):
    """Store only a hash of the browser token in the database."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_device_cooldown(token):
    """Find the cooldown record linked to this browser token."""
    if not token:
        return None
    return DeviceCooldown.query.filter_by(
        device_hash=hash_device_token(token)
    ).first()


def remaining_cooldown_seconds(device_record):
    """Return the number of cooldown seconds remaining."""
    if not device_record or not device_record.cooldown_until:
        return 0
    seconds_left = (
        device_record.cooldown_until - local_now()
    ).total_seconds()
    return max(0, int(math.ceil(seconds_left)))


def attach_device_cookie(response, token):
    """Save the browser token so the same browser can be recognized later."""
    response.set_cookie(
        DEVICE_COOKIE_NAME,
        token,
        max_age=60 * 60 * 24 * 365,
        httponly=True,
        secure=request.is_secure,
        samesite="Lax"
    )
    return response


class StudentEnrollment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    section = db.Column(db.String(80), nullable=False)
    status = db.Column(db.String(30), default="Active")

    student = db.relationship("User", backref="enrollments")

    __table_args__ = (
        db.UniqueConstraint("user_id", "section", name="one_enrollment_per_user_section"),
    )


class Schedule(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False
    )
    subject = db.Column(db.String(120), nullable=False)
    section = db.Column(db.String(80), nullable=False)
    room = db.Column(db.String(80), default="")
    day_of_week = db.Column(db.Integer, nullable=False)
    # NULL means a recurring weekly schedule; a date means one-time schedule.
    schedule_date = db.Column(db.Date, nullable=True)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    grace_minutes = db.Column(db.Integer, default=15)

    teacher = db.relationship("User", backref="schedules")


class Attendance(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False
    )
    schedule_id = db.Column(
        db.Integer,
        db.ForeignKey("schedule.id"),
        nullable=False
    )
    attendance_date = db.Column(
        db.Date,
        nullable=False,
        default=date.today
    )
    check_in_time = db.Column(db.DateTime)
    check_out_time = db.Column(db.DateTime)
    status = db.Column(db.String(30), default="Absent")

    student = db.relationship("User", backref="attendance_records")
    schedule = db.relationship("Schedule", backref="attendance_records")

    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "schedule_id",
            "attendance_date",
            name="one_record_per_student_class_day"
        ),
    )


class Notice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False
    )
    student_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False
    )
    schedule_id = db.Column(
        db.Integer,
        db.ForeignKey("schedule.id"),
        nullable=False
    )
    created_at = db.Column(
        db.DateTime,
        default=datetime.now,
        nullable=False
    )
    message = db.Column(db.String(255), nullable=False)
    read = db.Column(db.Boolean, default=False)


with app.app_context():
    db.create_all()

    inspector = db.inspect(db.engine)

    # Add new columns to existing SQLite/PostgreSQL databases without
    # deleting attendance records or recreating the database.
    schedule_columns = {
        column["name"]
        for column in inspector.get_columns("schedule")
    }
    if "schedule_date" not in schedule_columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE schedule ADD COLUMN schedule_date DATE"
            )

    user_columns = {
        column["name"]
        for column in inspector.get_columns("user")
    }
    if "default_grace_minutes" not in user_columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                'ALTER TABLE "user" ADD COLUMN default_grace_minutes INTEGER DEFAULT 15'
            )
    if "security_question" not in user_columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                'ALTER TABLE "user" ADD COLUMN security_question VARCHAR(150) DEFAULT \'\''
            )
    if "security_answer_hash" not in user_columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                'ALTER TABLE "user" ADD COLUMN security_answer_hash VARCHAR(200) DEFAULT \'\''
            )


def schedule_is_on_date(schedule, target_date):
    """Return True for a matching weekly schedule or one-time date."""
    if schedule.schedule_date:
        return schedule.schedule_date == target_date and target_date.weekday() != 6
    return schedule.day_of_week == target_date.weekday() and target_date.weekday() != 6


def effective_grace_minutes(schedule):
    """Return the schedule's configured grace period or the system default."""
    if schedule and schedule.grace_minutes is not None:
        return schedule.grace_minutes
    return LATE_GRACE_MINUTES


# ==========================================
# PASSWORD VALIDATION HELPER
# ==========================================

def validate_password(password):
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if not any(c.isupper() for c in password):
        return "Password must include at least one uppercase letter (capital)."
    if not any(c.islower() for c in password):
        return "Password must include at least one lowercase letter (small)."
    if not any(not c.isalnum() for c in password):
        return "Password must include at least one special character (e.g., !, @, #, $)."
    return None


# ==========================================
# GPS DISTANCE HELPER
# ==========================================

def distance_m(lat1, lon1, lat2, lon2):
    r = 6371000
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (
        math.sin(dp / 2) ** 2
        + math.cos(p1)
        * math.cos(p2)
        * math.sin(dl / 2) ** 2
    )
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0, 1 - a)))


# ==========================================
# LOGIN AND PERMISSION HELPERS
# ==========================================

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


def role_required(role):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if session.get("role") != role:
                flash("You do not have permission to open that page.", "error")
                return redirect(url_for("dashboard"))
            return fn(*args, **kwargs)
        return wrapper
    return deco


# ==========================================
# ATTENDANCE HELPERS
# ==========================================

def get_or_create_record(student, schedule, day=None):
    day = day or local_now().date()
    record = Attendance.query.filter_by(
        user_id=student.id,
        schedule_id=schedule.id,
        attendance_date=day
    ).first()

    if not record:
        record = Attendance(
            user_id=student.id,
            schedule_id=schedule.id,
            attendance_date=day,
            status="Pending"
        )
        db.session.add(record)
        db.session.flush()

    return record


# ==========================================
# HOME
# ==========================================

@app.route("/")
def home():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("home.html")


# ==========================================
# REGISTER
# ==========================================

@app.route("/register", methods=["GET", "POST"])
def register():
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "student")
        section = request.form.get("section", "").strip()
        code = request.form.get("teacher_code", "")
        security_question = request.form.get("security_question", "").strip()
        security_answer = request.form.get("security_answer", "").strip()

        valid_section_set = set(VALID_SECTIONS)
        pwd_error = validate_password(password)

        message = ""
        if not username or not password:
            message = "Username and password are required."
        elif pwd_error:
            message = pwd_error
        elif role not in ("student", "teacher"):
            message = "Invalid account type."
        elif role == "teacher" and code != TEACHER_CODE:
            message = "Invalid teacher authorization code."
        elif role == "student" and section not in valid_section_set:
            message = "Please select a valid course, year, and section."
        elif security_question and security_question not in SECURITY_QUESTIONS:
            message = "Please select a valid security question."
        elif security_question and len(security_answer) < 2:
            message = "Security answer must be at least 2 characters long."
        elif User.query.filter_by(username=username).first():
            message = "Username already exists."

        if message:
            return render_template(
                "register.html",
                message=message,
                security_questions=SECURITY_QUESTIONS
            )

        user = User(
            username=username,
            password=generate_password_hash(password),
            role=role,
            section=section if role == "student" else "",
            default_grace_minutes=LATE_GRACE_MINUTES,
            security_question=security_question if security_answer else "",
            security_answer_hash=(
                generate_password_hash(security_answer.lower())
                if (security_question and security_answer)
                else ""
            )
        )
        db.session.add(user)
        db.session.flush()

        if role == "student":
            enrollment = StudentEnrollment(
                user_id=user.id,
                section=section,
                status="Active"
            )
            db.session.add(enrollment)

        db.session.commit()

        flash("Account created. You can now sign in.", "success")
        return redirect(url_for("login"))

    return render_template(
        "register.html",
        message="",
        security_questions=SECURITY_QUESTIONS
    )


# ==========================================
# FORGOT PASSWORD
# ==========================================

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        step = request.form.get("step", "lookup")
        username = request.form.get("username", "").strip()

        if not username:
            return render_template(
                "forgot_password.html",
                step="lookup",
                message="Please enter your username."
            )

        user = User.query.filter_by(username=username).first()
        if not user:
            return render_template(
                "forgot_password.html",
                step="lookup",
                message="No account found with that username."
            )

        has_security_question = bool(user.security_question and user.security_answer_hash)

        # Step 1: Locate account and show recovery method
        if step == "lookup":
            if not has_security_question and user.role == "student":
                return render_template(
                    "forgot_password.html",
                    step="lookup",
                    message=(
                        "This student account has not set a security question yet. "
                        "Please ask your class teacher to reset your password from the Roster page, "
                        "then set a security question in Settings."
                    )
                )

            return render_template(
                "forgot_password.html",
                step="reset",
                target_user=user,
                has_security_question=has_security_question,
                message=""
            )

        # Step 2: Verify recovery answer or teacher code and set new password
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        verified = False
        error_message = ""

        if has_security_question:
            answer = request.form.get("security_answer", "").strip().lower()
            if not answer or not check_password_hash(user.security_answer_hash, answer):
                error_message = "Incorrect answer to the security question."
            else:
                verified = True
        elif user.role == "teacher":
            code = request.form.get("teacher_code", "")
            if not code or not secrets.compare_digest(code, TEACHER_CODE):
                error_message = "Invalid teacher authorization code."
            else:
                verified = True
        else:
            error_message = "Please ask your class teacher to reset your password."

        if verified:
            pwd_error = validate_password(new_password)
            if pwd_error:
                error_message = pwd_error
            elif new_password != confirm_password:
                error_message = "New passwords do not match."

        if error_message:
            return render_template(
                "forgot_password.html",
                step="reset",
                target_user=user,
                has_security_question=has_security_question,
                message=error_message
            )

        user.password = generate_password_hash(new_password)
        db.session.commit()

        flash("Password reset successfully. You can now sign in with your new password.", "success")
        return redirect(url_for("login"))

    return render_template(
        "forgot_password.html",
        step="lookup",
        message=""
    )


# ==========================================
# LOGIN
# ==========================================

@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    device_token = get_device_token()
    device_hash = hash_device_token(device_token)

    if request.method == "POST":
        user = User.query.filter_by(
            username=request.form.get("username", "").strip()
        ).first()

        if user and check_password_hash(user.password, request.form.get("password", "")):
            device_record = DeviceCooldown.query.filter_by(
                device_hash=device_hash
            ).first()

            # Student account switching is blocked for 30 minutes.
            # The same student can always sign back in on this device.
            if user.role == "student" and device_record:
                seconds_left = remaining_cooldown_seconds(device_record)
                if seconds_left > 0 and device_record.last_user_id != user.id:
                    minutes_left = (seconds_left + 59) // 60
                    message = (
                        "This device recently used another student account. "
                        f"Please wait {minutes_left} minute(s) before switching accounts."
                    )
                    response = make_response(render_template(
                        "login.html",
                        message=message,
                        cooldown_remaining=seconds_left
                    ))
                    return attach_device_cookie(response, device_token)

            session.clear()
            session.update(
                user_id=user.id,
                username=user.username,
                role=user.role
            )

            if user.role == "student":
                if not device_record:
                    device_record = DeviceCooldown(
                        device_hash=device_hash,
                        last_user_id=user.id,
                        cooldown_until=None
                    )
                    db.session.add(device_record)
                elif remaining_cooldown_seconds(device_record) == 0:
                    device_record.last_user_id = user.id
                    device_record.cooldown_until = None
                    device_record.updated_at = local_now()
                db.session.commit()

            # Remind existing users without a saved security question to configure one
            if not user.security_question or not user.security_answer_hash:
                flash(
                    Markup(
                        "Security reminder: You haven't set a recovery security question yet. "
                        f'Please visit <a href="{url_for("settings")}" style="font-weight: 700; text-decoration: underline;">Settings</a> '
                        "to configure one so you can reset your password if forgotten."
                    ),
                    "error"
                )

            next_url = session.pop("next_after_login", None)
            if next_url and next_url.startswith("/") and not next_url.startswith("//"):
                response = make_response(redirect(next_url))
            else:
                response = make_response(redirect(url_for("dashboard")))
            return attach_device_cookie(response, device_token)

        response = make_response(render_template(
            "login.html",
            message="Incorrect username or password.",
            cooldown_remaining=0
        ))
        return attach_device_cookie(response, device_token)

    response = make_response(render_template(
        "login.html",
        message="",
        cooldown_remaining=0
    ))
    return attach_device_cookie(response, device_token)


@app.route("/logout")
def logout():
    # Start cooldown only on explicit student logout.
    if session.get("role") == "student" and session.get("user_id"):
        token = request.cookies.get(DEVICE_COOKIE_NAME)
        if token:
            device_record = get_device_cooldown(token)
            if not device_record:
                device_record = DeviceCooldown(
                    device_hash=hash_device_token(token),
                    last_user_id=session["user_id"]
                )
                db.session.add(device_record)

            device_record.last_user_id = session["user_id"]
            device_record.cooldown_until = (
                local_now() + timedelta(minutes=ACCOUNT_SWITCH_COOLDOWN_MINUTES)
            )
            device_record.updated_at = local_now()
            db.session.commit()

    session.clear()
    return redirect(url_for("home"))


# ==========================================
# SETTINGS, ENROLLMENT, SECTION TRANSFER & EXPORTS
# ==========================================

def build_device_status():
    token = request.cookies.get(DEVICE_COOKIE_NAME)
    device_record = get_device_cooldown(token) if token else None
    seconds_left = remaining_cooldown_seconds(device_record)
    minutes_left = (seconds_left + 59) // 60 if seconds_left > 0 else 0
    bound_user = device_record.last_user if (device_record and device_record.last_user) else None

    return {
        "has_token": bool(token),
        "is_bound": bool(device_record and bound_user),
        "bound_username": bound_user.username if bound_user else None,
        "is_current_user": bool(bound_user and bound_user.id == session.get("user_id")),
        "cooldown_seconds": seconds_left,
        "cooldown_minutes": minutes_left,
        "cooldown_until_str": (
            device_record.cooldown_until.strftime("%I:%M %p")
            if (device_record and device_record.cooldown_until and seconds_left > 0)
            else None
        ),
        "policy_minutes": ACCOUNT_SWITCH_COOLDOWN_MINUTES
    }


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    user = db.session.get(User, session["user_id"])

    if not user:
        session.clear()
        flash("Session expired. Please sign in again.", "error")
        return redirect(url_for("login"))

    enrollment = None
    past_enrollments = []
    attendance_count = 0

    if user.role == "student":
        if user.section:
            enrollment = StudentEnrollment.query.filter_by(
                user_id=user.id,
                section=user.section
            ).first()
            if not enrollment:
                enrollment = StudentEnrollment(
                    user_id=user.id,
                    section=user.section,
                    status="Active"
                )
                db.session.add(enrollment)
                db.session.commit()

        past_enrollments = (
            StudentEnrollment.query
            .filter(
                StudentEnrollment.user_id == user.id,
                StudentEnrollment.section != (user.section or "")
            )
            .all()
        )
        attendance_count = Attendance.query.filter_by(user_id=user.id).count()

    default_grace_minutes = (
        user.default_grace_minutes
        if user.default_grace_minutes is not None
        else LATE_GRACE_MINUTES
    )
    device_status = build_device_status()

    if request.method == "POST":
        action = request.form.get("action", "password")

        # 1. Update Display Name / Username
        if action == "profile":
            new_username = request.form.get("username", "").strip()

            if not new_username:
                flash("Name cannot be empty.", "error")
            elif len(new_username) > 50:
                flash("Name must be 50 characters or fewer.", "error")
            elif new_username == user.username:
                flash("No changes were made to your name.", "error")
            elif User.query.filter(User.username == new_username, User.id != user.id).first():
                flash("That name is already in use by another account.", "error")
            else:
                user.username = new_username
                db.session.commit()
                session["username"] = new_username
                flash("Your name has been updated.", "success")

            return redirect(url_for("settings"))

        # 2. Student Section Update / Transfer
        if action == "section":
            if user.role != "student":
                flash("Only student accounts can update sections.", "error")
                return redirect(url_for("settings"))

            new_section = request.form.get("section", "").strip()
            if new_section not in set(VALID_SECTIONS):
                flash("Please select a valid course, year, and section.", "error")
            elif new_section == user.section:
                flash(f"You are already enrolled in {new_section}.", "error")
            elif enrollment and enrollment.status in ("Dropped", "LOA"):
                flash(
                    f"Cannot transfer section while your enrollment status is {enrollment.status}. Please contact your instructor.",
                    "error"
                )
            else:
                if enrollment and enrollment.status == "Active":
                    enrollment.status = "Transferred"

                target_enrollment = StudentEnrollment.query.filter_by(
                    user_id=user.id,
                    section=new_section
                ).first()

                if target_enrollment:
                    target_enrollment.status = "Active"
                else:
                    db.session.add(StudentEnrollment(
                        user_id=user.id,
                        section=new_section,
                        status="Active"
                    ))

                user.section = new_section
                db.session.commit()
                flash(
                    f"Section updated to {new_section}. Your dashboard now reflects your new section.",
                    "success"
                )

            return redirect(url_for("settings"))

        # 3. Teacher Default Late Grace Period
        if action == "grace_period":
            if user.role != "teacher":
                flash("Only teacher accounts can configure grace periods.", "error")
                return redirect(url_for("settings"))

            raw_minutes = request.form.get("default_grace_minutes", "").strip()
            try:
                minutes = int(raw_minutes)
                if minutes < 0 or minutes > 120:
                    raise ValueError
            except ValueError:
                flash("Please enter a valid grace period between 0 and 120 minutes.", "error")
                return redirect(url_for("settings"))

            user.default_grace_minutes = minutes
            db.session.commit()
            flash(f"Default late grace period updated to {minutes} minute(s).", "success")
            return redirect(url_for("settings"))

        # 4. Security Question & Recovery Answer
        if action == "security":
            question = request.form.get("security_question", "").strip()
            answer = request.form.get("security_answer", "").strip()
            current_password = request.form.get("current_password", "")

            if not check_password_hash(user.password, current_password):
                flash("Incorrect current password.", "error")
            elif question not in SECURITY_QUESTIONS:
                flash("Please select a valid security question.", "error")
            elif len(answer) < 2:
                flash("Security answer must be at least 2 characters long.", "error")
            else:
                user.security_question = question
                user.security_answer_hash = generate_password_hash(answer.lower())
                db.session.commit()
                flash("Account recovery security question saved.", "success")

            return redirect(url_for("settings"))

        # 5. Change Password
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        pwd_error = validate_password(new_password)

        message = ""
        if not check_password_hash(user.password, current_password):
            message = "Incorrect current password."
        elif pwd_error:
            message = pwd_error
        elif new_password != confirm_password:
            message = "New passwords do not match."

        if message:
            flash(message, "error")
            return render_template(
                "settings.html",
                user=user,
                enrollment=enrollment,
                past_enrollments=past_enrollments,
                attendance_count=attendance_count,
                valid_sections=VALID_SECTIONS,
                security_questions=SECURITY_QUESTIONS,
                default_grace_minutes=default_grace_minutes,
                device_status=device_status
            )

        user.password = generate_password_hash(new_password)
        db.session.commit()
        flash("Password updated successfully.", "success")
        return redirect(url_for("settings"))

    return render_template(
        "settings.html",
        user=user,
        enrollment=enrollment,
        past_enrollments=past_enrollments,
        attendance_count=attendance_count,
        valid_sections=VALID_SECTIONS,
        security_questions=SECURITY_QUESTIONS,
        default_grace_minutes=default_grace_minutes,
        device_status=device_status
    )


@app.route("/settings/export-attendance.csv")
@login_required
@role_required("student")
def export_student_attendance_csv():
    student = db.session.get(User, session["user_id"])
    if not student:
        session.clear()
        flash("Session expired. Please sign in again.", "error")
        return redirect(url_for("login"))

    now = local_now()
    records = (
        Attendance.query
        .filter_by(user_id=student.id)
        .order_by(Attendance.attendance_date.desc(), Attendance.id.desc())
        .all()
    )

    updated = False
    for rec in records:
        if rec.status == "Pending" and not rec.check_in_time and rec.schedule:
            grace_mins = effective_grace_minutes(rec.schedule)
            grace_end = (
                datetime.combine(rec.attendance_date, rec.schedule.start_time)
                + timedelta(minutes=grace_mins)
            )
            if now > grace_end:
                rec.status = "Absent"
                updated = True
    if updated:
        db.session.commit()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Student Name",
        "Section",
        "Subject",
        "Room",
        "Date",
        "Check In",
        "Check Out",
        "Status"
    ])

    for rec in records:
        sch = rec.schedule
        writer.writerow([
            student.username,
            sch.section if sch else (student.section or ""),
            sch.subject if sch else "Unknown Subject",
            (sch.room or "Not set") if sch else "Not set",
            rec.attendance_date.isoformat(),
            rec.check_in_time.strftime("%Y-%m-%d %I:%M %p") if rec.check_in_time else "",
            rec.check_out_time.strftime("%Y-%m-%d %I:%M %p") if rec.check_out_time else "",
            rec.status
        ])

    csv_bytes = ("\ufeff" + output.getvalue()).encode("utf-8")
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in student.username)
    filename = f"{safe_name}_attendance_{now.date().isoformat()}.csv"

    return Response(
        csv_bytes,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )


# ==========================================
# DASHBOARD REDIRECT
# ==========================================

@app.route("/dashboard")
@login_required
def dashboard():
    if session["role"] == "teacher":
        return redirect(url_for("teacher_dashboard"))
    return redirect(url_for("student_dashboard"))


# ==========================================
# STUDENT DASHBOARD
# ==========================================

@app.route("/student")
@login_required
@role_required("student")
def student_dashboard():
    student = db.session.get(User, session["user_id"])

    if not student:
        session.clear()
        flash("Your session has expired or the database was reset. Please log in again.", "error")
        return redirect(url_for("login"))

    now = local_now()

    enrollment = StudentEnrollment.query.filter_by(user_id=student.id, section=student.section).first()
    if enrollment and enrollment.status != "Active":
        flash(f"Your enrollment status is currently marked as: {enrollment.status}.", "error")

    schedules = Schedule.query.filter(
        Schedule.section == student.section,
        or_(
            Schedule.schedule_date == now.date(),
            (Schedule.schedule_date.is_(None)) &
            (Schedule.day_of_week == now.weekday()) &
            (Schedule.day_of_week < 6)
        )
    ).order_by(Schedule.start_time).all()

    sessions = []
    for sch in schedules:
        record = Attendance.query.filter_by(
            user_id=student.id,
            schedule_id=sch.id,
            attendance_date=now.date()
        ).first()

        start = datetime.combine(now.date(), sch.start_time)
        end = datetime.combine(now.date(), sch.end_time)

        sessions.append({
            "schedule": sch,
            "record": record,
            "can_check_in": (
                enrollment and enrollment.status == "Active"
                and start - timedelta(minutes=10) <= now <= end
                and (not record or not record.check_in_time)
            ),
            "can_check_out": bool(
                record
                and record.check_in_time
                and not record.check_out_time
            )
        })

    records = Attendance.query.filter_by(
        user_id=student.id
    ).order_by(Attendance.attendance_date.desc()).limit(30).all()

    for rec in records:
        if rec.status == "Pending" and not rec.check_in_time and rec.schedule:
            grace_mins = effective_grace_minutes(rec.schedule)
            grace_end = (
                datetime.combine(rec.attendance_date, rec.schedule.start_time)
                + timedelta(minutes=grace_mins)
            )
            if now > grace_end:
                rec.status = "Absent"
    db.session.commit()

    return render_template(
        "student_dashboard.html",
        student=student,
        class_sessions=sessions,
        records=records,
        now=now,
        enrollment_status=enrollment.status if enrollment else "Active"
    )


# ==========================================
# TEACHER DASHBOARD
# ==========================================

@app.route("/teacher")
@login_required
@role_required("teacher")
def teacher_dashboard():
    now = local_now()
    teacher = db.session.get(User, session["user_id"])
    default_grace_minutes = (
        teacher.default_grace_minutes
        if (teacher and teacher.default_grace_minutes is not None)
        else LATE_GRACE_MINUTES
    )

    schedules = Schedule.query.filter_by(
        teacher_id=session["user_id"]
    ).order_by(Schedule.schedule_date, Schedule.day_of_week, Schedule.start_time).all()

    all_schedules = Schedule.query.order_by(
        Schedule.schedule_date, Schedule.day_of_week, Schedule.start_time
    ).all()
    today = [s for s in schedules if schedule_is_on_date(s, now.date())]

    stats = {"present": 0, "late": 0, "absent": 0}

    for sch in today:
        active_enrollments = StudentEnrollment.query.filter_by(section=sch.section, status="Active").all()
        class_start_dt = datetime.combine(now.date(), sch.start_time)
        grace_dt = class_start_dt + timedelta(minutes=effective_grace_minutes(sch))

        for enr in active_enrollments:
            student = enr.student
            rec = get_or_create_record(student, sch)

            if not rec.check_in_time and now > grace_dt:
                rec.status = "Absent"

            if rec.check_in_time:
                status_key = rec.status.lower()
                if status_key in stats:
                    stats[status_key] += 1
            elif now > grace_dt:
                stats["absent"] += 1

    db.session.commit()

    return render_template(
        "teacher_dashboard.html",
        schedules=schedules,
        all_schedules=all_schedules,
        today_schedules=today,
        stats=stats,
        default_grace_minutes=default_grace_minutes,
        now_date=now.date().isoformat(),
        day_names=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    )


# ==========================================
# TEACHER ROSTER MANAGEMENT & PASSWORD RESET
# ==========================================

@app.route("/teacher/roster", methods=["GET", "POST"])
@login_required
@role_required("teacher")
def teacher_roster():
    selected_section = request.args.get("section", "BSIT 1-1")

    if request.method == "POST":
        enrollment_id = request.form.get("enrollment_id")
        new_status = request.form.get("status")

        enr = db.session.get(StudentEnrollment, enrollment_id)
        if enr and new_status in ("Active", "Dropped", "LOA"):
            enr.status = new_status
            db.session.commit()
            flash(f"Updated status for {enr.student.username} to {new_status}.", "success")

        return redirect(url_for("teacher_roster", section=selected_section))

    students = User.query.filter_by(role="student").all()
    for st in students:
        if st.section:
            existing = StudentEnrollment.query.filter_by(user_id=st.id, section=st.section).first()
            if not existing:
                db.session.add(StudentEnrollment(user_id=st.id, section=st.section, status="Active"))
    db.session.commit()

    enrollments = (
        StudentEnrollment.query
        .join(User)
        .filter(StudentEnrollment.section == selected_section)
        .order_by(User.username)
        .all()
    )

    return render_template(
        "teacher_roster.html",
        selected_section=selected_section,
        valid_sections=VALID_SECTIONS,
        enrollments=enrollments
    )


@app.route("/teacher/roster/reset-password", methods=["POST"])
@login_required
@role_required("teacher")
def teacher_reset_student_password():
    selected_section = request.form.get("section", "BSIT 1-1")
    student_id = request.form.get("student_id")
    temp_password = request.form.get("temp_password", "").strip()

    student = db.session.get(User, student_id)
    if not student or student.role != "student":
        flash("Student account not found.", "error")
        return redirect(url_for("teacher_roster", section=selected_section))

    pwd_error = validate_password(temp_password)
    if pwd_error:
        flash(f"Temporary password invalid: {pwd_error}", "error")
        return redirect(url_for("teacher_roster", section=selected_section))

    student.password = generate_password_hash(temp_password)
    db.session.commit()

    flash(
        f"Password for {student.username} reset to temporary password: {temp_password}",
        "success"
    )
    return redirect(url_for("teacher_roster", section=selected_section))


# ==========================================
# SCHEDULE QR CODES
# ==========================================

def get_schedule_scan_url(schedule_id):
    return url_for("scan_schedule", schedule_id=schedule_id, _external=True)


@app.route("/schedule/<int:schedule_id>/qr")
@login_required
@role_required("teacher")
def schedule_qr(schedule_id):
    sch = Schedule.query.filter_by(
        id=schedule_id,
        teacher_id=session["user_id"]
    ).first_or_404()

    return render_template(
        "schedule_qr.html",
        schedule=sch,
        scan_url=get_schedule_scan_url(sch.id),
        day_names=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    )


@app.route("/schedule/<int:schedule_id>/qr.png")
@login_required
@role_required("teacher")
def schedule_qr_image(schedule_id):
    sch = Schedule.query.filter_by(
        id=schedule_id,
        teacher_id=session["user_id"]
    ).first_or_404()

    qr = qrcode.QRCode(box_size=8, border=4)
    qr.add_data(get_schedule_scan_url(sch.id))
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")

    image_file = io.BytesIO()
    image.save(image_file, format="PNG")
    image_file.seek(0)

    return send_file(image_file, mimetype="image/png", download_name=f"schedule-{sch.id}-qr.png")


@app.route("/schedule/<int:schedule_id>/scan")
def scan_schedule(schedule_id):
    sch = Schedule.query.get_or_404(schedule_id)

    if "user_id" not in session:
        session["next_after_login"] = url_for("scan_schedule", schedule_id=sch.id)
        return redirect(url_for("login"))

    if session.get("role") != "student":
        flash("Please sign in with a student account to use attendance QR codes.", "error")
        return redirect(url_for("dashboard"))

    student = db.session.get(User, session["user_id"])
    if not student or student.section != sch.section:
        flash("This QR code is for a different section.", "error")
        return redirect(url_for("student_dashboard"))

    enrollment = StudentEnrollment.query.filter_by(user_id=student.id, section=student.section).first()
    if enrollment and enrollment.status != "Active":
        flash(f"Cannot check in. Your status is currently {enrollment.status}.", "error")
        return redirect(url_for("student_dashboard"))

    now = local_now()
    record = Attendance.query.filter_by(
        user_id=student.id,
        schedule_id=sch.id,
        attendance_date=now.date()
    ).first()

    start = datetime.combine(now.date(), sch.start_time)
    end = datetime.combine(now.date(), sch.end_time)
    is_today = schedule_is_on_date(sch, now.date())
    can_check_in = (
        is_today
        and start - timedelta(minutes=10) <= now <= end
        and (not record or not record.check_in_time)
    )
    can_check_out = bool(record and record.check_in_time and not record.check_out_time)

    return render_template(
        "qr_checkin.html",
        student=student,
        schedule=sch,
        record=record,
        now=now,
        can_check_in=can_check_in,
        can_check_out=can_check_out,
        is_today=is_today
    )


# ==========================================
# ADD CLASS SCHEDULE (SECTION-WIDE CONFLICT CHECKING)
# ==========================================

@app.route("/schedule/add", methods=["POST"])
@login_required
@role_required("teacher")
def add_schedule():
    try:
        teacher = db.session.get(User, session["user_id"])
        fallback_grace = (
            teacher.default_grace_minutes
            if (teacher and teacher.default_grace_minutes is not None)
            else LATE_GRACE_MINUTES
        )

        subject = request.form.get("subject", "").strip()
        section = request.form.get("section", "").strip()
        room = request.form.get("room", "").strip()
        schedule_type = request.form.get("schedule_type", "weekly")
        start = time.fromisoformat(request.form.get("start_time", ""))
        end = time.fromisoformat(request.form.get("end_time", ""))

        raw_grace = request.form.get("grace_minutes", "").strip()
        grace_minutes = int(raw_grace) if raw_grace != "" else fallback_grace
        if grace_minutes < 0 or grace_minutes > 120:
            raise ValueError("Grace period must be between 0 and 120 minutes.")

        if schedule_type == "specific":
            date_text = request.form.get("schedule_date", "")
            if not date_text:
                raise ValueError("Please select a class date.")
            selected_date = date.fromisoformat(date_text)
            if selected_date < local_now().date():
                raise ValueError("Please choose today or a future date.")
            if selected_date.weekday() == 6:
                raise ValueError("Classes cannot be scheduled on Sunday.")
            day = selected_date.weekday()
        elif schedule_type == "weekly":
            selected_date = None
            day = int(request.form.get("day_of_week", ""))
            if day not in range(6):
                raise ValueError("Please select Monday to Saturday. Sunday is not a class day.")
        else:
            raise ValueError("Invalid schedule type.")

        if not subject or section not in set(VALID_SECTIONS) or end <= start or not room:
            raise ValueError("Check the subject, section, room, date, and time.")

        candidates = Schedule.query.filter(
            Schedule.section == section,
            Schedule.day_of_week == day,
            Schedule.start_time < end,
            Schedule.end_time > start
        ).all()

        conflicting_schedule = None
        for existing in candidates:
            if selected_date is None:
                if existing.schedule_date and existing.schedule_date < local_now().date():
                    continue
                conflicting_schedule = existing
            elif existing.schedule_date is None or existing.schedule_date == selected_date:
                conflicting_schedule = existing
            if conflicting_schedule:
                break

        if conflicting_schedule:
            when = (
                selected_date.strftime("%B %d, %Y")
                if selected_date else ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"][day]
            )
            flash(
                f"Schedule conflict on {when}! Section {section} already has {conflicting_schedule.subject} during this time.",
                "error"
            )
            return redirect(url_for("teacher_dashboard"))

        schedule = Schedule(
            teacher_id=session["user_id"],
            subject=subject,
            section=section,
            room=room,
            day_of_week=day,
            schedule_date=selected_date,
            start_time=start,
            end_time=end,
            grace_minutes=grace_minutes
        )

        db.session.add(schedule)
        db.session.commit()

        if selected_date:
            flash(
                f"One-time class added for {selected_date.strftime('%B %d, %Y')} ({grace_minutes}-min grace period).",
                "success"
            )
        else:
            flash(
                f"Weekly class schedule added ({grace_minutes}-min grace period).",
                "success"
            )

    except (ValueError, TypeError):
        db.session.rollback()
        flash("Could not add schedule. Check all fields and try again.", "error")

    return redirect(url_for("teacher_dashboard"))


# ==========================================
# DELETE CLASS SCHEDULE
# ==========================================

@app.route("/schedule/<int:schedule_id>/delete", methods=["POST"])
@login_required
@role_required("teacher")
def delete_schedule(schedule_id):
    sch = Schedule.query.filter_by(
        id=schedule_id,
        teacher_id=session["user_id"]
    ).first_or_404()

    if Attendance.query.filter_by(schedule_id=sch.id).first():
        flash("This schedule has attendance records and cannot be deleted.", "error")
    else:
        db.session.delete(sch)
        db.session.commit()
        flash("Schedule deleted.", "success")

    return redirect(url_for("teacher_dashboard"))


# ==========================================
# CHECK IN AND CHECK OUT
# ==========================================

def attendance_action(schedule_id, action):
    if "user_id" not in session or session.get("role") != "student":
        return jsonify({"ok": False, "message": "Please sign in as a student."}), 401

    student = db.session.get(User, session["user_id"])

    enrollment = StudentEnrollment.query.filter_by(user_id=student.id, section=student.section).first()
    if enrollment and enrollment.status != "Active":
        return jsonify({"ok": False, "message": f"Cannot check in. Your status is {enrollment.status}."}), 403

    sch = Schedule.query.filter_by(
        id=schedule_id,
        section=student.section
    ).first_or_404()

    now = local_now()

    if not schedule_is_on_date(sch, now.date()):
        return jsonify({"ok": False, "message": "This class is not scheduled for today."}), 400

    start = datetime.combine(now.date(), sch.start_time)
    end = datetime.combine(now.date(), sch.end_time)

    rec = get_or_create_record(student, sch, now.date())

    if action == "check_in":
        data = request.get_json(silent=True) or {}
        try:
            lat = float(data.get("latitude"))
            lon = float(data.get("longitude"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "GPS location permission is required to check in."}), 400

        if distance_m(lat, lon, CAMPUS_LATITUDE, CAMPUS_LONGITUDE) > CAMPUS_RADIUS_METERS:
            return jsonify({"ok": False, "message": "You must be within school grounds to check in."}), 403

        if now < start - timedelta(minutes=10) or now > end:
            return jsonify({
                "ok": False,
                "message": "Check-in is available 10 minutes before class until class ends."
            }), 400

        if rec.check_in_time:
            return jsonify({"ok": False, "message": "You have already checked in."}), 400

        rec.check_in_time = now

        if now > start + timedelta(minutes=effective_grace_minutes(sch)):
            rec.status = "Late"
        else:
            rec.status = "Present"

    else:
        if not rec.check_in_time or rec.check_out_time:
            return jsonify({"ok": False, "message": "You cannot check out right now."}), 400

        rec.check_out_time = now
        if now < end:
            rec.status = "Early Checkout"

    db.session.commit()

    message = "Checked in successfully." if action == "check_in" else "Checked out successfully."
    return jsonify({"ok": True, "message": message})


@app.route("/check-in/<int:schedule_id>", methods=["POST"])
def check_in(schedule_id):
    return attendance_action(schedule_id, "check_in")


@app.route("/check-out/<int:schedule_id>", methods=["POST"])
def check_out(schedule_id):
    return attendance_action(schedule_id, "check_out")


# ==========================================
# TEACHER ATTENDANCE RECORDS & CSV EXPORT
# ==========================================

def build_teacher_attendance_rows(teacher_id, target_date):
    schedules = Schedule.query.filter_by(teacher_id=teacher_id).all()
    rows = []

    for sch in schedules:
        if not schedule_is_on_date(sch, target_date):
            continue
        active_enrollments = StudentEnrollment.query.filter_by(
            section=sch.section,
            status="Active"
        ).all()
        for enr in active_enrollments:
            student = enr.student
            rec = Attendance.query.filter_by(
                user_id=student.id,
                schedule_id=sch.id,
                attendance_date=target_date
            ).first()

            rows.append({
                "student": student,
                "schedule": sch,
                "record": rec,
                "status": rec.status if rec else "Absent"
            })

    return rows


def parse_attendance_date(raw_date):
    if not raw_date:
        return local_now().date()
    try:
        return date.fromisoformat(raw_date)
    except ValueError:
        return local_now().date()


@app.route("/attendance")
@login_required
@role_required("teacher")
def teacher_attendance():
    selected_date = parse_attendance_date(request.args.get("date"))
    rows = build_teacher_attendance_rows(session["user_id"], selected_date)

    stats = {
        "present": sum(1 for r in rows if r["status"] == "Present"),
        "late": sum(1 for r in rows if r["status"] == "Late"),
        "absent": sum(1 for r in rows if r["status"] == "Absent"),
        "early_checkout": sum(1 for r in rows if r["status"] == "Early Checkout"),
        "total": len(rows),
    }

    return render_template(
        "teacher_attendance.html",
        rows=rows,
        selected_date=selected_date,
        stats=stats
    )


@app.route("/attendance/export.csv")
@login_required
@role_required("teacher")
def export_attendance_csv():
    selected_date = parse_attendance_date(request.args.get("date"))
    rows = build_teacher_attendance_rows(session["user_id"], selected_date)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Student Username",
        "Section",
        "Subject",
        "Room",
        "Date",
        "Check In",
        "Check Out",
        "Status"
    ])

    for row in rows:
        rec = row["record"]
        writer.writerow([
            row["student"].username,
            row["schedule"].section,
            row["schedule"].subject,
            row["schedule"].room or "Not set",
            selected_date.isoformat(),
            rec.check_in_time.strftime("%Y-%m-%d %I:%M %p") if rec and rec.check_in_time else "",
            rec.check_out_time.strftime("%Y-%m-%d %I:%M %p") if rec and rec.check_out_time else "",
            row["status"]
        ])

    csv_bytes = ("\ufeff" + output.getvalue()).encode("utf-8")
    filename = f"attendance_{selected_date.isoformat()}.csv"

    return Response(
        csv_bytes,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )


# ==========================================
# PHASE 3 TOOLS
# ==========================================

@app.route("/teacher/phase3-tools")
@login_required
@role_required("teacher")
def phase3_tools_page():
    selected_date = parse_attendance_date(request.args.get("date"))
    keyword = request.args.get("search", "").strip()
    sort_by = request.args.get("sort", "student")

    records = build_teacher_attendance_rows(session["user_id"], selected_date)
    filtered_records = linear_search(records, keyword)

    sort_functions = {
        "student": lambda row: row["student"].username.lower(),
        "subject": lambda row: row["schedule"].subject.lower(),
        "status": lambda row: row["status"].lower()
    }
    if sort_by not in sort_functions:
        sort_by = "student"
    filtered_records = insertion_sort(filtered_records, sort_functions[sort_by])

    summary = build_attendance_summary(records)
    activity_stack = build_recent_activity_stack(records)
    recent_activity = list(reversed(activity_stack.items[-5:]))

    return render_template(
        "phase3_tools.html",
        records=filtered_records,
        total_records=len(records),
        summary=summary,
        recent_activity=recent_activity,
        selected_date=selected_date,
        keyword=keyword,
        sort_by=sort_by,
        stack_size=activity_stack.size(),
        stack_top=activity_stack.peek()
    )


# ==========================================
# RUN APPLICATION
# ==========================================

with app.app_context():
    print("DATABASE LOCATION:")
    print(db.engine.url)
    print("INSTANCE FOLDER:")
    print(app.instance_path)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
```[cite: 12]

---

### Deploy to Render

```bash
git add app.py
git commit -m "Pass attendance stats to teacher_attendance template"
git push origin main
