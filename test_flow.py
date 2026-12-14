"""
AdEarn full-flow test — REDESIGNED build (black/gold/red, 10 languages,
8 payout methods, referral bonus, 3-condition payout rule).

EARNINGS MODEL (internal math, NEVER shown in the UI):
  1 ad = $0.0015 = 15 units (1 unit = $0.0001).
  200 ads  = 3,000 units  = $0.30 exactly (checked via JSON/DB only —
  "$0.30" must NOT appear in any rendered page).
  3,333 ads = 49,995 units = $4.9995 (balance still < $5.00).
  3,334 ads = 50,010 units = $5.001  (first count >= $5.00).
  Referral bonus: $1.00 (10,000 units) at the 5th, 10th, 15th, ... ACTIVE
  referral (a referred friend counts only after watching at least 1 ad).
  25 active referrals = $5.00 total bonus.
  PAYOUT RULE (final): ALL THREE must be true — balance >= $5.00,
  at least 1 video ad watched, at least 1 ACTIVE referred friend.

UI RULES UNDER TEST:
  - No rate text anywhere rendered: "200 ads", "$0.30", "3334" absent;
    "$5.00" (minimum payout) present.
  - No referral-gate text ("Referrals: 0 / 5", "unlock") anywhere rendered.
  - Share buttons (Facebook/WhatsApp/X/Telegram/Instagram/Copy) on /referrals.

Runs against a throwaway DB (/tmp/test_adearn.db) via Flask's test client.
No real waiting: the 10-second ad timer is simulated by backdating the
server-side ad_tokens row (the server-side elapsed check is still
exercised).

Usage:  ./venv/bin/python test_flow.py
Exit code 0 = all checks passed.
"""
import os
import sqlite3
import subprocess
import sys
import time

os.environ["ADEARN_DB"] = "/tmp/test_adearn.db"
# The app refuses to start without these (no default secrets in the code).
os.environ["ADEARN_SECRET_KEY"] = "test-secret-key-for-tests-only"
os.environ["ADEARN_ADMIN_PASS"] = "TestAdminPass123"
os.environ["ADEARN_SECURE_COOKIES"] = "0"
ADMIN_PASS = os.environ["ADEARN_ADMIN_PASS"]
if os.path.exists("/tmp/test_adearn.db"):
    os.remove("/tmp/test_adearn.db")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as adearn  # noqa: E402

# Test client: attach the session CSRF token to every POST, like a browser.
from flask.testing import FlaskClient as _FC
_orig_post = _FC.post
def _post_with_csrf(self, *args, **kwargs):
    with self.session_transaction() as sess:
        tok = sess.get("csrf_token")
    if tok:
        headers = dict(kwargs.get("headers") or {})
        headers.setdefault("X-CSRFToken", tok)
        kwargs["headers"] = headers
    return _orig_post(self, *args, **kwargs)
_FC.post = _post_with_csrf

PASS = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  PASS  {name}" + (f" — {detail}" if detail else ""))
    else:
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))
        raise AssertionError(name)


def watch_ads(client, n, slot="demo-1"):
    """Watch n ads through the real start/complete endpoints.
    Returns the last /ads/complete JSON response."""
    last = None
    for _ in range(n):
        r = client.post("/ads/start", json={"slot": slot})
        assert r.status_code == 200, f"start failed: {r.status_code} {r.data[:200]}"
        token = r.get_json()["token"]
        # Simulate 15 seconds of watching (timer is 10s) by backdating the
        # server-side token row (the elapsed check is still exercised).
        con = db()
        con.execute(
            "UPDATE ad_tokens SET started_at = ? WHERE token = ?",
            (time.time() - 15, token),
        )
        con.commit()
        con.close()
        r = client.post("/ads/complete", json={"token": token})
        assert r.status_code == 200, f"complete failed: {r.status_code} {r.data[:200]}"
        last = r.get_json()
        assert last["ok"] is True, last
    return last


_REG_IP = [0]


def register(client, username, email, password="pass1234", ref_code="", ip=None):
    # Every test registration uses its own IP (the app caps signups at 10
    # per IP per 24h; the cap itself is tested separately in section 20).
    if ip is None:
        _REG_IP[0] += 1
        n = _REG_IP[0]
        ip = f"10.1.{n // 254 + 1}.{n % 254 + 1}"
    r = client.post(
        "/register",
        data={
            "username": username,
            "email": email,
            "password": password,
            "ref_code": ref_code,
        },
        headers={"X-Forwarded-For": ip},
        follow_redirects=False,
    )
    assert r.status_code == 302, f"register {username}: {r.status_code} {r.data[:200]}"
    return r


def login(client, ident, password="pass1234"):
    r = client.post(
        "/login",
        data={"username": ident, "password": password},
        follow_redirects=False,
    )
    assert r.status_code == 302, f"login {ident}: {r.status_code}"
    return r


def db():
    con = sqlite3.connect("/tmp/test_adearn.db")
    con.row_factory = sqlite3.Row
    return con


def user_id(username):
    con = db()
    row = con.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    con.close()
    return row["id"]


def bonus_units(username):
    con = db()
    row = con.execute(
        "SELECT COALESCE(SUM(units), 0) AS s FROM bonuses WHERE user_id=?",
        (user_id(username),),
    ).fetchone()
    con.close()
    return int(row["s"])


def balance_units(username):
    with adearn.app.app_context():
        return adearn.balance_units(user_id(username))


def assert_no_rate_text(page_name, data):
    check(f"{page_name}: no '200 ads'", b"200 ads" not in data)
    check(f"{page_name}: no '$0.30'", b"$0.30" not in data)
    check(f"{page_name}: no '3334'", b"3334" not in data)
    check(f"{page_name}: no referral-gate 'unlock'", b"unlock" not in data.lower())
    check(f"{page_name}: no gate 'Referrals: 0 / 5'", b"Referrals: 0 / 5" not in data)


