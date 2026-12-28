"""
WSGI config for code_chronicle project.
"""
import os

from django.core.wsgi import get_wsgi_application
from django.db import connections
from django.urls import get_resolver

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'code_chronicle.settings.production')

application = get_wsgi_application()

# Django loads the URLs, and with them every view, on the first request.  On a
# cold production VM that load took longer than the gunicorn timeout, so each
# worker was stopped and the site stayed down.  Load them here instead: with
# `--preload` this runs one time, before gunicorn accepts a request.
_ = get_resolver().url_patterns

# This runs before gunicorn makes its workers.  If the load above opened a
# database connection, each worker would get the same one, and their queries
# would mix.  Close it, so that each worker opens its own.
connections.close_all()
