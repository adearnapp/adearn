"""
AdEarn — "Watch Ads and Earn" platform
Flask + SQLite. Users NEVER pay anything: signup is free, no deposits,
no fees, balances are real (earned only by watching ads and invite bonuses).

INTERNAL NUMBERS (never shown in the UI):
  UNITS_PER_AD       = 15        (200 video ads watched = $0.30, i.e. $0.0015/ad)
  MIN_PAYOUT_UNITS   = 50000     (minimum payout $5.00)
  ADS_FOR_MIN_PAYOUT = 3334      (3334 ads x $0.0015 = $5.001; 3333 ads = $4.9995, short)
  REFERRAL_BONUS     = 10000     ($1.00 bonus per 5 referred signups)
  AD_WATCH_SECONDS   = 10        (each demo ad must be watched 10 seconds)
  DAILY_AD_LIMIT     = unlimited (owner order 14 Dec 2026: no daily cap)
  PAYOUT RULE (final, 13 Dec 2026): payout needs ALL THREE —
  balance >= $5.00 AND at least 1 video ad watched AND at least 1 referred
  friend who signed up. Inviting friends is NOT compulsory beyond that 1.

Balances are tracked as INTEGER UNITS (1 unit = $0.0001, a hundredth of a cent).
Ad earnings: 1 ad = 15 units. Invite bonus: $1.00 = 10,000 units per 5 signups.
Display currency is US DOLLARS everywhere. Rs. equivalents (at the reference
rate Rs. 280 = $1) are shown only as a helper — the dollar amount is what
the site uses.

PAYOUT METHODS (international, grouped by country):
  Pakistan: JazzCash / Easypaisa (mobile 03XX-XXXXXXX)
  India: UPI (UPI ID), PayTM (10-digit mobile), Bank Transfer (account + IFSC)
  Bangladesh: bKash (mobile 01XXXXXXXXX)
  International: PayPal / Payoneer (email)
Admin pays manually, then marks Paid.

ADS: real in-card A-Ads banner 300x250 (separate unit per card) in
all three ad cards — ads only inside the card, never on the screen.
Google AdSense is deliberately NOT used (it bans paying users to watch ads).
"""
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (
    Flask, g, jsonify, redirect, render_template, request, send_file,
    session, url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from translations import LANGUAGES, STRINGS

# ---------------------------------------------------------------- config
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("ADEARN_DB", os.path.join(BASE_DIR, "adearn.db"))

UNITS_PER_AD = 15             # 1 ad = $0.0015 → 200 ads = $0.30 (internal only)
MIN_PAYOUT_UNITS = 50000      # $5.00 minimum payout (50000 units)
ADS_FOR_MIN_PAYOUT = 3334     # ceil(50000 / 15) — internal only, never displayed
REFERRAL_BONUS_EVERY = 5      # bonus every 5 referred signups
REFERRAL_BONUS_UNITS = 10000  # $1.00 bonus per 5 signups
AD_WATCH_SECONDS = 10
DAILY_AD_LIMIT = 100000  # effectively unlimited (owner order)

RS_PER_USD = 280              # REFERENCE rate only, for Rs. equivalents
                              # shown to the admin (payouts go out in Rs.).

ADMIN_USER = os.environ.get("ADEARN_ADMIN_USER", "admin")
# Secrets come ONLY from env vars — the app refuses to start without them.
# Set ADEARN_SECRET_KEY and ADEARN_ADMIN_PASS before starting. The admin
# password seeds the admin account on first run; changing it on the admin
# page updates the stored hash (the env var is only the initial password).
SECRET_KEY = os.environ.get("ADEARN_SECRET_KEY")
ADMIN_PASS = os.environ.get("ADEARN_ADMIN_PASS")
if not SECRET_KEY:
    raise RuntimeError(
        "ADEARN_SECRET_KEY is not set — set it in the environment before "
        "starting AdEarn (never commit a secret key)."
    )
if not ADMIN_PASS:
    raise RuntimeError(
        "ADEARN_ADMIN_PASS is not set — set it in the environment before "
        "starting AdEarn (never commit an admin password)."
    )

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("ADEARN_SECURE_COOKIES", "1") == "1"
# Behind Railway's HTTPS proxy, so url_for(..., _external=True) builds https://
# links (og:image, referral links) instead of http://.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


def csrf_token():
    tok = session.get("csrf_token")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["csrf_token"] = tok
    return tok


@app.context_processor
def _inject_csrf():
    return {"csrf_token": csrf_token}


@app.before_request
def _csrf_origin_check():
    """Block cross-origin POSTs (ad creatives run sandboxed with an
    opaque origin, so their POSTs arrive with Origin: null)."""
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin:
            from urllib.parse import urlparse
            if urlparse(origin).netloc != request.host:
                return jsonify({"ok": False, "error": "Forbidden"}), 403
        sent = request.headers.get("X-CSRFToken") or request.form.get("csrf_token")
        expected = session.get("csrf_token")
        if expected and sent != expected:
            return jsonify({"ok": False, "error": "Forbidden"}), 403


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline' https:; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
        "frame-src https:; connect-src 'self' https:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'",
    )
    return resp


# ---------------------------------------------------------------- language
def get_lang():
    lang = session.get("lang") or "en"
    return lang if lang in LANGUAGES else "en"


def translate(key, **kw):
    lang = get_lang()
    text = STRINGS.get(lang, {}).get(key) or STRINGS["en"].get(key) or key
    try:
        return text.format(**kw) if kw else text
    except (KeyError, IndexError):
        return text


@app.before_request
def _pick_language():
    # Language changes only after login.
    if not session.get("user_id"):
        return
    lang = request.args.get("lang")
    if lang in LANGUAGES:
        session["lang"] = lang


@app.context_processor
def _inject_i18n():
    lang = get_lang()
    user = current_user() if session.get("user_id") else None
    notifs = []
    if user:
        notifs.append(translate("notif_welcome"))
        notifs.append(
            translate("notif_balance", amount=usd_str(balance_units(user["id"])))
        )
        notifs.append(
            translate("notif_invites", n=referral_count(user["id"]))
        )
    return {
        "t": translate,
        "lang": lang,
        "rtl": LANGUAGES[lang]["rtl"],
        "LANGUAGES": LANGUAGES,
        "notifs": notifs,
    }


