#!/usr/bin/env bash
# Web-ը և worker-ը գործարկվում են նույն սկավառակն օգտագործող մեկ ծառայությունում։
set -euo pipefail
cd "$(dirname "$0")"

# Կրկնակի գործարկումը պահպանում է արդեն խմբագրված տվյալները։
python manage.py init

if [[ -n "${ADMIN_EMAIL:-}" && -n "${ADMIN_PASSWORD:-}" ]]; then
    python manage.py create-admin "$ADMIN_EMAIL" --if-empty
fi

python manage.py worker &
worker_pid=$!

gunicorn -w "${WEB_CONCURRENCY:-1}" --threads 4 \
    -b "0.0.0.0:${PORT:-8000}" --timeout 120 wsgi:app &
web_pid=$!

cleanup() {
    trap - EXIT
    kill -TERM "$worker_pid" "$web_pid" 2>/dev/null || true
    wait "$worker_pid" "$web_pid" 2>/dev/null || true
}

trap cleanup EXIT
trap 'exit 0' TERM INT
wait -n "$worker_pid" "$web_pid"
