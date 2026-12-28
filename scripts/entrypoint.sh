#!/usr/bin/env sh
set -e

python manage.py migrate --noinput
# Skip the Tailwind build *source* (input.css): it's the v4 CLI entrypoint
# (`@import "tailwindcss"; @config ...`), not a servable asset. The served
# file is the built tailwind.css. Without --ignore, ManifestStaticFilesStorage
# post-processing tries to resolve `@import "tailwindcss"` as `css/tailwindcss`,
# fails with ValueError, and collectstatic exits non-zero (set -e kills boot).
python manage.py collectstatic --noinput --ignore input.css
# Bump the corpus stamp that web.http_cache serves as Last-Modified.  A
# deploy can change how a provision renders without changing the data, and
# without this the read surfaces would answer 304 and keep serving the
# markup of the previous image.  The command is idempotent and safe on an
# empty corpus; a re-crawl after a restart costs less than stale legal text.
python manage.py refresh_corpus_currency

# --preload loads the app one time, in the master, where no timeout applies.
# See code_chronicle/wsgi.py.  --timeout (45s) sits above the single 10s
# Anthropic parse timeout (ANTHROPIC_MAX_RETRIES=0) and below nginx's default
# 60s proxy_read_timeout so stalled calls return a clean error, not SIGKILL.
exec gunicorn code_chronicle.wsgi:application \
  --preload \
  --bind "${GUNICORN_BIND:-127.0.0.1:8000}" \
  --workers "${GUNICORN_WORKERS:-2}" \
  --timeout "${GUNICORN_TIMEOUT:-45}" \
  --graceful-timeout "${GUNICORN_GRACEFUL_TIMEOUT:-30}" \
  --max-requests "${GUNICORN_MAX_REQUESTS:-1000}" \
  --max-requests-jitter "${GUNICORN_MAX_REQUESTS_JITTER:-100}" \
  --access-logfile - \
  --error-logfile -
