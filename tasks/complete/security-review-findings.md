# Fix the findings of the security review of 2026-12-24

> All findings are closed on 2026-12-26. Before that date this card stayed out
> of the public repository.

The numbers are the numbers of the review. Keep them.

## Fix first

### 1. Anyone can avoid the anonymous search limit

- **Deployed on 2026-12-25.** `shared/ip.py` reads
  `CF-Connecting-IP`, then `REMOTE_ADDR`. It does not read `X-Forwarded-For`,
  because the caller controls the first address in that header.
- **Deployed on 2026-12-25.** `run_search` refuses an anonymous
  query longer than 500 characters before the parse. It does not refuse a long
  query from a signed-in reader or an API key: a long query can show a use case
  that we do not know. `SearchHistory.query` keeps the full text.
- **Deployed on 2026-12-25.** An address gets two failed
  searches a day, and the third is the last (`web/failed_searches.py`). Before,
  a query with no known keyword, or with a date outside the coverage, cost a
  Claude call and was not counted.
- **Deployed on 2026-12-25.** A limit counts an IPv6 /64
  network as one visitor, and that visitor gets 3 searches a day, not 10.
- **Deployed on 2026-12-25.** One call costs about 0.024 cents,
  not 6.5 cents: the parser uses `claude-haiku-5-5`, and the prompt does not
  have the word list.

### 2. Production has old packages

- **Problem.** The last build is from 2026-09-24. It has Django 5.2.17
  (estimated from the build date; the build log is gone). The fixed version is
  5.2.20. The nginx image `nginx:1.27-alpine` had its last update on
  2025-04-16. The VM image is `cos-stable-121-18867-652-12`.
- **Deployed on 2026-12-25.** The live image has Django 5.2.20.
- **Done on 2026-12-26.** The server has nginx 1.30.9 and the kernel 6.6.164.

### 3. The admin login has no attempt limit and no second factor

- **Deployed on 2026-12-25.** `code_chronicle/urls.py` sends
  the admin login through the allauth login page, which has a limit.
- The limit needs finding 6, which is also deployed.
- **Done on 2026-12-26.** Cloudflare Access protects `/admin` and the pages below
  it on `www` and `app`. The apex sends each request to `www`.

### 4. One API customer can stop the site

- **Deployed on 2026-12-25.** `apply_search_throttle` in
  `web/api/auth.py` slept for up to 20 seconds in the request, and Gunicorn has
  two sync workers. It now answers 429 with `Retry-After`, and the caller
  waits. The rule in `CLAUDE.md` has the new behaviour.

### 5. Third-party scripts have no integrity check

- **Deployed on 2026-12-25.** Alpine 3.17.6, htmx 1.9.10, KaTeX
  0.19.1 and pdf.js 5.4.149 come from `static/vendor/`. Before, public CDNs
  served them, and Alpine had a floating version (`3.x.x`).
- **Not planned: a Content Security Policy.** The user decided this on
  2026-12-25. A policy stops code that an attacker puts into a page. Each
  template that turns the escape off shows only building code text, and Django
  escapes the text that a visitor types. Examine this again if a page shows
  HTML that a visitor supplies.
- Google Fonts still supplies the fonts. A stylesheet cannot run a script.

## Fix next

### 6. All visitors share one login limit

- **Deployed on 2026-12-25.** `production.py` sets
  `ALLAUTH_TRUSTED_CLIENT_IP_HEADER = "CF-Connecting-IP"`, so each visitor has a
  separate count. Before, allauth saw `127.0.0.1` for every visitor.
- **Deployed on 2026-12-25.** The two workers share the counts
  in a file cache. A deploy clears the counts.

### 7. The web container can read every secret

- **Done on 2026-12-26.** The VM reads five secrets by name, and gets a 403 for
  `database_url_owner`. The deploy account of GitHub reads that secret and sends
  it to `scripts/migrate-as-owner.sh` on standard input. The app runs as the
  user `app`, not as root.
- A break-in to the app can still read the five secrets that the VM needs.

### 8. Builds are not repeatable

- **Deployed on 2026-12-25.** `requirements.lock` (the image)
  and `requirements-dev.lock` (CI) have the versions and the hashes. Each GitHub
  action has a commit SHA. CI checks the SHA-256 of the Tailwind binary.
- **`anthropic` moves to 2.22.0.** The full test suite passed with the locked
  packages, and one real parse call passed.
- The base image `python:3.12-slim` keeps its floating tag, so that each build
  gets the system updates.

### 9. Nothing reports new vulnerabilities

- **Deployed on 2026-12-25.** `.github/workflows/audit.yml`
  runs each Monday. It checks the two lockfiles with `pip-audit`, and the
  versions in `package.json` with `npm audit`.
- **Done.** The Dependabot alerts are on. Dependabot does not read the lockfiles,
  so only the audit workflow checks the exact Python versions. Keep the two.

### 10. `/api/event` accepts any event, with no limit

- **Deployed on 2026-12-25.** The endpoint accepts only
  `result_link_click` and `provision_version_view`. A context can have 4,000
  characters, and one address can send 300 events in an hour. Before, a customer
  could post `api_throttle` and stop the operator notice for that day.

### 11. The `SECRET_KEY` fallback is public

- **Deployed on 2026-12-25.** `production.py` stops the start
  when the key is empty or is the development key. The secret
  `django_secret_key` has an enabled version. The migration step of the deploy
  loads the same settings, so a bad key fails the deploy and the old container
  continues to serve.

## Next step

**State on 2026-12-26.** App commit `4120148` is live. The server upgrade stopped
the site for about 18 minutes: each gunicorn worker needed more than 30 seconds
to load the app. gunicorn now loads the app before it accepts requests.

After 07:10 UTC on 2026-12-26, make sure that the daily backup passed. It runs
as the user `app`.

## Done when

- Each finding is fixed and deployed, or the card says why it stays.
- A test covers findings 1, 3, 4, 6, 10 and 11.
