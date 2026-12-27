# Stage 1 Audit — Security, Auth & Infra

*Auditor: Security, Auth & Infra Auditor (Wave 1)*
*Scope: Settings & core routing, `accounts/`, `web/views/{billing,teams,api_keys}.py`, `web/{middleware,http_cache}.py`, `web/api/auth.py`, `shared/{ip,email,html}.py`, `nginx/nginx.conf`, `Dockerfile`, `docker-compose.prod.yml`, `scripts/`, `.github/workflows/`.*

---

## P0 (Critical)

None found. No unauthenticated RCE, authentication bypass, IDOR on user/org resources, or secret exposure in git was identified.

---

## P1 (High)

### 1. Command Injection via Unvalidated `workflow_dispatch` Input (`deploy_tag`) in Production Deploy Workflow
- **Location:** `.github/workflows/publish.yml:13-17, 134, 169, 181, 189`
- **Category:** CI/CD Security / Remote Command Injection
- **Evidence / Failure Scenario:** `workflow_dispatch` accepts an unconstrained `type: string` input `deploy_tag`, assigns it directly to `env.DEPLOY_TAG` (line 134), and interpolates `${DEPLOY_TAG}` directly inside double-quoted remote SSH `--command "..."` strings executed with `sudo` on the production GCP VM:
  - Line 169: `--command "sudo docker pull ghcr.io/iskanderblue/codechroniclenet:${DEPLOY_TAG} && ..."`
  - Line 181: `--command "sudo docker run --rm --interactive ... ghcr.io/iskanderblue/codechroniclenet:${DEPLOY_TAG} /app/scripts/migrate-as-owner.sh"` — **note that this step pipes the `database_url_owner` secret on stdin**.
  - Line 189: `--command "sudo bash /home/codechroniclenet/deploy-web.sh ghcr.io/iskanderblue/codechroniclenet:${DEPLOY_TAG}"`
  Any caller with workflow-dispatch rights (or a compromised maintainer token) can supply shell metacharacters in `deploy_tag` (e.g., `latest; <cmd> #`) to execute arbitrary commands as `root` on the production VM and exfiltrate `database_url_owner` from stdin.
- **Recommended Fix:** Add a validation step at the start of `deploy-production` (before authenticating to GCP) that rejects any `DEPLOY_TAG` not matching `^(latest|[0-9a-f]{40})$` (or `^[a-zA-Z0-9._-]+$` if semver tags are used).

### 2. Team Checkout Mislinks Stripe Customer to Buyer's Personal Organization in `stripe_success`
- **Location:** `web/views/billing.py:160-163, 194-198, 214-231` and `accounts/signals/stripe_handlers.py:34-35`
- **Category:** Billing Integrity / Organization Ownership Corruption
- **Evidence / Failure Scenario:**
  1. In `create_checkout_session` (`web/views/billing.py:160-163`), a buyer purchasing a Team plan supplies `organization_name` (e.g., `"Acme Architecture"`). `organization_for_checkout(request.user, name="Acme Architecture")` creates a **new** `Organization` row, and `_stripe_customer_for` creates a Stripe Customer with `metadata["django_organization_id"] = str(new_org.id)`.
  2. When Stripe redirects the buyer to `stripe_success` (`web/views/billing.py:194-198`), the view calls `organization_for_checkout(request.user)` **with no `name` argument** and passes that result to `_sync_customer_after_checkout(organization, session.customer)`.
  3. If the buyer already has a personal organization (e.g., an existing or former Pro subscriber upgrading to Team, or a user who previously abandoned a checkout), `organization_for_checkout(request.user)` returns their **old personal organization**, NOT `"Acme Architecture"`.
  4. `_sync_customer_after_checkout` (lines 219-231) unconditionally sets `customer.subscriber = organization` (ignoring `stripe_customer["metadata"]["django_organization_id"]`).
  5. When the `customer.subscription.created` webhook subsequently arrives (`accounts/signals/stripe_handlers.py:34`), `if customer is None or customer.subscriber: return` sees `customer.subscriber` is already populated and **skips reconciliation**, permanently leaving `"Acme Architecture"` with 0 seats and attaching the firm's subscription to the buyer's personal org.
