# AdEarn — Watch Ads and Earn

A real, working platform (Flask + SQLite) — not a mockup. Users watch
video ads and earn dollars; the admin pays them out manually from the
admin panel. **International** — not Pakistan-only.

## Design

Black + gold + red app-style design (phone-width layout, max 480px),
matching the design image: Home dashboard with balance card,
gold "Watch Ads & Earn" button, 2×3 tile grid, invite banner and
Term | Privacy | Language footer; Ads Watch, Payout and Invite Friend
screens in the same design; side drawer menu (Home, Ads Watch, Payout,
Invite Friend, Setting, About, Term, Privacy, Language Change, Logout)
with a notification bell. Every inner option (Setting, About, Term,
Privacy, Language Change) opens in the same design. No personal name,
email or phone number appears anywhere on the site.

## What users see

- **Home:** total balance, ads watched, tiles for every section.
- **Ads Watch:** watch video ads (10-second server-enforced timer),
  progress shows ads watched + earned — no per-ad rate is displayed.
- **Payout:** balance, "Minimum Payout $5.00", and a checklist of the
  three payout requirements (Balance $5.00, Videos watched, Invites)
  with a message naming whichever is still missing.
- **Invite Friend:** referral link/code, bonus progress, and share
  buttons for Facebook, WhatsApp, X, Telegram, Instagram (copies the
  link) and native share, plus Copy Link.
- **Languages:** 10 languages with flags — English (default), Roman
  Urdu, Urdu (RTL), Hindi, Bengali, Arabic (RTL), Indonesian, Turkish,
  Spanish, French. Changeable from the drawer or Settings.

## Payout methods (in order)

| Group | Methods |
|---|---|
| Pakistan | JazzCash, Easypaisa (mobile `03XX-XXXXXXX`) |
| India | UPI ID, Paytm (10-digit mobile), Bank Transfer (account + IFSC) |
| Bangladesh | bKash (mobile `01XXXXXXXXX`) |
| International | PayPal, Payoneer (email) |

The admin pays manually — there is no automatic money movement in the
code, so no one can be paid (or charged) by mistake.

## Payout rule (final)

A payout request is allowed ONLY when ALL THREE are true:

1. Balance is at least **$5.00**
2. At least **1 video ad** watched
3. At least **1 referred friend** signed up **and watched an ad** (active
   referral — a bare signup does not count)

The landing page, the signup page and a notice after signup all state
these three conditions, so nobody discovers the invite rule late.

## Referral bonus

Every **5 friends** who sign up through a user's referral link/code
**and watch at least one video ad** (active referral) earns a **$1.00
bonus**, credited automatically at the 5th, 10th, 15th… active referral.
5 active invites = $1.00, 25 active invites = $5.00 total bonus (the full
payout amount). Bare signups earn nothing — this stops referral farming
with throwaway accounts. Inviting is not compulsory — every active
referred signup counts.

Anti-farming limits: at most **10 accounts per IP per 24 hours** (signup
IP is the first entry of `X-Forwarded-For`, else the remote address).
For Gmail/Googlemail addresses, dots in the local part and `+tags` are
ignored when checking whether an email is already registered
(`john.doe+promo@gmail.com` = `johndoe@gmail.com`).

## Internal numbers (not shown in the UI)

The site never displays the per-ad rate — only "Minimum Payout $5.00".
Internally the math is unchanged: 1 ad = $0.0015 = 15 units
(1 unit = $0.0001), so 200 ads = $0.30 and 3,334 ads = $5.001.
Balances display to 2 decimals, so $5.001 shows as $5.00 — the payout
unlock is decided on exact units, not the rounded display.

- Ad watch time: 10 seconds per ad (server-enforced)
- Daily cap: 1000 ads/user/day (anti-bot)
- Reference rate (admin only): Rs. 280 = $1, for the approximate Rs.
  equivalent of a payout — the site itself runs in $.

**Honesty rules built in:** signup is free, no fee/deposit/payment is
ever asked from users, balances come only from watched ads and invite
bonuses (no fake balances), and the admin must manually mark a payout
Paid after actually sending the money.

## File layout

```
adearn/
├── app.py                  # Flask app: routes, SQLite, earning logic, i18n
├── translations.py         # 10 languages x ~190 strings (English default)
├── requirements.txt        # Flask, Werkzeug
├── test_flow.py            # end-to-end test (throwaway DB, no server needed)
├── README.md               # this file
├── adearn.db               # SQLite DB (created on first run; shipped empty + admin)
├── venv/                   # Python virtualenv with Flask installed
├── static/
│   ├── style.css           # black/gold/red app theme
│   └── img/                # hero images: coins, clapperboard, wallet, gift (.webp)
└── templates/
    ├── base.html           # app shell: topbar, drawer, bell, stripes
    ├── index.html          # Home dashboard (logged in) / hero (logged out)
    ├── register.html       # free sign up (+ referral code field)
    ├── login.html
    ├── ads.html            # Watch Ads page (demo ads, 10s timer, claim flow)
    ├── wallet.html         # Payout: balance, checklist, form, history
    ├── referrals.html      # Invite Friend: bonus, share buttons, friends list
    ├── settings.html       # language + account + logout
    ├── language.html       # language picker with flags
    ├── about.html
    ├── terms.html
    ├── privacy.html
    └── admin.html          # admin panel: stats, users, payouts, mark Paid
```