# ---------------------------------------------------------------- database
def normalize_email(email):
    """Canonical form for uniqueness checks. For Gmail/Googlemail, dots in
    the local part and +tags are ignored (they all deliver to one inbox)."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return email
    local, domain = email.rsplit("@", 1)
    if domain in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def client_ip():
    """Signup IP from ProxyFix-corrected remote_addr (never raw
    X-Forwarded-For, which a client can spoof)."""
    return request.remote_addr or ""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=30)
        g.db.execute("PRAGMA busy_timeout = 30000")
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """Create tables (if missing) and seed the admin account (if missing)."""
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.execute("PRAGMA busy_timeout = 30000")
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            referral_code TEXT UNIQUE NOT NULL,
            referred_by INTEGER REFERENCES users(id),
            is_admin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ad_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            ad_slot TEXT NOT NULL,
            viewed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS payouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            method TEXT NOT NULL,
            contact TEXT NOT NULL,
            amount_units INTEGER NOT NULL,
            ads_used INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            paid_at TEXT
        );
        CREATE TABLE IF NOT EXISTS bonuses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            units INTEGER NOT NULL,
            kind TEXT NOT NULL DEFAULT 'referral_bonus',
            milestone INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, milestone)
        );
        -- Server-side ad tokens (anti-replay): /ads/start inserts a row,
        -- /ads/complete claims it atomically. Never stored in cookies.
        CREATE TABLE IF NOT EXISTS ad_tokens (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            slot TEXT NOT NULL,
            started_at REAL NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_ad_tokens_user
            ON ad_tokens(user_id);
        -- Skipped ads: a user pressed Skip instead of watching to the end.
        CREATE TABLE IF NOT EXISTS ad_skips (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            slot TEXT NOT NULL,
            skipped_at TEXT NOT NULL
        );
        -- Founder ad revenue: money the ad network actually paid us
        -- (Monetag/Adsterra later; $0 until a real network is connected).
        -- Profit = total revenue - total paid out to users.
        CREATE TABLE IF NOT EXISTS revenue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            amount_units INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            recorded_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ad_views_user_day
            ON ad_views(user_id, viewed_at);
        CREATE INDEX IF NOT EXISTS idx_users_referred_by
            ON users(referred_by);
        CREATE INDEX IF NOT EXISTS idx_payouts_user
            ON payouts(user_id);
        CREATE INDEX IF NOT EXISTS idx_bonuses_user
            ON bonuses(user_id);
        """
    )
    # Migration (13 Dec 2026): users save their payout account (method +
    # contact) on their profile before they are eligible for payout.
    cols = {row[1] for row in db.execute("PRAGMA table_info(users)")}
    if "payout_method" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN payout_method TEXT NOT NULL DEFAULT ''")
    if "payout_contact" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN payout_contact TEXT NOT NULL DEFAULT ''")
    # Migration (13 Dec 2026): signup IP (anti-farming cap) and normalized
    # email (Gmail dots/+tags ignored for uniqueness).
    if "signup_ip" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN signup_ip TEXT NOT NULL DEFAULT ''")
    if "email_norm" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN email_norm TEXT NOT NULL DEFAULT ''")
    # Backfill + unique index: ALWAYS run, not only when the column is new.
    # A crashed/interrupted earlier migration can leave the column present
    # with rows never backfilled (DDL auto-commits even when the later
    # backfill crashes), so gate the repair on the rows, not the column.
    for row in db.execute(
        "SELECT id, email FROM users WHERE email_norm = '' OR email_norm IS NULL"
    ).fetchall():
        db.execute(
            "UPDATE users SET email_norm = ? WHERE id = ?",
            (normalize_email(row[1]), row[0]),
        )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_norm "
        "ON users(email_norm)"
    )
    row = db.execute(
        "SELECT id FROM users WHERE username = ?", (ADMIN_USER,)
    ).fetchone()
    if row is None:
        code = new_referral_code(db)
        db.execute(
            """INSERT OR IGNORE INTO users (username, email, email_norm, password_hash,
                                  referral_code, referred_by, is_admin,
                                  created_at)
               VALUES (?, ?, ?, ?, ?, NULL, 1, ?)""",
            (
                ADMIN_USER,
                "admin@adearn.local",
                normalize_email("admin@adearn.local"),
                generate_password_hash(ADMIN_PASS),
                code,
                utcnow_iso(),
            ),
        )
    db.commit()
    db.close()


def new_referral_code(db):
    for _ in range(20):
        code = secrets.token_hex(4).upper()  # 8-char code, e.g. A1B2C3D4
        exists = db.execute(
            "SELECT 1 FROM users WHERE referral_code = ?", (code,)
        ).fetchone()
        if not exists:
            return code
    raise RuntimeError("Could not generate a unique referral code")


def utcnow_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_utc():
    return datetime.now(timezone.utc).date().isoformat()


# ---------------------------------------------------------------- earnings
# Balances derive from watched-ad counts + invite bonuses, in integer units
# (1 unit = $0.0001). No points system.
def ads_watched(user_id):
    row = get_db().execute(
        "SELECT COUNT(*) AS c FROM ad_views WHERE user_id = ?", (user_id,)
    ).fetchone()
    return int(row["c"])


def ads_spent(user_id):
    # Pending + paid payouts reserve/spend ads. Rejected ones refund.
    row = get_db().execute(
        """SELECT COALESCE(SUM(ads_used), 0) AS s FROM payouts
           WHERE user_id = ? AND status != 'rejected'""",
        (user_id,),
    ).fetchone()
    return int(row["s"])


def ads_available(user_id):
    return ads_watched(user_id) - ads_spent(user_id)


