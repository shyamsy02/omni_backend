#!/usr/bin/env bash
# Runs Celery Worker and Beat simultaneously on Windows (Git Bash)

trap 'kill $(jobs -p) 2>/dev/null' EXIT INT TERM

celery -A app.tasks.celery_app.celery beat --loglevel=info &
celery -A app.tasks.celery_app.celery worker --loglevel=info -P solo