- **Recommended Fix:** In `_sync_customer_after_checkout` (and `stripe_success`), resolve the target `Organization` from `stripe_customer.metadata["django_organization_id"]` (verifying the requesting user is an admin of that organization) rather than calling `organization_for_checkout(request.user)`.

### 3. Unverified `CF-Connecting-IP` Trust + Fail-Open Rate Limiting on Missing IP
- **Location:** `nginx/nginx.conf:8-36`, `shared/ip.py:34`, `code_chronicle/settings/production.py:153`, `web/middleware.py:72-74`
- **Category:** IP Trust / Rate-Limit & Lockout Bypass
- **Evidence / Failure Scenario:**
  1. `shared/ip.py:34` unconditionally prefers `HTTP_CF_CONNECTING_IP` over `REMOTE_ADDR`, and `production.py:153` sets `ALLAUTH_TRUSTED_CLIENT_IP_HEADER = "CF-Connecting-IP"`. Security relies solely on the external assumption that *"the VM firewall accepts port 443 from Cloudflare only"*.
  2. However, `nginx/nginx.conf` has **no** Cloudflare IP allowlist (`allow <cf-cidr>; deny all;`), **no** Authenticated Origin Pulls (`ssl_client_certificate` / `ssl_verify_client on`), accepts any `Host` (`server_name _;`), and exposes port 80 (`docker-compose.prod.yml:20`). If a firewall rule drifts, IPv6 is exposed, or a same-VPC host reaches the VM, an attacker can spoof `CF-Connecting-IP` on every request to bypass `RateLimitMiddleware` (burning Anthropic LLM credits), bypass allauth login/signup/reset lockouts, and forge `AuthEvent`/`TermsAcceptance` audit IPs.
  3. Separately, in `web/middleware.py:72-74`, if `extract_client_ip(request.META)` returns `None`, `RateLimitMiddleware` **fails open** (`if not ip: return None`), granting unlimited anonymous full-result searches. (Contrast with `allauth`, which fails closed when `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` is absent.)
- **Recommended Fix:**
  - Enable Cloudflare Authenticated Origin Pulls (`ssl_client_certificate` + `ssl_verify_client on`) or restrict origin nginx to Cloudflare IPv4/IPv6 ranges (`set_real_ip_from` / `allow` + `deny all`).
  - Fail closed in `RateLimitMiddleware.check_rate_limit` when `ip is None` in production (`not settings.DEBUG`), returning 429 or 403 rather than bypassing limits.

---

## P2 (Medium)

### 4. `backup_userdata` Silently Falls Back to Public Assets Bucket (`R2_BUCKET`)
- **Location:** `accounts/management/commands/backup_userdata.py:353`, `code_chronicle/settings/base.py:163-167`
- **Category:** Data Protection / Fail-Loudly Violation
- **Evidence / Failure Scenario:** `_r2_client()` resolves the destination bucket as:
  ```python
  bucket = getattr(settings, "R2_BACKUP_BUCKET", "") or getattr(settings, "R2_BUCKET", "")
  ```
  `R2_BUCKET` is the **public** corpus-assets bucket (`codechronicle-assets-prod`, served via a Cloudflare Worker). If `R2_BACKUP_BUCKET` is omitted or misnamed in `app_runtime_secrets` while `R2_BUCKET` is set, the command silently uploads the user database dump (concentrated PII, sessions, hashed API keys) to the public assets bucket instead of aborting.
- **Recommended Fix:** Require `R2_BACKUP_BUCKET` unconditionally and raise `CommandError` if unset. Remove the fallback to `R2_BUCKET`.

