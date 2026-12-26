#!/usr/bin/env sh
# Run the migrations as the database owner.
#
# The owner connection string comes on standard input, never as an argument: an
# argument shows in the process list, the shell history and the CI log.
# `_get_secret` in production.py reads DATABASE_URL_OWNER from the environment
# before it asks Secret Manager, so the server needs no access to the secret.
set -eu

# `read` fails on a last line with no newline, although it read the value.
IFS= read -r DATABASE_URL_OWNER || [ -n "$DATABASE_URL_OWNER" ] || {
  echo "No connection string came on standard input." >&2
  exit 1
}
[ -n "$DATABASE_URL_OWNER" ] || { echo "The connection string is empty." >&2; exit 1; }

export DATABASE_URL_OWNER
export DATABASE_URL_SECRET_ID=database_url_owner
exec python manage.py migrate --noinput