def bonus_earned(user_id):
    row = get_db().execute(
        "SELECT COALESCE(SUM(units), 0) AS s FROM bonuses WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    return int(row["s"])


def bonus_spent(user_id):
    # Each payout spends its full amount; the part above ads_used x 15 units
    # is the bonus part it consumed. Rejected payouts refund.
    row = get_db().execute(
        """SELECT COALESCE(SUM(amount_units - ads_used * ?), 0) AS s
           FROM payouts WHERE user_id = ? AND status != 'rejected'""",
        (UNITS_PER_AD, user_id),
    ).fetchone()
    return int(row["s"])


def bonus_available(user_id):
    return bonus_earned(user_id) - bonus_spent(user_id)


def balance_units(user_id):
    """Dollar balance in units (1 unit = $0.0001): ads + invite bonuses."""
    return ads_available(user_id) * UNITS_PER_AD + bonus_available(user_id)


def balance_usd(user_id):
    return balance_units(user_id) / 10000.0


def usd_str(units):
    """Balance display: full precision, trailing zeros trimmed, at
    least 2 decimals — so every ad's earning is visible instead of
    rounding to $0.00 ($0.00, $0.0015, $0.003, $1.50, $5.00)."""
    s = f"{units / 10000:.4f}".rstrip("0")
    whole, _, frac = s.partition(".")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"${whole}.{frac}"


@app.template_filter("usd")
def usd_filter(units):
    return usd_str(units)


def referral_count(user_id):
    """ACTIVE referrals only: a referred friend counts once they have
    watched at least 1 video ad. Bare signups do not count (anti-farming)."""
    row = get_db().execute(
        """SELECT COUNT(*) AS c FROM users u
           WHERE u.referred_by = ?
             AND EXISTS (SELECT 1 FROM ad_views a WHERE a.user_id = u.id)""",
        (user_id,),
    ).fetchone()
    return int(row["c"])


def referral_friends(user_id):
    """All referred friends, with an 'active' flag (watched >= 1 ad)."""
    return get_db().execute(
        """SELECT u.username, u.created_at,
                  EXISTS (SELECT 1 FROM ad_views a WHERE a.user_id = u.id)
                    AS active
           FROM users u WHERE u.referred_by = ? ORDER BY u.created_at DESC""",
        (user_id,),
    ).fetchall()


def ad_views_today(user_id):
    row = get_db().execute(
        """SELECT COUNT(*) AS c FROM ad_views
           WHERE user_id = ? AND substr(viewed_at, 1, 10) = ?""",
        (user_id, today_utc()),
    ).fetchone()
    return int(row["c"])


def total_ad_views():
    row = get_db().execute("SELECT COUNT(*) AS c FROM ad_views").fetchone()
    return int(row["c"])


def mask_contact(contact):
    """Mask a payout contact for the analytics page: first 3 + **** + last 2
    (emails: first 2 + ****@domain). The full contact stays on /admin."""
    contact = (contact or "").strip()
    if "@" in contact:
        local, domain = contact.split("@", 1)
        return f"{local[:2]}****@{domain}"
    if len(contact) > 5:
        return f"{contact[:3]}****{contact[-2:]}"
    return "****"


# ---------------------------------------------------------------- auth helpers
def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return get_db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return redirect(url_for("login"))
        if not user["is_admin"]:
            return "Forbidden — admin only.", 403
        return fn(*args, **kwargs)

    return wrapper


# ---------------------------------------------------------------- payout methods
MOBILE_PK_RE = re.compile(r"^03\d{9}$")          # Pakistan 03XX-XXXXXXX
MOBILE_IN_RE = re.compile(r"^[6-9]\d{9}$")       # India 10 digits, starts 6-9
MOBILE_BD_RE = re.compile(r"^01\d{9}$")          # Bangladesh 01XXXXXXXXX
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
UPI_RE = re.compile(r"^[a-zA-Z0-9._-]{2,}@[a-zA-Z]{2,}$")
BANK_ACCT_RE = re.compile(r"^\d{9,18}$")
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")

# method -> (display name, country group, kind)
# kind: mobile_pk | mobile_in | mobile_bd | upi | bank | email
PAYOUT_METHODS = {
    "jazzcash": ("JazzCash", "Pakistan", "mobile_pk"),
    "easypaisa": ("Easypaisa", "Pakistan", "mobile_pk"),
    "upi": ("UPI", "India", "upi"),
    "paytm": ("Paytm", "India", "mobile_in"),
    "bank": ("Bank Transfer", "India", "bank"),
    "bkash": ("bKash", "Bangladesh", "mobile_bd"),
    "paypal": ("PayPal", "International", "email"),
    "payoneer": ("Payoneer", "International", "email"),
}
METHOD_ORDER = [
    "jazzcash", "easypaisa",      # Pakistan first
    "upi", "paytm", "bank",       # India
    "bkash",                      # Bangladesh
    "paypal", "payoneer",         # International
]
METHOD_GROUPS = ["Pakistan", "India", "Bangladesh", "International"]


def normalise_digits(raw):
    return re.sub(r"\D", "", raw or "")


def validate_payout_contact(method, contact_raw, contact2_raw=""):
    """Return (contact_to_store, error_key or None) for a payout method."""
    kind = PAYOUT_METHODS[method][2]
    if kind == "mobile_pk":
        mobile = normalise_digits(contact_raw)
        if not MOBILE_PK_RE.fullmatch(mobile):
            return None, "err_mobile_pk"
        return mobile, None
    if kind == "mobile_in":
        mobile = normalise_digits(contact_raw)
        if not MOBILE_IN_RE.fullmatch(mobile):
            return None, "err_mobile_in"
        return mobile, None
    if kind == "mobile_bd":
        mobile = normalise_digits(contact_raw)
        if not MOBILE_BD_RE.fullmatch(mobile):
            return None, "err_mobile_bd"
        return mobile, None
    if kind == "upi":
        upi = (contact_raw or "").strip().lower()
        if not UPI_RE.fullmatch(upi):
            return None, "err_upi"
        return upi, None
    if kind == "bank":
        acct = normalise_digits(contact_raw)
        if not BANK_ACCT_RE.fullmatch(acct):
            return None, "err_bank_acct"
        ifsc = (contact2_raw or "").strip().upper()
        if not IFSC_RE.fullmatch(ifsc):
            return None, "err_bank_ifsc"
        return f"{acct} / IFSC: {ifsc}", None
    # email (PayPal / Payoneer)
    email = (contact_raw or "").strip().lower()
    if not EMAIL_RE.fullmatch(email):
        return None, "err_email"
    return email, None


# ---------------------------------------------------------------- pages
@app.route("/")
def index():
    user = current_user()
    ctx = {
        "user": user,
        "min_payout_units": MIN_PAYOUT_UNITS,
        "rs_per_usd": RS_PER_USD,
        "methods": [(m, PAYOUT_METHODS[m][0]) for m in METHOD_ORDER],
    }
    if user:
        ctx.update(
            {
                "balance_units": balance_units(user["id"]),
                "ads_watched": ads_watched(user["id"]),
                "ref_count": referral_count(user["id"]),
                "bonus_units": bonus_available(user["id"]),
            }
        )
    return render_template("index.html", **ctx)


@app.route("/register", methods=["GET", "POST"])
def register():
    error = None
    ref_prefill = request.args.get("ref", "") or ""
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        ref_code = (request.form.get("ref_code") or "").strip().upper()
        email_norm = normalize_email(email)
        db = get_db()
        if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", username):
            error = translate("err_username")
        elif not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            error = translate("err_email_invalid")
        elif len(password) < 6:
            error = translate("err_password_short")
        elif db.execute(
            "SELECT 1 FROM users WHERE username = ?", (username,)
        ).fetchone():
            error = translate("err_username_taken")
        elif db.execute(
            "SELECT 1 FROM users WHERE email_norm = ?", (email_norm,)
        ).fetchone():
            error = translate("err_email_taken")
        else:
            # Anti-farming: at most 10 accounts per IP per 24 hours.
            ip = client_ip()
            cutoff = (
                datetime.now(timezone.utc) - timedelta(days=1)
            ).isoformat(timespec="seconds")
            ip_count = db.execute(
                """SELECT COUNT(*) AS c FROM users
                   WHERE signup_ip = ? AND created_at >= ?""",
                (ip, cutoff),
            ).fetchone()["c"]
            if ip_count >= 10:
                error = translate("err_ip_limit")
            referred_by = None
            if error is None and ref_code:
                ref_user = db.execute(
                    "SELECT id FROM users WHERE referral_code = ?",
                    (ref_code,),
                ).fetchone()
                if ref_user:
                    referred_by = ref_user["id"]
                else:
                    error = translate("err_ref_code")
            if error is None:
                code = new_referral_code(db)
                cur = db.execute(
                    """INSERT INTO users (username, email, email_norm,
                                          signup_ip, password_hash,
                                          referral_code, referred_by, is_admin,
                                          created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                    (
                        username,
                        email,
                        email_norm,
                        ip,
                        generate_password_hash(password),
                        code,
                        referred_by,
                        utcnow_iso(),
                    ),
                )
                # NOTE: no referral bonus here. The bonus is credited when a
                # referred friend watches their FIRST ad (see ads_complete) —
                # only active referrals count, so throwaway signups earn
                # nothing. Email verification is the next step (see README).
                db.commit()
                session["user_id"] = cur.lastrowid
                session["show_payout_rules"] = True
                return redirect(url_for("ads"))
    return render_template(
        "register.html", error=error, ref_prefill=ref_prefill, user=current_user()
    )


_LOGIN_FAILS = {}


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        ident_key = (request.form.get("username") or "").strip().lower()
        fail_key = (client_ip(), ident_key)
        now = time.time()
        fails = [t for t in _LOGIN_FAILS.get(fail_key, []) if now - t < 600]
        if len(fails) >= 10:
            return render_template(
                "login.html", error=translate("err_login"), user=current_user()
            ), 429
        _LOGIN_FAILS[fail_key] = fails
        ident = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        db = get_db()
        user = db.execute(
            """SELECT * FROM users
               WHERE username = ? OR email = ? OR email_norm = ?""",
            (ident, ident.lower(), normalize_email(ident)),
        ).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            return redirect(url_for("admin") if user["is_admin"] else url_for("ads"))
        _LOGIN_FAILS.setdefault(fail_key, []).append(time.time())
        error = translate("err_login")
    return render_template("login.html", error=error, user=current_user())


@app.route("/logout", methods=["POST"])
def logout():
    lang = session.get("lang")
    session.clear()
    if lang in LANGUAGES:
        session["lang"] = lang
    return redirect(url_for("index"))


@app.route("/about")
def about():
    return render_template("about.html", user=current_user())


@app.route("/terms")
def terms():
    return render_template("terms.html", user=current_user())


@app.route("/privacy")
def privacy():
    return render_template("privacy.html", user=current_user())


@app.route("/settings")
@login_required
def settings():
    user = current_user()
    return render_template(
        "settings.html",
        user=user,
        lang_name=LANGUAGES[get_lang()]["name"],
        ref_count=referral_count(user["id"]),
        ads_watched=ads_watched(user["id"]),
    )


@app.route("/favicon.ico")
def favicon():
    return send_file(
        os.path.join(BASE_DIR, "static", "img", "favicon.png"),
        mimetype="image/png",
    )


@app.route("/sw.js")
def monetag_service_worker():
    # Monetag site verification + Multitag service worker: the file Monetag
    # issued for this site must be served unchanged at the site root.
    # (Never edit sw.js; it belongs to the Monetag publisher account.)
    return send_file(
        os.path.join(BASE_DIR, "sw.js"),
        mimetype="application/javascript",
    )


@app.route("/language")
@login_required
def language():
    # ?lang=xx sets the language (before_request) and redirects back.
    if request.args.get("lang") in LANGUAGES:
        nxt = request.args.get("next") or url_for("settings")
        if not nxt.startswith("/") or nxt.startswith("//") or nxt.startswith("/\\"):
            nxt = url_for("settings")
        return redirect(nxt)
    return render_template("language.html", user=current_user())


# ---------------------------------------------------------------- watch ads
# Real ad slots — HilltopAds MultiTag Banner 300x250 + A-Ads banner
# 300x250, one separate unit of each per card (created 14 Dec 2026;
# Adsterra removed — no fill, terms bar incentivized traffic).
# HilltopAds note: mobile = banner only, desktop = banner + pops
# (Sir approved 14 Dec 2026). Slot ids stay "demo-N" (stored in
# ad_tokens/ad_views history).
AD_SLOTS = [
    {"slot": "demo-1", "color": "#1565c0", "aads": "2465518",
     "hilltop": "//puzzled-society.com/bYX.V/sld/G-lf0/Y/W/cd/lg0mYNW_ctt3Uel0u/ZGDHcy/KcVJ/w7nWDbUX5fN_jQc/x_Nnjc8F0eMVvYqH4dM7SM"},
    {"slot": "demo-2", "color": "#00897b", "aads": "2465520",
     "hilltop": "//puzzled-society.com/bYX.V/sld/G-lf0/Y/W/cd/kZc9Qk0U/ZGDHcy/KcVJ/w7nWDbUX5fN_jQc/x_Nnjc8F0eMVvYqH4dM7SM"},
    {"slot": "demo-3", "color": "#6a1b9a", "aads": "2465521",
     "hilltop": "//puzzled-society.com/bYX.V/sld/G-lf0/Y/W/cd/TeemV9BuSZeUMlQkUPlTYck3VMVjwgH5JNlDPUDt/NjzBccyFOIDeky0SOJQL"},
]


@app.route("/ads")
@login_required
def ads():
    # Login-gated (Sir, 14 Dec 2026): no ads before login.
    user = current_user()
    show_payout_rules = session.pop("show_payout_rules", False)
    return render_template(
        "ads.html",
        user=user,
        logged_in=True,
        demo_ads=AD_SLOTS,
        watch_seconds=AD_WATCH_SECONDS,
        daily_limit=DAILY_AD_LIMIT,
        views_today=ad_views_today(user["id"]),
        ads_watched=ads_watched(user["id"]),
        ads_available=ads_available(user["id"]),
        balance_units=balance_units(user["id"]),
        rs_per_usd=RS_PER_USD,
        show_payout_rules=show_payout_rules,
    )


@app.route("/ads/start", methods=["POST"])
@login_required
def ads_start():
    user = current_user()
    data = request.get_json(silent=True) or {}
    slot = data.get("slot", "")
    if slot not in {a["slot"] for a in AD_SLOTS}:
        return jsonify({"ok": False, "error": translate("err_ad_slot")}), 400
    if ad_views_today(user["id"]) >= DAILY_AD_LIMIT:
        return jsonify(
            {
                "ok": False,
                "error": translate("err_ad_limit"),
            }
        ), 429
    db = get_db()
    # One ad at a time: a still-running token blocks a parallel start,
    # so the three cards cannot be farmed in a single 10-second window.
    running = db.execute(
        """SELECT 1 FROM ad_tokens
           WHERE user_id = ? AND used = 0 AND started_at > ?""",
        (user["id"], time.time() - AD_WATCH_SECONDS),
    ).fetchone()
    if running:
        return jsonify({"ok": False, "error": translate("err_ad_busy")}), 429
    # Starting a new ad voids any older unclaimed token (no banking).
    db.execute(
        "UPDATE ad_tokens SET used = 1 WHERE user_id = ? AND used = 0",
        (user["id"],),
    )
    # Server-side token: stored in the ad_tokens table, never in a cookie,
    # so an old token cannot be replayed (see /ads/complete).
    token = secrets.token_urlsafe(32)
    db = get_db()
    db.execute(
        "DELETE FROM ad_tokens WHERE started_at < ?", (time.time() - 3600,)
    )
    db.execute(
        """INSERT INTO ad_tokens (token, user_id, slot, started_at, used)
           VALUES (?, ?, ?, ?, 0)""",
        (token, user["id"], slot, time.time()),
    )
    db.commit()
    return jsonify({"ok": True, "token": token, "watch_seconds": AD_WATCH_SECONDS})


@app.route("/ads/complete", methods=["POST"])
@login_required
def ads_complete():
    user = current_user()
    data = request.get_json(silent=True) or {}
    token = data.get("token", "")
    db = get_db()
    # One atomic transaction: claim the token, re-check the daily cap and
    # credit the view. A replayed or cross-user token fails here.
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute(
            "SELECT * FROM ad_tokens WHERE token = ?", (token,)
        ).fetchone()
        if not row or row["user_id"] != user["id"]:
            db.execute("ROLLBACK")
            return jsonify({"ok": False, "error": translate("err_ad_session")}), 400
        if row["used"]:
            db.execute("ROLLBACK")
            return jsonify({"ok": False, "error": translate("err_ad_used")}), 400
        if row["slot"] not in {a["slot"] for a in AD_SLOTS}:
            db.execute("ROLLBACK")
            return jsonify({"ok": False, "error": translate("err_ad_slot")}), 400
        elapsed = time.time() - float(row["started_at"])
        if elapsed < AD_WATCH_SECONDS:
            db.execute("ROLLBACK")
            return jsonify(
                {
                    "ok": False,
                    "error": translate(
                        "err_ad_time", n=AD_WATCH_SECONDS, m=int(elapsed)
                    ),
                }
            ), 400
        if ad_views_today(user["id"]) >= DAILY_AD_LIMIT:
            db.execute("ROLLBACK")
            return jsonify({"ok": False, "error": translate("err_ad_limit")}), 429
        claimed = db.execute(
            """UPDATE ad_tokens SET used = 1, completed_at = ?
               WHERE token = ? AND used = 0""",
            (utcnow_iso(), token),
        )
        if claimed.rowcount != 1:
            db.execute("ROLLBACK")
            return jsonify({"ok": False, "error": translate("err_ad_used")}), 400
        db.execute(
            """INSERT INTO ad_views (user_id, ad_slot, viewed_at)
               VALUES (?, ?, ?)""",
            (user["id"], row["slot"], utcnow_iso()),
        )
        # Referral bonus: credited when a referred friend watches their
        # FIRST ad (active referral). $1.00 at every 5th active referral
        # (5th, 10th, 15th, ...). 25 active referrals = $5.00 total bonus.
        first_ad = (
            db.execute(
                "SELECT COUNT(*) AS c FROM ad_views WHERE user_id = ?",
                (user["id"],),
            ).fetchone()["c"]
            == 1
        )
        if first_ad and user["referred_by"]:
            count = referral_count(user["referred_by"])
            if count % REFERRAL_BONUS_EVERY == 0:
                db.execute(
                    """INSERT OR IGNORE INTO bonuses
                       (user_id, units, kind, milestone, created_at)
                       VALUES (?, ?, 'referral_bonus', ?, ?)""",
                    (
                        user["referred_by"],
                        REFERRAL_BONUS_UNITS,
                        count,
                        utcnow_iso(),
                    ),
                )
        db.execute("COMMIT")
    except Exception:
        try:
            db.execute("ROLLBACK")
        except Exception:
            pass
        raise
    return jsonify(
        {
            "ok": True,
            "ads_watched": ads_watched(user["id"]),
            "ads_available": ads_available(user["id"]),
            "balance_units": balance_units(user["id"]),
            "views_today": ad_views_today(user["id"]),
        }
    )


@app.route("/ads/skip", methods=["POST"])
@login_required
def ads_skip():
    user = current_user()
    data = request.get_json(silent=True) or {}
    slot = data.get("slot", "")
    if slot not in {a["slot"] for a in AD_SLOTS}:
        return jsonify({"ok": False, "error": translate("err_ad_slot")}), 400
    db = get_db()
    db.execute(
        "INSERT INTO ad_skips (user_id, slot, skipped_at) VALUES (?, ?, ?)",
        (user["id"], slot, utcnow_iso()),
    )
    # Skipping voids the running token — it can no longer be claimed.
    db.execute(
        "UPDATE ad_tokens SET used = 1 WHERE user_id = ? AND slot = ? AND used = 0",
        (user["id"], slot),
    )
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- referrals
@app.route("/referrals")
@login_required
def referrals():
    user = current_user()
    link = url_for("register", ref=user["referral_code"], _external=True)
    friends = referral_friends(user["id"])
    # count = ACTIVE referrals only (friend watched >= 1 ad). Bonus progress
    # and milestones use the same active count (see ads_complete).
    count = referral_count(user["id"])
    # Bonus progress: every 5 invites = $1.00. Next bonus at the next
    # multiple of 5 (5, 10, 15, ...). 25 invites = $5.00 total bonus.
    next_milestone = ((count // REFERRAL_BONUS_EVERY) + 1) * REFERRAL_BONUS_EVERY
    return render_template(
        "referrals.html",
        user=user,
        referral_link=link,
        referral_code=user["referral_code"],
        count=count,
        required=REFERRAL_BONUS_EVERY,
        friends=friends,
        bonus_units=bonus_available(user["id"]),
        bonus_earned_units=bonus_earned(user["id"]),
        next_milestone=next_milestone,
        progress_in_five=count % REFERRAL_BONUS_EVERY,
    )


# ---------------------------------------------------------------- wallet
@app.route("/wallet", methods=["GET", "POST"])
@login_required
def wallet():
    user = current_user()
    db = get_db()
    message = None
    error = None
    avail = ads_available(user["id"])
    bal_units = balance_units(user["id"])
    ref_count = referral_count(user["id"])
    watched = ads_watched(user["id"])
    # PAYOUT RULE (final): ALL THREE must be true —
    # balance >= $5.00, at least 1 video ad watched, at least 1 referral.
    has_balance = bal_units >= MIN_PAYOUT_UNITS
    has_ads = watched >= 1
    has_refs = ref_count >= 1
    can_request = has_balance and has_ads and has_refs
    missing = []
    if not has_balance:
        missing.append(translate("req_balance"))
    if not has_ads:
        missing.append(translate("req_videos"))
    if not has_refs:
        missing.append(translate("req_invites"))

    saved_method = user["payout_method"] if "payout_method" in user.keys() else ""
    saved_contact = user["payout_contact"] if "payout_contact" in user.keys() else ""
    saved_contact2 = ""
    if saved_method == "bank" and " / IFSC: " in saved_contact:
        saved_contact, saved_contact2 = saved_contact.split(" / IFSC: ", 1)

    if request.method == "POST":
        action = (request.form.get("action") or "request").strip()
        method = (request.form.get("method") or "").strip()
        contact_raw = (request.form.get("contact") or "").strip()
        contact2_raw = (request.form.get("contact2") or "").strip()
        contact = None
        if method not in PAYOUT_METHODS:
            error = translate("err_method")
        else:
            contact, err_key = validate_payout_contact(
                method, contact_raw, contact2_raw
            )
            if err_key:
                error = translate(err_key)
        if error is None and action == "save":
            # Save the payout account only — no eligibility needed, so the
            # user can set up JazzCash / Easypaisa / PayPal etc. in advance.
            db.execute(
                "UPDATE users SET payout_method = ?, payout_contact = ? WHERE id = ?",
                (method, contact, user["id"]),
            )
            db.commit()
            saved_method, saved_contact = method, contact
            saved_contact2 = contact2_raw if method == "bank" else ""
            message = translate("payout_account_saved")
        if error is None and action != "save":
            # Atomic payout: BEGIN IMMEDIATE, then re-check balance and all
            # three conditions INSIDE the transaction before inserting, so
            # two simultaneous submits cannot create two full-balance
            # payouts (double-spend).
            db.execute("BEGIN IMMEDIATE")
            try:
                fresh_bal = balance_units(user["id"])
                fresh_avail = ads_available(user["id"])
                fresh_watched = ads_watched(user["id"])
                fresh_refs = referral_count(user["id"])
                if fresh_bal < MIN_PAYOUT_UNITS:
                    tx_error = translate("err_balance", bal=usd_str(fresh_bal))
                elif fresh_watched < 1:
                    tx_error = translate("err_no_ads")
                elif fresh_refs < 1:
                    tx_error = translate("err_no_invites")
                else:
                    tx_error = None
                if tx_error is not None:
                    db.execute("ROLLBACK")
                    error = tx_error
                else:
                    # Pay out the full available balance.
                    db.execute(
                        """INSERT INTO payouts (user_id, method, contact, amount_units,
                                                ads_used, status, created_at)
                           VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
                        (
                            user["id"],
                            method,
                            contact,
                            fresh_bal,
                            fresh_avail,
                            utcnow_iso(),
                        ),
                    )
                    # Remember this payout account on the profile too.
                    db.execute(
                        "UPDATE users SET payout_method = ?, payout_contact = ? WHERE id = ?",
                        (method, contact, user["id"]),
                    )
                    db.execute("COMMIT")
                    method_name = PAYOUT_METHODS[method][0]
                    if PAYOUT_METHODS[method][2] in ("mobile_pk", "mobile_bd"):
                        where = (
                            f"via {method_name} ({contact}) — "
                            f"Rs. {fresh_bal / 10000 * RS_PER_USD:,.0f} approx"
                        )
                    else:
                        where = f"via {method_name} ({contact})"
                    message = (
                        f"{translate('payout_sent')} — {usd_str(fresh_bal)} {where}."
                    )
                    avail = ads_available(user["id"])
                    bal_units = balance_units(user["id"])
                    watched = ads_watched(user["id"])
                    ref_count = referral_count(user["id"])
                    has_balance = bal_units >= MIN_PAYOUT_UNITS
                    has_ads = watched >= 1
                    has_refs = ref_count >= 1
                    can_request = False
                    missing = []
                    if not has_balance:
                        missing.append(translate("req_balance"))
                    if not has_ads:
                        missing.append(translate("req_videos"))
                    if not has_refs:
                        missing.append(translate("req_invites"))
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

    requests = db.execute(
        """SELECT * FROM payouts WHERE user_id = ? ORDER BY created_at DESC""",
        (user["id"],),
    ).fetchall()
    return render_template(
        "wallet.html",
        user=user,
        ads_available=avail,
        ads_watched=watched,
        balance_units=bal_units,
        rs_per_usd=RS_PER_USD,
        min_payout_units=MIN_PAYOUT_UNITS,
        ref_count=ref_count,
        can_request=can_request,
        has_balance=has_balance,
        has_ads=has_ads,
        has_refs=has_refs,
        missing=missing,
        requests=requests,
        message=message,
        error=error,
        methods=[(m, PAYOUT_METHODS[m]) for m in METHOD_ORDER],
        method_groups=METHOD_GROUPS,
        saved_method=saved_method,
        saved_contact=saved_contact,
        saved_contact2=saved_contact2,
    )


# ---------------------------------------------------------------- admin
@app.route("/admin")
@admin_required
def admin():
    db = get_db()
    users = db.execute(
        """SELECT u.*,
                  (SELECT COUNT(*) FROM users r WHERE r.referred_by = u.id) AS ref_count,
                  (SELECT COUNT(*) FROM ad_views a WHERE a.user_id = u.id) AS ads_watched,
                  (SELECT COALESCE(SUM(ads_used), 0) FROM payouts p
                    WHERE p.user_id = u.id AND p.status != 'rejected') AS ads_spent,
                  (SELECT COALESCE(SUM(units), 0) FROM bonuses b
                    WHERE b.user_id = u.id) AS bonus_earned,
                  (SELECT COALESCE(SUM(amount_units - ads_used * ?), 0) FROM payouts p2
                    WHERE p2.user_id = u.id AND p2.status != 'rejected') AS bonus_spent
           FROM users u ORDER BY u.created_at DESC""",
        (UNITS_PER_AD,),
    ).fetchall()
    users = [
        dict(
            u,
            balance_units=(
                (u["ads_watched"] - u["ads_spent"]) * UNITS_PER_AD
                + (u["bonus_earned"] - u["bonus_spent"])
            ),
        )
        for u in users
    ]
    payouts = db.execute(
        """SELECT p.*, u.username FROM payouts p
           JOIN users u ON u.id = p.user_id ORDER BY p.created_at DESC"""
    ).fetchall()
    total_views = total_ad_views()
    total_bonus = db.execute(
        "SELECT COALESCE(SUM(units), 0) AS s FROM bonuses"
    ).fetchone()["s"]
    stats = {
        "total_users": db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"],
        "total_ad_views": total_views,
        "total_earned_units": total_views * UNITS_PER_AD + total_bonus,
        "total_bonus_units": total_bonus,
        "total_paid_units": db.execute(
            "SELECT COALESCE(SUM(amount_units), 0) AS s FROM payouts WHERE status = 'paid'"
        ).fetchone()["s"],
        "pending_count": db.execute(
            "SELECT COUNT(*) AS c FROM payouts WHERE status = 'pending'"
        ).fetchone()["c"],
        "total_referrals": db.execute(
            "SELECT COUNT(*) AS c FROM users WHERE referred_by IS NOT NULL"
        ).fetchone()["c"],
    }
    return render_template(
        "admin.html",
        user=current_user(),
        users=users,
        payouts=payouts,
        stats=stats,
        rs_per_usd=RS_PER_USD,
        methods=PAYOUT_METHODS,
    )


@app.route("/admin/payout/<int:payout_id>/<action>", methods=["POST"])
@admin_required
def admin_payout_action(payout_id, action):
    if action not in ("paid", "rejected"):
        return "Ghalat action.", 400
    db = get_db()
    row = db.execute("SELECT * FROM payouts WHERE id = ?", (payout_id,)).fetchone()
    if not row:
        return "Payout request nahi mili.", 404
    if row["status"] != "pending":
        return redirect(url_for("admin"))
    paid_at = utcnow_iso() if action == "paid" else None
    db.execute(
        "UPDATE payouts SET status = ?, paid_at = ? WHERE id = ?",
        (action, paid_at, payout_id),
    )
    db.commit()
    nxt = request.form.get("next") or ""
    if nxt.startswith("/"):
        return redirect(nxt)
    return redirect(url_for("admin"))


@app.route("/admin/analytics")
@admin_required
def admin_analytics():
    """Founder analytics, one page: ads watched vs skipped, money in
    (ad-network revenue, entered by hand until a real network is live),
    money out (payouts paid), profit, and pending payouts to send."""
    db = get_db()
    today = today_utc()
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    total_views = total_ad_views()
    total_skips = db.execute("SELECT COUNT(*) AS c FROM ad_skips").fetchone()["c"]
    total = total_views + total_skips
    skip_rate = round(100 * total_skips / total, 1) if total else 0.0
    total_paid = db.execute(
        "SELECT COALESCE(SUM(amount_units), 0) AS s FROM payouts WHERE status = 'paid'"
    ).fetchone()["s"]
    pending = db.execute(
        "SELECT COALESCE(SUM(amount_units), 0) AS s, COUNT(*) AS c "
        "FROM payouts WHERE status = 'pending'"
    ).fetchone()
    revenue_total = db.execute(
        "SELECT COALESCE(SUM(amount_units), 0) AS s FROM revenue"
    ).fetchone()["s"]
    # Total user balances = money the site owes users (liability).
    users = db.execute(
        """SELECT u.id, u.username,
                  (SELECT COUNT(*) FROM ad_views a WHERE a.user_id = u.id) AS ads_watched,
                  (SELECT COUNT(*) FROM ad_skips s WHERE s.user_id = u.id) AS skips,
                  (SELECT COALESCE(SUM(ads_used), 0) FROM payouts p
                    WHERE p.user_id = u.id AND p.status != 'rejected') AS ads_spent,
                  (SELECT COALESCE(SUM(units), 0) FROM bonuses b
                    WHERE b.user_id = u.id) AS bonus_earned,
                  (SELECT COALESCE(SUM(amount_units - ads_used * ?), 0) FROM payouts p2
                    WHERE p2.user_id = u.id AND p2.status != 'rejected') AS bonus_spent
           FROM users u""",
        (UNITS_PER_AD,),
    ).fetchall()
    users = [
        dict(
            u,
            balance_units=(
                (u["ads_watched"] - u["ads_spent"]) * UNITS_PER_AD
                + (u["bonus_earned"] - u["bonus_spent"])
            ),
        )
        for u in users
    ]
    liability = sum(u["balance_units"] for u in users)
    top_users = sorted(users, key=lambda u: u["ads_watched"], reverse=True)[:10]
    # Last 7 days: views, skips, signups per day.
    days = [
        (datetime.now(timezone.utc) - timedelta(days=i)).date().isoformat()
        for i in range(6, -1, -1)
    ]
    daily = []
    for d in days:
        views = db.execute(
            "SELECT COUNT(*) AS c FROM ad_views WHERE substr(viewed_at, 1, 10) = ?",
            (d,),
        ).fetchone()["c"]
        skips = db.execute(
            "SELECT COUNT(*) AS c FROM ad_skips WHERE substr(skipped_at, 1, 10) = ?",
            (d,),
        ).fetchone()["c"]
        signups = db.execute(
            "SELECT COUNT(*) AS c FROM users WHERE substr(created_at, 1, 10) = ?",
            (d,),
        ).fetchone()["c"]
        daily.append({"date": d, "views": views, "skips": skips, "signups": signups})
    pending_payouts = db.execute(
        """SELECT p.*, u.username FROM payouts p
           JOIN users u ON u.id = p.user_id
           WHERE p.status = 'pending' ORDER BY p.created_at ASC"""
    ).fetchall()
    pending_payouts = [
        dict(p, contact_masked=mask_contact(p["contact"])) for p in pending_payouts
    ]
    revenue_rows = db.execute(
        "SELECT * FROM revenue ORDER BY recorded_at DESC LIMIT 10"
    ).fetchall()
    stats = {
        "total_users": len(users),
        "total_views": total_views,
        "total_skips": total_skips,
        "skip_rate": skip_rate,
        "views_today": db.execute(
            "SELECT COUNT(*) AS c FROM ad_views WHERE substr(viewed_at, 1, 10) = ?",
            (today,),
        ).fetchone()["c"],
        "skips_today": db.execute(
            "SELECT COUNT(*) AS c FROM ad_skips WHERE substr(skipped_at, 1, 10) = ?",
            (today,),
        ).fetchone()["c"],
        "signups_7d": db.execute(
            "SELECT COUNT(*) AS c FROM users WHERE substr(created_at, 1, 10) >= ?",
            (week_ago,),
        ).fetchone()["c"],
        "total_paid_units": total_paid,
        "pending_units": pending["s"],
        "pending_count": pending["c"],
        "revenue_units": revenue_total,
        "profit_units": revenue_total - total_paid,
        "liability_units": liability,
    }
    return render_template(
        "admin_analytics.html",
        user=current_user(),
        stats=stats,
        daily=daily,
        top_users=top_users,
        pending_payouts=pending_payouts,
        revenue_rows=revenue_rows,
        methods=PAYOUT_METHODS,
    )


@app.route("/admin/revenue", methods=["POST"])
@admin_required
def admin_revenue():
    """Record ad-network revenue by hand (dollars). Until a real network
    (Monetag/Adsterra) is connected, revenue is $0 and profit is negative."""
    try:
        amount = float(request.form.get("amount") or 0)
    except ValueError:
        return redirect(url_for("admin_analytics"))
    if amount <= 0:
        return redirect(url_for("admin_analytics"))
    db = get_db()
    db.execute(
        "INSERT INTO revenue (amount_units, note, recorded_at) VALUES (?, ?, ?)",
        (
            int(round(amount * 10000)),
            (request.form.get("note") or "")[:200],
            utcnow_iso(),
        ),
    )
    db.commit()
    return redirect(url_for("admin_analytics"))


@app.route("/admin/change-password", methods=["POST"])
@admin_required
def admin_change_password():
    user = current_user()
    current_pass = request.form.get("current_password") or ""
    if not check_password_hash(user["password_hash"], current_pass):
        return redirect(url_for("admin"))
    new_pass = request.form.get("new_password") or ""
    if len(new_pass) < 6:
        return redirect(url_for("admin"))
    db = get_db()
    db.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (generate_password_hash(new_pass), user["id"]),
    )
    db.commit()
    return redirect(url_for("admin"))


@app.route("/healthz")
def healthz():
    try:
        get_db().execute("SELECT 1")
        return jsonify({"ok": True})
    except Exception:
        return jsonify({"ok": False}), 500


@app.errorhandler(404)
def _not_found(e):
    return render_template("login.html", error=None, user=current_user()), 404


@app.errorhandler(500)
def _server_error(e):
    return jsonify({"ok": False, "error": "Server error"}), 500


# ---------------------------------------------------------------- run
init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    print(f"AdEarn running on 0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