### 5. Stripe Live/Test Mode Keyed on `settings.DEBUG` Instead of `settings.STRIPE_LIVE_MODE`
- **Location:** `web/views/billing.py:52-55, 217`
- **Category:** Billing Configuration / Mode Mismatch
- **Evidence / Failure Scenario:** `dj-stripe` uses `settings.STRIPE_LIVE_MODE` (`base.py:274`, `production.py:189`), but `web/views/billing.py` ignores `STRIPE_LIVE_MODE` and switches on `settings.DEBUG`:
  ```python
  stripe.api_key = (
      settings.STRIPE_TEST_SECRET_KEY if settings.DEBUG else settings.STRIPE_LIVE_SECRET_KEY
  )
  ```
  and line 217 sets `defaults={"livemode": not settings.DEBUG}`. On any staging/preview deploy running `DEBUG=False` with `STRIPE_LIVE_MODE=False`, `billing.py` will use `STRIPE_LIVE_SECRET_KEY` (charging real cards or failing) while `dj-stripe` operates in test mode.
- **Recommended Fix:** Switch both lines to use `settings.STRIPE_LIVE_MODE` (`STRIPE_LIVE_SECRET_KEY if settings.STRIPE_LIVE_MODE else STRIPE_TEST_SECRET_KEY`, and `defaults={"livemode": settings.STRIPE_LIVE_MODE}`).

### 6. Expired Invites Permanently Block Re-Inviting + Concurrency Races in Team Seat/Admin Guards
- **Location:** `accounts/teams.py:124-166`, `web/views/teams.py:113-124`, `core/models.py:2734-2736`
- **Category:** Authorization / Business Logic & Race Conditions
- **Evidence / Failure Scenario:**
  1. **Missing `expires_at` filter:** `accounts/teams.py:148-151` checks `organization.invites.filter(email=email, accepted_at__isnull=True, revoked_at__isnull=True).exists()` without `expires_at__gt=timezone.now()` (even though line 158 right below it includes `expires_at__gt=timezone.now()`). Once an invite expires after 14 days, the admin cannot re-invite that email without manually revoking the expired row, receiving the false error `"{email} already has an open invitation."` The same missing `expires_at` filter appears in `Organization.is_personal` (`core/models.py:2734-2736`).
  2. **Race in `remove_from_team` (`web/views/teams.py:113-124`):** The "cannot remove last administrator" check runs outside a transaction and without `Organization.objects.select_for_update()`. Two admins removing each other concurrently can both pass `remaining.exists()` and leave the organization with zero admins.
  3. **Race in `invite_member` (`accounts/teams.py:124-166`):** Unlike `accept_invite` (which locks `Organization` with `select_for_update()`), `invite_member` does not lock `Organization`, allowing concurrent requests to send more invitations than `seats_free`.
- **Recommended Fix:**
  - Add `expires_at__gt=timezone.now()` to the duplicate-invite check in `invite_member` and to `Organization.is_personal`.
  - Wrap `remove_from_team` (or `remove_member`) in `@transaction.atomic` with `Organization.objects.select_for_update()` before checking remaining admins, and lock `Organization` with `select_for_update()` at the start of `invite_member`.

### 7. Multi-Org Portal Lockout, Unhandled Stripe Errors, and Orphaned Orgs / Duplicate Checkouts
- **Location:** `web/views/billing.py:157-177, 247-281`
- **Category:** Billing / Access & Idempotency
- **Evidence / Failure Scenario:**
  1. `billing_organization(user)` (lines 271-281) returns the *first* membership matching `is_admin or organization.is_personal` in `created_at` order. If a user has an older personal org with no Stripe customer (e.g., abandoned checkout) and also administers a paid firm org, `create_customer_portal_session` picks the personal org, sees `customer is None`, and redirects to `/pricing/` — locking them out of their firm's Stripe portal. Multi-org admins also cannot select which org's portal to open.
  2. `create_customer_portal_session` (line 264) does not catch `stripe.StripeError`, causing an unhandled 500 on Stripe API faults.
  3. `create_checkout_session` (lines 160-163) commits a new `Organization` and `Membership` via `organization_for_checkout` *before* calling Stripe. Every cancelled or failed team checkout leaves an orphaned `Organization` row, and there is no guard preventing an already-subscribed organization from starting a duplicate subscription checkout.
