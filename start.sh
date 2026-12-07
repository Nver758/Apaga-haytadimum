#!/bin/sh
# Մեկ կոնտեյներում՝ web + worker (SQLite-ը և ֆայլերը նույն մշտական սկավառակի վրա են)։
set -e
python manage.py migrate
python manage.py worker &
WORKER_PID=$!
trap "kill $WORKER_PID" TERM INT
exec gunicorn -w ${WEB_CONCURRENCY:-3} --threads 4 -b 0.0.0.0:${PORT:-8000} --timeout 120 wsgi:app
