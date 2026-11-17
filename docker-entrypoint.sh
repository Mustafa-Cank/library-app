#!/bin/sh
set -e

# bring the database schema up to date (creates it on first run)
flask --app app migrate

# run any other command (for example `flask --app app seed`), else start the web server
if [ "$#" -gt 0 ]; then
    exec "$@"
fi

exec gunicorn --bind 0.0.0.0:8000 --workers "${GUNICORN_WORKERS:-3}" --access-logfile - "app:create_app()"
