#!/bin/sh
set -eu

export IMPORTDOC_LLM_PROVIDER=offline
unset BIOTURING_API_KEY
export OMP_THREAD_LIMIT=1

if [ "${1:-}" = worker ]; then
    until curl -fsS http://127.0.0.1:8012/api/v1/health >/dev/null 2>&1; do
        sleep 1
    done
    exec python -m app.worker
fi

if [ -f /etc/secrets/importdoc-archive.json ]; then
    install -d -m 0700 -o www-data -g www-data /run/importdoc
    install -m 0400 -o www-data -g www-data /etc/secrets/importdoc-archive.json /run/importdoc/importdoc-archive.json
fi

# The first Render deployment pinned the shared worker limit to one.
export MAX_PARALLEL_DOCUMENTS="${RENDER_MAX_PARALLEL_DOCUMENTS:-2}"
export LLM_REQUEST_TIMEOUT_SECONDS="${LLM_REQUEST_TIMEOUT_SECONDS:-100}"
export LLM_CLASSIFICATION_TIMEOUT_SECONDS="${LLM_CLASSIFICATION_TIMEOUT_SECONDS:-90}"
export DOCUMENT_EXTRACTION_SECONDS_PER_PAGE="${DOCUMENT_EXTRACTION_SECONDS_PER_PAGE:-120}"

port=${PORT:-10000}
case "$port" in
    *[!0-9]*) exit 1 ;;
esac
revision=${RENDER_GIT_COMMIT:-local}
case "$revision" in
    *[!0-9a-f]*) revision=local ;;
esac

sed -e 's/server backend:8012;/server 127.0.0.1:8012;/' \
    -e "s/listen 80;/listen ${port};/" \
    -e "s/listen \[::\]:80;/listen [::]:${port};/" \
    -e "/location = \/healthz {/,/^    }/c\    location = /healthz {\n        add_header X-ImportDoc-Revision ${revision};\n        proxy_pass http://backend/api/v1/health;\n    }" \
    /etc/importdoc-nginx.conf > /etc/nginx/conf.d/importdoc.conf

nginx -t
exec supervisord -n -c /etc/importdoc-supervisor.conf
