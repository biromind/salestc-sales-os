#!/usr/bin/env bash
# Run the dashboard against a local Mailpit test inbox.
# Starts Mailpit if needed, loads .env.local-mail, and serves on port 8788.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/.env.local-mail"

if [[ ! -f "$ENV_FILE" ]]; then
  cp "$ROOT/scripts/local-mail.env.example" "$ENV_FILE"
  echo "Created $ENV_FILE from the example."
fi

"$ROOT/scripts/start-mailpit.sh" --daemon

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

export SALES_DB="${SALES_DB:-data/sales-local-mail.db}"
PORT="${LOCAL_MAIL_APP_PORT:-8788}"

if [[ ! -f "$ROOT/$SALES_DB" && "$SALES_DB" != /* ]]; then
  SALES_DB="$SALES_DB" python3 "$ROOT/app.py" initdb --demo >/dev/null
  echo "Created a separate demo database at $SALES_DB."
fi

echo "Dashboard: http://127.0.0.1:$PORT  (test inbox: http://127.0.0.1:${MAILPIT_UI_PORT:-8025})"
exec python3 "$ROOT/app.py" serve --port "$PORT"
