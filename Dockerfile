FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# postgresql-client-17 and age are for `manage.py backup_userdata` (the
# encrypted off-host backup, disaster-recovery-plan.md §7), which shells out to
# both. pg_dump's major version must match the server: Neon runs Postgres 17,
# and a pg_dump older than the server refuses to dump it. Pinned to 17 rather
# than the `postgresql-client` metapackage so a base-image change cannot move
# it silently. The base image is Debian Trixie, which carries both packages —
# no PGDG repository is needed.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential libpq-dev postgresql-client-17 age \
    && rm -rf /var/lib/apt/lists/*

# The exact versions and hashes, so two builds of one commit carry the same
# packages.  The project itself is not installed: manage.py and gunicorn both
# run from /app.  "Lock the dependencies" in CLAUDE.md says how to change this.
COPY requirements.lock /app/
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements.lock

COPY manage.py /app/
COPY code_chronicle /app/code_chronicle
# The eight packages, in dependency order.  A package missing here is one the
# image does not carry, and the failure is an ImportError at container boot.
COPY shared /app/shared
COPY data /app/data
COPY core /app/core
COPY accounts /app/accounts
COPY telemetry /app/telemetry
COPY corpus /app/corpus
COPY search /app/search
COPY web /app/web
COPY templates /app/templates
COPY static /app/static
COPY scripts/entrypoint.sh scripts/migrate-as-owner.sh /app/scripts/

RUN chmod +x /app/scripts/entrypoint.sh /app/scripts/migrate-as-owner.sh

ARG RELEASE_SHA=""
ENV DJANGO_SETTINGS_MODULE=code_chronicle.settings.production \
    RELEASE_SHA=${RELEASE_SHA}

# The app does not run as root.  It writes to three places: its home directory
# (gunicorn), /tmp, and staticfiles.  Docker gives a new, empty volume the owner
# of the directory below it.  A volume that exists keeps its owner, so the
# deploy workflow changes that one.
RUN useradd --system --create-home --uid 10001 app \
    && mkdir -p /app/staticfiles \
    && chown app:app /app/staticfiles

USER app

EXPOSE 8000

CMD ["/app/scripts/entrypoint.sh"]