- **Recommended Fix:** Pass an explicit `organization_id` (validated via `_administered`) to `create_customer_portal_session` (or filter `billing_organization` to orgs with a Stripe customer / active subscription); catch `stripe.StripeError` gracefully; and guard against duplicate active subscriptions before creating a new checkout session.

### 8. Missing `Content-Security-Policy` and `Permissions-Policy` Headers in Production
- **Location:** `code_chronicle/settings/production.py:139-145`, `nginx/nginx.conf:15-36`
- **Category:** Browser Security Hardening / Defense-in-Depth
- **Evidence / Failure Scenario:** Neither Django nor `nginx/nginx.conf` emits a `Content-Security-Policy` or `Permissions-Policy` header. Because the app renders 22 `|safe` template blocks (corpus HTML, diffs, tables) alongside HTMX and Alpine.js, any upstream HTML sanitization slip becomes immediate unrestricted script execution.
- **Recommended Fix:** Roll out a CSP (starting with `Content-Security-Policy-Report-Only` to account for Alpine.js / Turnstile / HTMX inline handlers, then enforcing) with `default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'`, plus `Permissions-Policy: camera=(), microphone=(), geolocation=()`.

### 9. Concurrent Request Races Bypass Anonymous Search Rate Limit and API Search Throttle
- **Location:** `web/middleware.py:62-145`, `web/failed_searches.py:42-49`, `web/api/auth.py:199-236`
- **Category:** Rate Limiting / Cost Control (Anthropic LLM Abuse)
- **Evidence / Failure Scenario:**
  1. `RateLimitMiddleware` counts `SearchHistory` rows that are only written *after* `execute_search()` completes. Sending N concurrent POSTs to `/search-results/` from one IP lets all N pass `search_count < limit` before any row is committed, triggering N concurrent LLM parses.
  2. `web/failed_searches.py:45-49` performs a non-atomic `cache.get()` -> append -> `cache.set()` on `FileBasedCache`, so concurrent failed searches overwrite each other's counts.
  3. `web/api/auth.py:216-220` (`apply_search_throttle`) similarly checks `SearchHistory.latest("timestamp")` before the search runs; concurrent API calls bypass the 2–20s pacing window.
- **Recommended Fix:** Track an in-flight / reservation timestamp or atomic counter in cache (or DB advisory lock per IP/user) before invoking the LLM parse, and record/increment before yielding to the view.

