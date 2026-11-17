#!/bin/sh
set -e

# bring the database schema up to date (creates it on first run)
flask --app app migrate

# run any other command (for example `flask --app app seed`), else start the web server
if [ "$#" -gt 0 ]; then
    exec "$@"
fi

# no access log by default: reset and verification links put one-time tokens in the path
access_log=""
if [ "${ACCESS_LOG:-0}" = "1" ]; then
    access_log="--access-logfile -"
fi

# $access_log is unquoted on purpose, so it is either two words or nothing
exec gunicorn --bind 0.0.0.0:8000 --workers "${GUNICORN_WORKERS:-3}" $access_log "app:create_app()"