## Configuration (env vars — required)

The app **refuses to start** unless these are set — there are no default
secrets anywhere in the code:

| Variable | Meaning |
|---|---|
| `ADEARN_SECRET_KEY` | Flask session secret (long random string) |
| `ADEARN_ADMIN_PASS` | Initial admin password (seeds the `admin` account on first run) |
| `ADEARN_ADMIN_USER` | Admin username (default `admin`) |
| `ADEARN_DB` | SQLite path (default `adearn.db` next to `app.py`) |
| `PORT` | Port to listen on (default `5000`) |

```bash
cd ~/workspace/adearn
export ADEARN_SECRET_KEY="a-long-random-string"
export ADEARN_ADMIN_PASS="a-strong-admin-password"
./venv/bin/python app.py
# open http://127.0.0.1:5000
```

Admin login: username `admin` (or `ADEARN_ADMIN_USER`), password
`ADEARN_ADMIN_PASS`. Changing the password on the admin panel updates the
stored hash — the env var is only the initial password. **Never put a
real secret key or admin password in the code, the README or the tests.**

**Database persistence:** on Railway the container filesystem is
ephemeral — mount a volume and point the app at it, e.g.
`ADEARN_DB=/data/adearn.db`, and take regular backups of the database
file. Without a volume, a redeploy can wipe all users, balances and
payout requests.

## Run the tests

```bash
cd ~/workspace/adearn
./venv/bin/python test_flow.py
```

252 checks on a throwaway DB (`/tmp/test_adearn.db`): public pages →
login-gated redirects → signup → ad timer enforced → referral bonus
($0 at 10 bare signups, $1.00 at 5th ACTIVE referral, $2.00 at 10th
ACTIVE) → exact ad math via JSON/DB (200 ads = 3,000 units; 1,999 ads =
49,985 units still locked; 2,000 ads = 50,000 units unlocked) →
Easypaisa payout → Bob blocked (balance $4.9995, then 0 referrals) →
Eve blocked (0 ads watched, then allowed with all 3 conditions) →
Carol blocked (low balance) → payout-account save → user isolation →
admin marks Paid → reject refunds → PayPal + Payoneer → daily cap →
all 8 payout methods (invalid rejected, valid accepted, reject refunds,
bank stores "account / IFSC: XXXX") → rate hidden in rendered pages
("200 ads", "$0.30", "3334" absent, "$5.00" present) → share buttons →
language switching (Hindi nav, Arabic RTL, invalid falls back to
English) → ad-token replay / cross-user / early-complete all rejected,
no tokens in the session cookie → payout needs an ACTIVE referral (bare
signup does not count) → signup IP cap (11th account from one IP
blocked) → Gmail dots/`+tags` treated as one account → app refuses to
start without `ADEARN_SECRET_KEY` / `ADEARN_ADMIN_PASS` → payout rule
disclosed on home, register and post-signup banner (once) → double
payout submit creates only one payout row.

## Ads — demo now, real network later

The Watch Ads page shows clearly-marked **DEMO** ads. Google AdSense is
deliberately NOT used (it bans paying users to watch ads).

**ONE integration point** for a real ad network (Monetag / Adsterra):
`templates/ads.html` — the big HTML comment `AD NETWORK INTEGRATION POINT`.
Paste the network's script there and call `/ads/complete` from the network's
"ad viewed" callback. Real ads also need network approval + a real backend —
nothing here signs up for, or pays, any ad network.

## What is NOT done here (by design)

- No deployment to any live server, no domain, no accounts created.
- No ad network signed up, no money spent.
- The admin pays users manually (Easypaisa/JazzCash number, PayPal/
  Payoneer email, UPI/Paytm/bank/bKash as per country) — there is no
  automatic money movement in the code.
- The platform only earns real money once real ads + real traffic exist;
  with demo ads the dollar balances are earned in the system but there is no
  advertiser paying the site yet.

## Security notes (fixed 13 Dec 2026)

- **Ad tokens are server-side** (`ad_tokens` table): `/ads/start` inserts a
  row, `/ads/complete` claims it atomically (`UPDATE ... WHERE used = 0`,
  exactly 1 row must change). Tokens never live in the session cookie, so
  an old token cannot be replayed for free ads. Tokens older than 1 hour
  are deleted opportunistically.
- **Referral farming is blocked**: only active referrals count (friend
  watched ≥1 ad), max 10 signups per IP per 24h, Gmail dots/`+tags`
  ignored for email uniqueness.
- **Payouts are atomic**: `wallet()` wraps the payout insert in
  `BEGIN IMMEDIATE` and re-checks balance + all three conditions inside
  the transaction, so two simultaneous submits create only one payout.
  The daily-cap check in `/ads/complete` is inside the same transaction.
- **No default secrets**: the app refuses to start without
  `ADEARN_SECRET_KEY` and `ADEARN_ADMIN_PASS` env vars.

## Next steps (not done yet)

- **Email verification** — users should verify their email before their
  referrals count or before payout (the strongest anti-farming step).
- **Git-history rewrite** — the repo's commit history still contains the
  original author's personal name/email from the first browser uploads.
  Rewrite history (e.g. `git filter-repo`) with a GitHub noreply address
  and force-push. This is a separate infra step — not done here.
- Real ad network (Monetag/Adsterra) + real traffic, as above.