### 10. In-Repo `docker-compose.prod.yml` & `nginx/nginx.conf` Broken Against `scripts/entrypoint.sh`
- **Location:** `scripts/entrypoint.sh:22`, `docker-compose.prod.yml:11-24`, `nginx/nginx.conf:5`
- **Category:** Infrastructure Drift / Availability
- **Evidence / Failure Scenario:** `scripts/entrypoint.sh:22` binds gunicorn to `--bind 127.0.0.1:8000` (assuming `--network host` as used by the VM's out-of-repo `deploy-web.sh`), whereas `docker-compose.prod.yml` runs `web` and `nginx` on a bridge network and `nginx/nginx.conf:5` proxies to `server web:8000;`. Running `docker-compose.prod.yml` fails with connection refused because gunicorn is only listening on loopback inside `web`. Additionally, `nginx/nginx.conf` is missing `server_tokens off`, explicit `ssl_protocols TLSv1.2 TLSv1.3`, `client_max_body_size`, and the origin cache directives referenced by `web/http_cache.py`.
- **Recommended Fix:** Make the bind host configurable (`--bind "${GUNICORN_BIND:-127.0.0.1:8000}"`) so `docker-compose.prod.yml` can set `0.0.0.0:8000`, and either bring `nginx/nginx.conf` into parity with the actual production VM nginx config (including TLS hardening and origin cache rules) or document clearly that it is deprecated/replaced by the Terraform/VM config.

---

## P3 (Low)

### 11. Verbose Exception Details Leaked to Users (`billing.py`) and External Healthcheck (`backup_userdata.py`) + Unvalidated `urlopen` Scheme (`S310`)
- **Location:** `web/views/billing.py:175-177`, `accounts/management/commands/backup_userdata.py:168, 323-334`
- **Category:** Information Disclosure / Ruff `S310` Verification
- **Evidence / Failure Scenario:**
  - `web/views/billing.py:177` flashes `messages.error(request, f"Checkout failed: {e}")`, exposing raw Stripe/DB exception text to end users (inconsistent with lines 118 and 151 in the same file).
  - `backup_userdata.py:168` sends `detail=str(exc)` (up to 10 KB, which can include `pg_dump` stderr, DB host/user, or R2 bucket/endpoint details) to the external `BACKUP_HEALTHCHECK_URL`.
  - `backup_userdata.py:329-332` (Stage 0 Ruff `S310`) calls `urllib.request.urlopen(request)` on `BACKUP_HEALTHCHECK_URL` without validating `urlparse(target).scheme in ("http", "https")`. (Note: Stage 0's `S603` at line 373 was verified **clean** — `argv` is a hardcoded list with `shell=False` and `PGPASSWORD` passed via `env`, not argv.)
- **Recommended Fix:** Replace `f"Checkout failed: {e}"` with a generic user-facing message (keep full detail in `logger.error`); validate `scheme in ("http", "https")` before `urlopen` in `_ping()`; and send only a sanitized summary (e.g., exception class name / exit code) to the external healthcheck endpoint.

### 12. Uncaught `ValueError` in Stripe Webhook Handler on Non-Integer `django_organization_id`
- **Location:** `accounts/signals/stripe_handlers.py:37-51`
- **Category:** Webhook Resilience
- **Evidence / Failure Scenario:** `Organization.objects.filter(id=organization_id).first()` passes a string from Stripe customer metadata directly to an integer PK lookup. If metadata is ever manually edited in Stripe to a non-numeric string, Django raises `ValueError`, returning HTTP 500 to Stripe and causing 3 days of webhook retries.
- **Recommended Fix:** Parse `organization_id` with `int(...)` inside `try/except (TypeError, ValueError)` and log a warning + return early on invalid values.

### 13. Low Test Coverage on Critical Billing, Teams, and Webhook Paths
- **Location:** `web/views/billing.py` (53% cov), `web/views/teams.py` (70% cov), `accounts/signals/stripe_handlers.py` (76% cov)
- **Category:** Test Coverage / Regression Risk
- **Evidence / Failure Scenario:** There is no `tests/web/test_billing.py`. `stripe_success`, `_sync_customer_after_checkout`, `stripe_cancel`, `create_customer_portal_session`, `billing_organization`, and `sync_subscription_status` have zero dedicated tests (which directly allowed Finding #2 to ship unnoticed). `web/views/teams.py` has no tests for `revoke_invite`, last-admin protection, or `accept_invite_view` error/403/409 paths.
- **Recommended Fix:** Add `tests/web/test_billing.py` covering checkout, `stripe_success` (both personal and team with existing personal org), portal selection, and webhook handlers, and expand `tests/accounts/test_teams.py` to cover `revoke_invite` and error/boundary paths.

### 14. Minor Production & CI Hardening Nits
- **Locations:**
  - `.github/workflows/publish.yml:55, 138`: `actions/checkout` omits `persist-credentials: false` (unlike `audit.yml:26`).
  - `.github/workflows/publish.yml:38`: CI uses `postgres:16` while production runs Postgres 17 (`Dockerfile:12`).
  - `.github/workflows/audit.yml:34`: `pip install pip-audit==2.10.1` is unhashed.
  - `Dockerfile:1`: `FROM python:3.12-slim` is not pinned to a `@sha256:` digest.
  - `code_chronicle/settings/production.py:131-136, 143`: `ALLOWED_HOSTS` falls back to `["localhost", "127.0.0.1"]` if env var is empty instead of failing loudly like `SECRET_KEY`; `SECURE_BROWSER_XSS_FILTER = True` is deprecated/ignored by modern browsers.
  - `web/views/api_keys.py:62`: Plaintext API token is stored in the DB-backed session (`NEW_TOKEN_SESSION_KEY`) until `/settings/` pops it; if the redirect is interrupted, the plaintext key remains in `django_session` (which is included in `backup_userdata`) until session expiry.

---

## Checked & Clean

- **API Key Cryptography & Scoping (`core/models.py:736-820`, `web/api/auth.py`, `web/views/api_keys.py`)**: 256-bit CSPRNG tokens (`secrets.token_urlsafe(32)`), SHA-256 storage, constant-time `secrets.compare_digest`, `user=request.user` ownership scoping on revocation (404 on mismatch), lapsed subscribers can still revoke leaked keys, deactivated accounts blocked via `api_access_allowed` (`is_active` + `has_active_subscription`), session cookies never accepted on `/api/`.
- **Team Invite Tokens & IDOR Checks (`core/models.py:2806-2903`, `web/views/teams.py`)**: 256-bit random tokens stored as SHA-256 + prefix lookup with `secrets.compare_digest`; `_administered()` enforces org admin membership and returns 404 (no existence oracle); GET-only invite preview prevents email scanners from consuming seats.
- **Turnstile Verification (`accounts/turnstile.py`)**: Hardcoded HTTPS `SITEVERIFY_URL` (Stage 0 `S310` is benign), fails closed on all error/timeout/missing-token cases, validates `success`, `action`, and `hostname` allowlist, guarded by production deploy check `accounts.E001`.
- **Re-acceptance Open-Redirect Protection (`web/views/reacceptance.py:42-50`)**: `_safe_next()` properly validates `next` with `url_has_allowed_host_and_scheme(..., allowed_hosts={request.get_host()}, require_https=request.is_secure())`.
- **Admin Login Hardening (`code_chronicle/urls.py:19`)**: `admin.site.login` wrapped with `allauth.account.decorators.secure_admin_login`, routing admin auth through allauth's rate-limited login.
- **HTTP Caching & Pro Content Isolation (`web/http_cache.py`)**: Authenticated requests always receive `Cache-Control: private, no-store` and no `Last-Modified` validator; `PublicCacheVary` only strips `Vary: Cookie` when `public` is present and no `Set-Cookie` header/cookie exists; `403` locked pages carry `Cache-Control: private, no-store` so Cloudflare never caches them at the edge.
- **Backup Subprocess & Tempfile Hygiene (`accounts/management/commands/backup_userdata.py`)**: Stage 0 `S603` verified clean (`argv` list, `shell=False`, `PGPASSWORD` in `env` not argv, `PGSSLMODE=require`), private `0o700` `TemporaryDirectory`, plaintext dump unlinked immediately after `age` encryption, upload verified via `head_object` size check.
- **Owner Migration Script (`scripts/migrate-as-owner.sh`)**: Reads `DATABASE_URL_OWNER` from stdin (never CLI args), `set -eu`, clean separation from runtime `cc_app` role.
- **Production Secrets & Deploy Checks (`code_chronicle/settings/production.py`)**: Fails loudly on missing/dev `SECRET_KEY`, `ASSET_SIGNING_KEY` (`core.E001`), and `TURNSTILE_SECRET_KEY` (`accounts.E001`); HSTS 1 year + preload + includeSubDomains; `SESSION_COOKIE_SECURE` & `CSRF_COOKIE_SECURE` enabled; `X_FRAME_OPTIONS = 'DENY'`.
- **Stage 0 `S105` Hits**: All verified as benign non-secret constant names (`TOKEN_FIELD`, `TOKEN_PREFIX`, `NEW_TOKEN_SESSION_KEY`).
- **Docker Build Security (`Dockerfile`)**: Non-root `USER app` (uid 10001), pinned `requirements.lock` with `--require-hashes --only-binary :all:`, explicit per-package `COPY`, GitHub Actions in `publish.yml`/`audit.yml` pinned to commit SHAs, Tailwind binary verified via SHA-256.