def main():
    adearn.init_db()
    adearn.app.config["TESTING"] = True
    # Test flow needs >1000 ads/user in one day; the daily cap itself is
    # tested separately in §14 (monkeypatched to 3 there).
    adearn.DAILY_AD_LIMIT = 100000
    client = adearn.app.test_client()

    print("== 1. Public pages: homepage, about, terms, privacy ==")
    r = client.get("/")
    check("homepage 200", r.status_code == 200)
    assert_no_rate_text("homepage (logged out)", r.data)
    check("homepage shows $5.00 min payout", b"$5.00" in r.data)
    check("homepage lists PayPal/Payoneer", b"PayPal" in r.data and b"Payoneer" in r.data)
    check("homepage lists UPI/bKash", b"UPI" in r.data and b"bKash" in r.data)
    for page in ("/about", "/terms", "/privacy"):
        r = client.get(page)
        check(f"{page} public 200", r.status_code == 200, page)
        assert_no_rate_text(f"{page}", r.data)

    print("== 2. Login-gated pages redirect when logged out ==")
    for page in ("/ads", "/settings", "/language", "/wallet", "/referrals"):
        r = client.get(page, follow_redirects=False)
        check(f"{page} -> login", r.status_code == 302 and "/login" in r.headers["Location"], page)

    print("== 3. Register user A (alice) ==")
    register(client, "alice", "alice@test.com")
    con = db()
    alice = con.execute("SELECT * FROM users WHERE username='alice'").fetchone()
    check("alice created", alice is not None)
    ref_code = alice["referral_code"]
    check("referral code 8 chars", len(ref_code) == 8, ref_code)
    con.close()

    print("== 4. Completing an ad too fast is rejected ==")
    r = client.post("/ads/start", json={"slot": "demo-1"})
    token = r.get_json()["token"]
    r = client.post("/ads/complete", json={"token": token})
    check("fast complete -> 400", r.status_code == 400, r.get_json().get("error", ""))
    # Simulate the watch finishing without a claim, so the one-ad-at-a-time
    # guard does not block Alice's later starts (real time is compressed here).
    con = db()
    con.execute("UPDATE ad_tokens SET started_at = ? WHERE token = ?",
                (time.time() - 15, token))
    con.commit()
    con.close()

    print("== 5. Referral bonus: $0 at 10 bare signups, $1.00 at 5th ACTIVE, $2.00 at 10th ACTIVE ==")
    for i in range(1, 11):
        client.post("/logout")
        register(client, f"friend{i}", f"friend{i}@test.com", ref_code=ref_code)
    check("no bonus at 10 bare signups", bonus_units("alice") == 0, f"{bonus_units('alice')} units")
    login(client, "alice")
    r = client.get("/referrals")
    check("referrals shows Invites: 0 before friends watch ads", b"Invites: 0" in r.data)
    check("referrals lists friends as not active yet", b"no ad watched yet" in r.data)
    # Friends become ACTIVE one by one (each watches 1 ad).
    for i in range(1, 11):
        client.post("/logout")
        login(client, f"friend{i}")
        watch_ads(client, 1)
        if i == 4:
            check("no bonus at 4 active referrals", bonus_units("alice") == 0,
                  f"{bonus_units('alice')} units")
        if i == 5:
            check("bonus $1.00 (10,000 units) at 5th ACTIVE referral", bonus_units("alice") == 10000,
                  f"{bonus_units('alice')} units")
        if i == 10:
            check("second bonus at 10th ACTIVE referral (20,000 total)", bonus_units("alice") == 20000,
                  f"{bonus_units('alice')} units")
    login(client, "alice")
    r = client.get("/referrals")
    check("referrals shows Invites: 10", b"Invites: 10" in r.data)
    check("referrals shows next bonus at 15 invites", b"Next $1.00 bonus at 15 invites" in r.data)
    check("referrals shows 5 invites = $1.00", b"5 invites = $1.00" in r.data)
    check("referrals shows 25 invites = $5.00 payout", b"25 invites = $5.00 payout" in r.data)
    check("referrals shows bonus earned $2.00", b"Your bonus earned: $2.00" in r.data)

    print("== 6. Alice watches ads — exact dollar math (JSON/DB only) ==")
    last = watch_ads(client, 200)
    # 200 ads = 3,000 units + 20,000 bonus = 23,000 units ($2.30).
    check("200 ads = 3,000 ad units (23,000 total)", last["balance_units"] == 23000,
          f"{last['balance_units']} units")
    check("200 ads count in JSON", last["ads_watched"] == 200)
    r = client.get("/wallet")
    check("balance $2.30 < $5: payout not allowed", b"Balance is not enough for payout yet." in r.data)
    check("checklist shows Balance $5.00", b"Balance $5.00" in r.data)
    check("checklist shows Videos watched", b"Videos watched" in r.data)
    check("checklist shows Invites", b"Invites" in r.data)
    watch_ads(client, 1799)  # total 1,999 ads -> 49,985 units ($4.9985)
    check("1,999 ads = 49,985 units", balance_units("alice") == 49985)
    r = client.get("/wallet")
    check("balance $4.99: still not enough", b"Balance is not enough for payout yet." in r.data)
    watch_ads(client, 1)  # total 2,000 ads -> 50,000 units ($5.00 exactly)
    check("2,000 ads = 50,000 units", balance_units("alice") == 50000,
          f"{balance_units('alice')} units")
    r = client.get("/wallet")
    check("balance $5.00: Request Payout shown", b"Request Payout" in r.data)
    check("wallet shows $5.00", b"$5.00" in r.data)

    print("== 7. Payout: bad mobile + bad email rejected, Easypaisa succeeds ==")
    r = client.post(
        "/wallet",
        data={"method": "easypaisa", "contact": "12345"},
        follow_redirects=True,
    )
    check("bad mobile rejected", b"Enter a valid mobile number (03XX-XXXXXXX, 11 digits)." in r.data)
    r = client.post(
        "/wallet",
        data={"method": "paypal", "contact": "not-an-email"},
        follow_redirects=True,
    )
    check("bad email rejected", b"Enter a valid email address." in r.data)
    r = client.post(
        "/wallet",
        data={"method": "easypaisa", "contact": "03001234567"},
        follow_redirects=True,
    )
    check("payout request accepted", b"Payout request sent" in r.data)
    check("balance $0.00 after request", b"$0.00" in r.data)
    con = db()
    payout = con.execute(
        "SELECT * FROM payouts WHERE user_id=?", (user_id("alice"),)
    ).fetchone()
    check("payout pending in DB", payout is not None and payout["status"] == "pending")
    check("payout 50,000 units / 2,000 ads", payout["amount_units"] == 50000 and payout["ads_used"] == 2000,
          f"{payout['amount_units']} units, {payout['ads_used']} ads")
    check("payout contact stored", payout["contact"] == "03001234567")
    check("payout method easypaisa", payout["method"] == "easypaisa")
    payout_id = payout["id"]
    con.close()

    print("== 8. Bob: $4.9995 (3,333 ads) blocked; $5.001 (3,334) blocked, 0 referrals ==")
    client.post("/logout")
    register(client, "bob", "bob@test.com")
    watch_ads(client, 3333)
    check("3,333 ads = 49,995 units", balance_units("bob") == 49995)
    r = client.post(
        "/wallet",
        data={"method": "jazzcash", "contact": "03007654321"},
        follow_redirects=True,
    )
    check("bob blocked (balance < $5.00)", b"You need at least $5.00 for payout." in r.data)
    watch_ads(client, 1)  # total 3,334 ads -> 50,010 units
    check("3,334 ads = 50,010 units", balance_units("bob") == 50010)
    r = client.get("/wallet")
    check("bob balance displays $5.00", b"$5.00" in r.data)
    r = client.post(
        "/wallet",
        data={"method": "jazzcash", "contact": "03007654321"},
        follow_redirects=True,
    )
    check("bob blocked (0 referrals)", b"Invite at least 1 friend who signs up and watches an ad before payout." in r.data)
    con = db()
    n = con.execute(
        "SELECT COUNT(*) c FROM payouts WHERE user_id=?", (user_id("bob"),)
    ).fetchone()["c"]
    con.close()
    check("no payout row created for bob", n == 0)

    print("== 9. Eve: $5.00 from 25 ACTIVE referrals but 0 ads watched = blocked ==")
    client.post("/logout")
    register(client, "eve", "eve@test.com")
    con = db()
    eve_code = con.execute(
        "SELECT referral_code FROM users WHERE username='eve'"
    ).fetchone()["referral_code"]
    con.close()
    for i in range(1, 26):
        client.post("/logout")
        register(client, f"evefriend{i}", f"evefriend{i}@test.com", ref_code=eve_code)
    check("no bonus at 25 bare signups", bonus_units("eve") == 0,
          f"{bonus_units('eve')} units")
    # Each friend watches 1 ad -> becomes ACTIVE -> bonus accrues.
    for i in range(1, 26):
        client.post("/logout")
        login(client, f"evefriend{i}")
        watch_ads(client, 1)
    check("25 active referrals = $5.00 total bonus (50,000 units)", bonus_units("eve") == 50000,
          f"{bonus_units('eve')} units")
    check("eve balance $5.00 with 0 ads", balance_units("eve") == 50000)
    login(client, "eve")
    r = client.post(
        "/wallet",
        data={"method": "easypaisa", "contact": "03009998888"},
        follow_redirects=True,
    )
    check("eve blocked (0 ads watched)", b"Watch at least 1 video ad before payout." in r.data)
    con = db()
    n = con.execute(
        "SELECT COUNT(*) c FROM payouts WHERE user_id=?", (user_id("eve"),)
    ).fetchone()["c"]
    con.close()
    check("no payout row created for eve yet", n == 0)
    watch_ads(client, 1)  # now $5.0015, 1 ad, 25 referrals -> ALLOWED
    check("eve balance $5.0015 after 1 ad", balance_units("eve") == 50015)
    r = client.post(
        "/wallet",
        data={"method": "easypaisa", "contact": "03009998888"},
        follow_redirects=True,
    )
    check("eve payout allowed (all 3 conditions)", b"Payout request sent" in r.data)
    con = db()
    p_eve = con.execute(
        "SELECT * FROM payouts WHERE user_id=?", (user_id("eve"),)
    ).fetchone()
    check("eve payout 50,015 units / 1 ad", p_eve["amount_units"] == 50015 and p_eve["ads_used"] == 1,
          f"{p_eve['amount_units']} units, {p_eve['ads_used']} ads")
    con.close()

    print("== 10. Low balance: Carol (10 ads) cannot request payout ==")
    client.post("/logout")
    register(client, "carol", "carol@test.com")
    watch_ads(client, 10)
    r = client.post(
        "/wallet",
        data={"method": "easypaisa", "contact": "03001112222"},
        follow_redirects=True,
    )
    check("carol blocked ($0.02 < $5)", b"You need at least $5.00 for payout." in r.data)

    print("== 10b. Payout account: options visible at $0, save works, request still gated ==")
    # Carol has $0.02, 10 ads, 0 referrals — NOT eligible, but the form must show.
    r = client.get("/wallet")
    for name in (b"JazzCash", b"Easypaisa", b"PayPal", b"Payoneer", b"UPI", b"Paytm", b"Bank Transfer", b"bKash"):
        check(f"carol wallet shows {name.decode()} option", name in r.data)
    check("carol wallet shows Save Payout Account", b"Save Payout Account" in r.data)
    check("carol wallet has method radio cards", b"method-card" in r.data)
    # Save a JazzCash account with $0 balance — must succeed.
    r = client.post(
        "/wallet",
        data={"action": "save", "method": "jazzcash", "contact": "03001112222"},
        follow_redirects=True,
    )
    check("save payout account accepted", b"Payout account saved" in r.data)
    con = db()
    row = con.execute(
        "SELECT payout_method, payout_contact FROM users WHERE username='carol'"
    ).fetchone()
    check("carol payout_method saved", row["payout_method"] == "jazzcash")
    check("carol payout_contact saved", row["payout_contact"] == "03001112222")
    con.close()
    # Saved values prefill on reload.
    r = client.get("/wallet")
    check("saved jazzcash preselected", b'value="jazzcash" required checked' in r.data)
    check("saved contact prefilled", b'value="03001112222"' in r.data)
    # Save with a bad number is rejected.
    r = client.post(
        "/wallet",
        data={"action": "save", "method": "easypaisa", "contact": "123"},
        follow_redirects=True,
    )
    check("save with bad mobile rejected", b"Enter a valid mobile number (03XX-XXXXXXX, 11 digits)." in r.data)
    # Request payout still blocked at $0.02 (saving does not unlock it).
    r = client.post(
        "/wallet",
        data={"action": "request", "method": "jazzcash", "contact": "03001112222"},
        follow_redirects=True,
    )
    check("carol request still blocked ($0.02 < $5)", b"You need at least $5.00 for payout." in r.data)

    print("== 11. Isolation: Bob cannot see Alice's wallet/admin ==")
    login(client, "bob")
    r = client.get("/wallet")
    check("bob wallet has no alice mobile", b"03001234567" not in r.data)
    r = client.get("/admin")
    check("non-admin /admin -> 403", r.status_code == 403)

    print("== 12. Admin sees request and marks it Paid ==")
    client.post("/logout")
    login(client, "admin", ADMIN_PASS)
    r = client.get("/admin")
    check("admin page shows alice payout", b"03001234567" in r.data)
    check("admin page shows $5.00", b"$5.00" in r.data)
    check("admin stats: Total Users", b"Total Users" in r.data)
    check("admin stats: Total Bonus Earned", b"Total Bonus Earned" in r.data)
    r = client.post(f"/admin/payout/{payout_id}/paid", follow_redirects=True)
    check("mark paid ok", r.status_code == 200)
    con = db()
    st = con.execute(
        "SELECT status FROM payouts WHERE id=?", (payout_id,)
    ).fetchone()["status"]
    con.close()
    check("payout status = paid", st == "paid")
    client.post("/logout")
    login(client, "alice")
    r = client.get("/wallet")
    check("alice wallet shows Paid", b"Paid" in r.data)
    check("alice balance still $0.00", b"$0.00" in r.data)

    print("== 13. Reject refunds + international methods (PayPal, Payoneer) ==")
    watch_ads(client, 3334)
    check("alice re-earned 50,010 units", balance_units("alice") == 50010)
    r = client.post(
        "/wallet",
        data={"method": "paypal", "contact": "alice@paypal.com"},
        follow_redirects=True,
    )
    check("paypal payout request accepted", b"Payout request sent" in r.data)
    con = db()
    p2 = con.execute(
        "SELECT id, method, contact FROM payouts WHERE user_id=? AND status='pending'",
        (user_id("alice"),),
    ).fetchone()
    check("paypal method+email stored", p2["method"] == "paypal" and p2["contact"] == "alice@paypal.com",
          f"{p2['method']} / {p2['contact']}")
    p2_id = p2["id"]
    con.close()
    client.post("/logout")
    login(client, "admin", ADMIN_PASS)
    client.post(f"/admin/payout/{p2_id}/rejected", follow_redirects=True)
    client.post("/logout")
    login(client, "alice")
    r = client.get("/wallet")
    check("rejected payout refunded ($5.00 back)", b"$5.00" in r.data)
    check("balance back to 50,010 units", balance_units("alice") == 50010)
    r = client.post(
        "/wallet",
        data={"method": "payoneer", "contact": "bad-email"},
        follow_redirects=True,
    )
    check("payoneer bad email rejected", b"Enter a valid email address." in r.data)
    r = client.post(
        "/wallet",
        data={"method": "payoneer", "contact": "alice@payoneer.com"},
        follow_redirects=True,
    )
    check("payoneer payout request accepted", b"Payout request sent" in r.data)
    con = db()
    p3 = con.execute(
        "SELECT id, method, contact FROM payouts WHERE user_id=? AND status='pending'",
        (user_id("alice"),),
    ).fetchone()
    check("payoneer method+email stored", p3["method"] == "payoneer" and p3["contact"] == "alice@payoneer.com",
          f"{p3['method']} / {p3['contact']}")
    con.close()
    client.post("/logout")
    login(client, "admin", ADMIN_PASS)
    r = client.post(f"/admin/payout/{p3['id']}/paid", follow_redirects=True)
    check("payoneer mark paid ok", r.status_code == 200)
    con = db()
    st = con.execute(
        "SELECT status FROM payouts WHERE id=?", (p3["id"],)
    ).fetchone()["status"]
    con.close()
    check("payoneer payout status = paid", st == "paid")

    print("== 14. Daily cap is enforced (monkeypatched to 3) ==")
    old_limit = adearn.DAILY_AD_LIMIT
    adearn.DAILY_AD_LIMIT = 3
    try:
        client.post("/logout")
        register(client, "dave", "dave@test.com")
        watch_ads(client, 3)
        r = client.post("/ads/start", json={"slot": "demo-1"})
        check("4th ad same day -> 429", r.status_code == 429, r.get_json().get("error", ""))
    finally:
        adearn.DAILY_AD_LIMIT = old_limit

    print("== 15. All 8 payout methods: invalid rejected, valid accepted, reject refunds ==")
    client.post("/logout")
    register(client, "ivan", "ivan@test.com")
    con = db()
    ivan_code = con.execute(
        "SELECT referral_code FROM users WHERE username='ivan'"
    ).fetchone()["referral_code"]
    con.close()
    for i in range(1, 26):
        client.post("/logout")
        register(client, f"ivanfriend{i}", f"ivanfriend{i}@test.com", ref_code=ivan_code)
        watch_ads(client, 1)  # register auto-logs in as the friend: 1 ad = active
    login(client, "ivan")
    watch_ads(client, 1)  # $5.00 bonus + 1 ad = 50,015 units, all 3 conditions true
    check("ivan balance 50,015 units", balance_units("ivan") == 50015)
    admin_client = adearn.app.test_client()
    login(admin_client, "admin", ADMIN_PASS)
    methods = [
        # (method, bad contact, bad contact2, bad error text, good contact, good contact2, expected stored contact)
        ("jazzcash", "123", "", "Enter a valid mobile number (03XX-XXXXXXX, 11 digits).",
         "03001234567", "", "03001234567"),
        ("easypaisa", "123", "", "Enter a valid mobile number (03XX-XXXXXXX, 11 digits).",
         "03007654321", "", "03007654321"),
        ("upi", "notupi", "", "Enter a valid UPI ID (like name@bank).",
         "test@okhdfc", "", "test@okhdfc"),
        ("paytm", "123", "", "Enter a valid 10-digit mobile number.",
         "9876543210", "", "9876543210"),
        ("bank", "123", "", "Enter a valid bank account number (9\u201318 digits).",
         "123456789012", "SBIN0123456", "123456789012 / IFSC: SBIN0123456"),
        ("bkash", "123", "", "Enter a valid mobile number (01XXXXXXXXX, 11 digits).",
         "01712345678", "", "01712345678"),
        ("paypal", "not-an-email", "", "Enter a valid email address.",
         "ivan@paypal.com", "", "ivan@paypal.com"),
        ("payoneer", "not-an-email", "", "Enter a valid email address.",
         "ivan@payoneer.com", "", "ivan@payoneer.com"),
    ]
    for (m, bad, bad2, bad_err, good, good2, stored) in methods:
        r = client.post("/wallet", data={"method": m, "contact": bad, "contact2": bad2},
                        follow_redirects=True)
        check(f"{m}: invalid rejected", bad_err.encode() in r.data, m)
        if m == "bank":
            r = client.post("/wallet",
                            data={"method": "bank", "contact": "123456789012", "contact2": "BAD"},
                            follow_redirects=True)
            check("bank: bad IFSC rejected",
                  b"Enter a valid IFSC code (11 characters, like SBIN0123456)." in r.data)
        r = client.post("/wallet", data={"method": m, "contact": good, "contact2": good2},
                        follow_redirects=True)
        check(f"{m}: valid accepted", b"Payout request sent" in r.data, m)
        con = db()
        p = con.execute(
            "SELECT * FROM payouts WHERE user_id=? AND status='pending'",
            (user_id("ivan"),),
        ).fetchone()
        check(f"{m}: payout row stored", p is not None and p["method"] == m and p["contact"] == stored,
              f"{p['method'] if p else None} / {p['contact'] if p else None}")
        check(f"{m}: payout amount 50,015 units", p["amount_units"] == 50015)
        pid = p["id"]
        con.close()
        r = admin_client.post(f"/admin/payout/{pid}/rejected", follow_redirects=True)
        check(f"{m}: admin reject ok", r.status_code == 200, m)
        check(f"{m}: balance refunded to 50,015", balance_units("ivan") == 50015,
              f"{balance_units('ivan')} units")

    print("== 16. Rate is hidden in rendered pages (fresh user Frank) ==")
    client.post("/logout")
    register(client, "frank", "frank@test.com")
    for page in ("/", "/ads", "/wallet", "/referrals"):
        r = client.get(page)
        check(f"{page} 200", r.status_code == 200, page)
        assert_no_rate_text(f"frank {page}", r.data)
    r = client.get("/wallet")
    check("frank wallet shows $5.00 min payout", b"$5.00" in r.data)
    check("frank wallet checklist present", b"Payout Requirements" in r.data)
    r = client.get("/referrals")
    check("frank referrals shows $5.00 (25 invites)", b"$5.00" in r.data)
    check("frank referrals: share Facebook", b"facebook.com/sharer/sharer.php" in r.data)
    check("frank referrals: share WhatsApp", b"wa.me/" in r.data)
    check("frank referrals: share X", b"twitter.com/intent/tweet" in r.data)
    check("frank referrals: share Telegram", b"t.me/share/url" in r.data)
    check("frank referrals: share Instagram", b"Instagram" in r.data)
    check("frank referrals: Copy Link", b"Copy Link" in r.data)
    r = client.get("/settings")
    check("frank settings 200", r.status_code == 200)
    r = client.get("/language")
    check("frank language page 200", r.status_code == 200)
    check("language page lists flags", "🇬🇧".encode() in r.data and "🇵🇰".encode() in r.data)

    print("== 17. Language switching ==")
    r = client.get("/?lang=hi")
    check("hindi nav shown", "होम".encode() in r.data)
    r = client.get("/?lang=ar")
    check("arabic sets dir=rtl", b'dir="rtl"' in r.data)
    fresh = adearn.app.test_client()
    r = fresh.get("/?lang=xx")
    check("invalid lang falls back to English", b"Free Sign Up" in r.data)
    check("invalid lang keeps dir=ltr", b'dir="ltr"' in r.data)
    client.get("/?lang=en")  # reset session language
    # Logged-out visitors cannot switch language (?lang= ignored before login).
    r = fresh.get("/?lang=hi")
    check("logged-out ?lang=hi stays English", b"Free Sign Up" in r.data)
    # Logout keeps the language (Roman Urdu user stays Roman Urdu).
    client.get("/?lang=ur")
    client.post("/logout")
    r = client.get("/")
    check("logout preserves language", b'lang="ur"' in r.data)
    login(client, "frank")
    client.get("/?lang=en")  # reset for later sections
    r = client.get("/")
    check("home uses simplified logo mark", b"logo-mark.webp" in r.data)
    r = client.get("/favicon.ico")
    check("favicon.ico serves the mark", r.status_code == 200)
    r = client.get("/sw.js")
    check("sw.js serves verification file at root (no ad push)", r.status_code == 200
          and b"12484338" in r.data
          and r.data == open(os.path.join(
              os.path.dirname(os.path.abspath(__file__)), "sw.js"), "rb").read())
    r = client.get("/")
    check("home has NO screen ads (Monetag tag removed)", b"quge5.com/88/tag.min.js" not in r.data
          and b'data-zone="323766"' not in r.data)
    r = client.get("/ads")
    check("ads page carries in-card A-Ads banners, no demo placeholder",
          r.status_code == 200
          and b'data-aads="2465518"' in r.data
          and b'data-aads="2465520"' in r.data
          and b'data-aads="2465521"' in r.data
          and b"src='//ad.a-ads.com/" not in r.data
          and r.data.count(b"puzzled-society.com") == 3
          and b"bauval.org" not in r.data
          and b"Video Ad (Demo)" not in r.data
          and b"Demo Ad" not in r.data
          and b"DEMO ad" not in r.data
          and b"demo-badge" not in r.data
          and r.data.count(b"ad-placeholder") == 3)
    check("balance display shows full precision, trimmed",
          adearn.usd_str(0) == "$0.00"
          and adearn.usd_str(15) == "$0.0015"
          and adearn.usd_str(30) == "$0.003"
          and adearn.usd_str(100) == "$0.01"
          and adearn.usd_str(50000) == "$5.00")

    print("== 18. Ad tokens: replay, cross-user and early complete all fail ==")
    client.post("/logout")
    register(client, "tess", "tess@test.com")
    r = client.post("/ads/start", json={"slot": "demo-1"})
    token = r.get_json()["token"]
    # Early complete fails (timer is 10s) and does NOT burn the token.
    r = client.post("/ads/complete", json={"token": token})
    check("early complete -> 400", r.status_code == 400)
    con = db()
    con.execute("UPDATE ad_tokens SET started_at = ? WHERE token = ?",
                (time.time() - 15, token))
    con.commit()
    con.close()
    r = client.post("/ads/complete", json={"token": token})
    check("first complete ok", r.status_code == 200 and r.get_json()["ok"] is True)
    # Replay the same token: fails, and credits nothing extra.
    r = client.post("/ads/complete", json={"token": token})
    check("replay same token -> 400", r.status_code == 400)
    check("replay did not credit a 2nd ad", balance_units("tess") == 15,
          f"{balance_units('tess')} units")
    # Cross-user token: tess starts, uma completes with tess's token.
    r = client.post("/ads/start", json={"slot": "demo-1"})
    token2 = r.get_json()["token"]
    client.post("/logout")
    register(client, "uma", "uma@test.com")
    r = client.post("/ads/complete", json={"token": token2})
    check("cross-user token -> 400", r.status_code == 400)
    check("uma earned nothing from tess token", balance_units("uma") == 0)
    # Unknown token fails.
    r = client.post("/ads/complete", json={"token": "no-such-token"})
    check("unknown token -> 400", r.status_code == 400)
    # Tokens never live in the session cookie anymore.
    with client.session_transaction() as sess:
        check("no ad_tokens in session", "ad_tokens" not in sess)

    print("== 19. Payout needs an ACTIVE referral, not a bare signup ==")
    client.post("/logout")
    register(client, "gwen", "gwen@test.com")
    con = db()
    gwen_code = con.execute(
        "SELECT referral_code FROM users WHERE username='gwen'"
    ).fetchone()["referral_code"]
    con.close()
    client.post("/logout")
    register(client, "gwenfriend", "gwenfriend@test.com", ref_code=gwen_code)
    login(client, "gwen")
    watch_ads(client, 3334)  # $5.001 from ads alone
    check("gwen balance $5.001", balance_units("gwen") == 50010)
    r = client.post(
        "/wallet",
        data={"method": "easypaisa", "contact": "03001112222"},
        follow_redirects=True,
    )
    check("gwen blocked (friend signed up but never watched)",
          b"Invite at least 1 friend who signs up and watches an ad before payout." in r.data)
    r = client.get("/referrals")
    check("gwen referrals shows Invites: 0 (inactive friend not counted)", b"Invites: 0" in r.data)
    check("gwen referrals lists friend as not active", b"no ad watched yet" in r.data)
    client.post("/logout")
    login(client, "gwenfriend")
    watch_ads(client, 1)  # friend becomes active -> gwen's referral counts
    client.post("/logout")
    login(client, "gwen")
    r = client.get("/referrals")
    check("gwen referrals shows Invites: 1 after friend watched", b"Invites: 1" in r.data)
    r = client.post(
        "/wallet",
        data={"method": "easypaisa", "contact": "03001112222"},
        follow_redirects=True,
    )
    check("gwen payout allowed (active referral)", b"Payout request sent" in r.data)

    print("== 20. Signup IP cap: 11th account from one IP in 24h is blocked ==")
    for i in range(1, 12):
        client.post("/logout")
        r = client.post(
            "/register",
            data={"username": f"ipuser{i}", "email": f"ipuser{i}@test.com",
                  "password": "pass1234", "ref_code": ""},
            headers={"X-Forwarded-For": "203.0.113.99"},
            follow_redirects=False,
        )
        if i <= 10:
            check(f"ip signup {i} ok", r.status_code == 302, f"got {r.status_code}")
        else:
            check("11th signup from same IP -> 200 with error", r.status_code == 200)
            check("11th signup shows IP limit error",
                  b"Too many accounts from this network" in r.data)
    con = db()
    n = con.execute(
        "SELECT COUNT(*) c FROM users WHERE signup_ip='203.0.113.99'"
    ).fetchone()["c"]
    con.close()
    check("only 10 accounts stored for that IP", n == 10, f"{n} stored")

    print("== 21. Gmail dots/+tags are the same account ==")
    client.post("/logout")
    register(client, "gmail1", "John.Doe+promo@gmail.com")
    client.post("/logout")
    r = client.post(
        "/register",
        data={"username": "gmail2", "email": "johndoe@gmail.com",
              "password": "pass1234", "ref_code": ""},
        headers={"X-Forwarded-For": "10.5.0.1"},
        follow_redirects=False,
    )
    check("gmail dot/+ variant rejected as duplicate", r.status_code == 200)
    check("gmail duplicate shows email-taken error",
          b"An account already exists with this email." in r.data)
    r = client.post(
        "/register",
        data={"username": "gmail3", "email": "john.doe@googlemail.com",
              "password": "pass1234", "ref_code": ""},
        headers={"X-Forwarded-For": "10.5.0.2"},
        follow_redirects=False,
    )
    check("googlemail variant rejected as duplicate", r.status_code == 200)
    r = login(client, "johndoe@gmail.com")
    check("login with dot-less gmail works", r.status_code == 302)
    # Non-gmail dots are NOT stripped: both variants are different accounts.
    client.post("/logout")
    register(client, "plain1", "jane.doe@example.com", ip="10.5.0.3")
    client.post("/logout")
    register(client, "plain2", "janedoe@example.com", ip="10.5.0.4")
    con = db()
    n = con.execute(
        "SELECT COUNT(*) c FROM users WHERE username IN ('plain1', 'plain2')"
    ).fetchone()["c"]
    con.close()
    check("non-gmail dot variants are separate accounts", n == 2)

    print("== 22. App refuses to start without env secrets ==")
    here = os.path.dirname(os.path.abspath(__file__))
    env_no_key = dict(os.environ)
    env_no_key.pop("ADEARN_SECRET_KEY", None)
    env_no_key.pop("ADEARN_ADMIN_PASS", None)
    r = subprocess.run([sys.executable, "-c", "import app"],
                       cwd=here, env=env_no_key, capture_output=True, text=True)
    check("no secret key -> refuses to start",
          r.returncode != 0 and "ADEARN_SECRET_KEY" in r.stderr)
    env_no_pass = dict(os.environ)
    env_no_pass["ADEARN_SECRET_KEY"] = "x"
    env_no_pass.pop("ADEARN_ADMIN_PASS", None)
    r = subprocess.run([sys.executable, "-c", "import app"],
                       cwd=here, env=env_no_pass, capture_output=True, text=True)
    check("no admin pass -> refuses to start",
          r.returncode != 0 and "ADEARN_ADMIN_PASS" in r.stderr)

    print("== 23. Payout rule is disclosed on home, register and after signup ==")
    fresh = adearn.app.test_client()
    r = fresh.get("/")
    check("logged-out home states all three payout conditions",
          b"$5.00 balance" in r.data
          and b"1 video ad watched" in r.data
          and b"1 invited friend signed up" in r.data)
    r = fresh.get("/register")
    check("register page states all three payout conditions",
          b"$5.00 balance" in r.data
          and b"1 video ad watched" in r.data
          and b"1 invited friend" in r.data)
    register(fresh, "henry", "henry@test.com")
    r = fresh.get("/ads")
    check("post-signup ads page shows payout-rules banner", b"How Payout Works" in r.data)
    check("banner states all three conditions",
          b"$5.00 balance" in r.data
          and b"1 video ad watched" in r.data
          and b"1 invited friend" in r.data)
    r = fresh.get("/ads")
    check("banner shows only once", b"How Payout Works" not in r.data)

    print("== 24. Double payout submit creates only one payout row ==")
    client.post("/logout")
    register(client, "zoe", "zoe@test.com")
    con = db()
    zoe_code = con.execute(
        "SELECT referral_code FROM users WHERE username='zoe'"
    ).fetchone()["referral_code"]
    con.close()
    for i in range(1, 26):
        client.post("/logout")
        register(client, f"zoefriend{i}", f"zoefriend{i}@test.com", ref_code=zoe_code)
        watch_ads(client, 1)  # register auto-logs in: 1 ad = active
    check("zoe bonus $5.00 from 25 active referrals", bonus_units("zoe") == 50000,
          f"{bonus_units('zoe')} units")
    login(client, "zoe")
    watch_ads(client, 1)  # 1 ad watched -> all 3 conditions true
    check("zoe balance $5.0015", balance_units("zoe") == 50015)
    con = db()
    before = con.execute(
        "SELECT COUNT(*) c FROM payouts WHERE user_id=?", (user_id("zoe"),)
    ).fetchone()["c"]
    con.close()
    r1 = client.post(
        "/wallet",
        data={"method": "jazzcash", "contact": "03001234567"},
        follow_redirects=True,
    )
    check("first payout submit accepted", b"Payout request sent" in r1.data)
    r2 = client.post(
        "/wallet",
        data={"method": "jazzcash", "contact": "03001234567"},
        follow_redirects=True,
    )
    check("second payout submit blocked", b"You need at least $5.00 for payout." in r2.data)
    con = db()
    after = con.execute(
        "SELECT COUNT(*) c FROM payouts WHERE user_id=?", (user_id("zoe"),)
    ).fetchone()["c"]
    con.close()
    check("only one new payout row created", after - before == 1, f"{before} -> {after}")

    print("== 25. Admin analytics: skips, revenue, profit, payout actions ==")
    register(client, "skipper", "skipper@test.com")
    r = client.get("/ads")
    check("ads page shows Skip button", b"Skip Ad" in r.data)
    r = client.post("/ads/skip", json={"slot": "demo-1"})
    check("skip accepted", r.status_code == 200 and r.get_json()["ok"])
    r = client.post("/ads/skip", json={"slot": "bad-slot"})
    check("skip bad slot rejected", r.status_code == 400)
    con = db()
    skips = con.execute("SELECT COUNT(*) c FROM ad_skips").fetchone()["c"]
    con.close()
    check("one skip recorded", skips == 1, f"skips={skips}")
    # One ad at a time: parallel starts are rejected server-side.
    r = client.post("/ads/start", json={"slot": "demo-1"})
    check("concurrency: first start ok", r.status_code == 200 and r.get_json()["ok"])
    first_token = r.get_json()["token"]
    r = client.post("/ads/start", json={"slot": "demo-2"})
    check("concurrency: parallel start rejected",
          r.status_code == 429 and not r.get_json()["ok"])
    r = client.post("/ads/skip", json={"slot": "demo-1"})
    check("concurrency: skip frees the slot", r.status_code == 200)
    r = client.post("/ads/start", json={"slot": "demo-2"})
    check("concurrency: start after skip ok",
          r.status_code == 200 and r.get_json()["ok"])
    con = db()
    con.execute("UPDATE ad_tokens SET started_at = ? WHERE token = ?",
                (time.time() - 15, first_token))
    con.commit()
    con.close()
    r = client.post("/ads/complete", json={"token": first_token})
    check("concurrency: skipped token cannot be claimed", r.status_code == 400)
    r = client.get("/admin/analytics")
    check("non-admin analytics -> 403", r.status_code == 403)
    login(client, "admin", ADMIN_PASS)
    r = client.get("/admin/analytics")
    check("admin analytics 200", r.status_code == 200)
    check("analytics shows skip stat", b"Ads Skip Kiye" in r.data)
    check("analytics shows profit", b"Profit" in r.data)
    check("analytics shows pending payouts", "Pending payouts".encode() in r.data)
    check("analytics masks payout contact", b"030****67" in r.data)
    check("analytics hides full contact", b"03001234567" not in r.data)
    r = client.post(
        "/admin/revenue",
        data={"amount": "10", "note": "test network"},
        follow_redirects=True,
    )
    check("revenue recorded", r.status_code == 200 and b"$10.00" in r.data)
    con = db()
    pid = con.execute(
        "SELECT id FROM payouts WHERE status = 'pending' ORDER BY id LIMIT 1"
    ).fetchone()["id"]
    con.close()
    r = client.post(
        f"/admin/payout/{pid}/paid",
        data={"next": "/admin/analytics"},
        follow_redirects=False,
    )
    check(
        "payout action from analytics returns there",
        r.status_code == 302 and r.headers["Location"] == "/admin/analytics",
        r.headers.get("Location", ""),
    )

    print("== 25. Ten watch cycles across all three cards ==")
    cyc = adearn.app.test_client()
    register(cyc, "cycle10", "cycle10@test.com")
    slots = ["demo-1", "demo-2", "demo-3"]
    prev_units = 0
    for i in range(10):
        last = watch_ads(cyc, 1, slot=slots[i % 3])
        check(f"cycle {i + 1} claim ok, balance grew",
              last["ok"] is True and last["balance_units"] > prev_units,
              str(last))
        prev_units = last["balance_units"]
    r = cyc.get("/ads")
    check("ads page still loads after 10 cycles", r.status_code == 200)

    print("== 26. Security hardening ==")
    r = cyc.post("/ads/start", json={"slot": "demo-1"},
                 headers={"Origin": "null"})
    check("cross-origin POST blocked", r.status_code == 403, str(r.status_code))
    r = cyc.get("/ads")
    check("security headers present",
          r.headers.get("X-Content-Type-Options") == "nosniff"
          and "Content-Security-Policy" in r.headers)
    check("no internal notes in page source", b"Sir" not in r.data)
    check("ad fallback wired", b"data-aads" in r.data and b"data-hilltop" in r.data)
    r = cyc.get("/language?lang=en&next=//evil.com", follow_redirects=False)
    check("language open-redirect blocked",
          "evil.com" not in r.headers.get("Location", ""))

    print(f"\nALL {len(PASS)} CHECKS PASSED ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
