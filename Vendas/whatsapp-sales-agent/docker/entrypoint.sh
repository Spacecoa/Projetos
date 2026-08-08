#!/usr/bin/env bash
# Entrypoint de produção: espera as dependências, aplica migrações e sobe a API.
set -euo pipefail

log() { printf '{"level":"INFO","service":"entrypoint","message":"%s"}\n' "$1"; }
fail() { printf '{"level":"ERROR","service":"entrypoint","message":"%s"}\n' "$1"; exit 1; }

wait_for() {
  local name="$1" host="$2" port="$3" attempts="${4:-30}"
  log "Aguardando ${name} em ${host}:${port}..."
  for ((i = 1; i <= attempts; i++)); do
    if python -c "
import socket, sys
s = socket.socket()
s.settimeout(2)
sys.exit(0 if s.connect_ex(('${host}', ${port})) == 0 else 1)
" 2>/dev/null; then
      log "${name} disponível"
      return 0
    fi
    sleep 2
  done
  fail "${name} indisponível após $((attempts * 2))s"
}

# Extrai host e porta da DATABASE_URL sem depender de ferramentas externas.
if [[ -n "${DATABASE_URL:-}" ]]; then
  DB_HOST=$(python -c "
from urllib.parse import urlparse
import os
print(urlparse(os.environ['DATABASE_URL']).hostname or 'localhost')
")
  DB_PORT=$(python -c "
from urllib.parse import urlparse
import os
print(urlparse(os.environ['DATABASE_URL']).port or 5432)
")
  wait_for "PostgreSQL" "$DB_HOST" "$DB_PORT"
fi

if [[ -n "${REDIS_URL:-}" ]]; then
  REDIS_HOST=$(python -c "
from urllib.parse import urlparse
import os
print(urlparse(os.environ['REDIS_URL']).hostname or 'localhost')
")
  REDIS_PORT=$(python -c "
from urllib.parse import urlparse
import os
print(urlparse(os.environ['REDIS_URL']).port or 6379)
")
  wait_for "Redis" "$REDIS_HOST" "$REDIS_PORT"
fi

if [[ "${RUN_MIGRATIONS:-true}" == "true" ]]; then
  log "Aplicando migrações do banco"
  alembic upgrade head || fail "Falha ao aplicar migrações"
  log "Migrações aplicadas"
fi

log "Iniciando: $*"
exec "$@"
