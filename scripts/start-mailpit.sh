#!/usr/bin/env bash
# Start Mailpit, a free open-source SMTP + POP3 test server.
# It captures mail locally; nothing is delivered to the internet.
#
#   ./scripts/start-mailpit.sh            # foreground
#   ./scripts/start-mailpit.sh --daemon   # background, log in .tools/mailpit.log
#
# Web inbox:  http://127.0.0.1:8025
# SMTP:       127.0.0.1:1025  (no TLS, any user)
# POP3:       127.0.0.1:1110  (user: sales, password: localdev)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLS="$ROOT/.tools"
BIN="$TOOLS/mailpit"
VERSION="v1.35.1"
ARCH="$(uname -m)"

mkdir -p "$TOOLS"

if [[ ! -x "$BIN" ]]; then
  case "$ARCH" in
    x86_64|amd64) ASSET="mailpit-linux-amd64.tar.gz" ;;
    aarch64|arm64) ASSET="mailpit-linux-arm64.tar.gz" ;;
    *) echo "Unsupported architecture: $ARCH" >&2; exit 1 ;;
  esac
  echo "Downloading Mailpit $VERSION ($ASSET)…"
  tmp="$(mktemp -d)"
  curl -fsSL "https://github.com/axllent/mailpit/releases/download/$VERSION/$ASSET" -o "$tmp/mailpit.tar.gz"
  tar -xzf "$tmp/mailpit.tar.gz" -C "$tmp"
  mv "$tmp/mailpit" "$BIN"
  chmod +x "$BIN"
  rm -rf "$tmp"
  echo "Installed $BIN"
fi

export MP_POP3_AUTH="sales:localdev"
export MP_DATABASE="$TOOLS/mailpit.db"
export MP_SMTP_AUTH_ACCEPT_ANY=1
export MP_SMTP_AUTH_ALLOW_INSECURE=1

ARGS=(
  --listen "127.0.0.1:${MAILPIT_UI_PORT:-8025}"
  --smtp "127.0.0.1:${MAILPIT_SMTP_PORT:-1025}"
  --pop3 "127.0.0.1:${MAILPIT_POP3_PORT:-1110}"
)

if [[ "${1:-}" == "--daemon" ]]; then
  if curl -fsS "http://127.0.0.1:${MAILPIT_UI_PORT:-8025}/api/v1/info" >/dev/null 2>&1; then
    echo "Mailpit is already running on port ${MAILPIT_UI_PORT:-8025}."
    exit 0
  fi
  nohup "$BIN" "${ARGS[@]}" >"$TOOLS/mailpit.log" 2>&1 &
  echo $! >"$TOOLS/mailpit.pid"
  sleep 1
  if curl -fsS "http://127.0.0.1:${MAILPIT_UI_PORT:-8025}/api/v1/info" >/dev/null 2>&1; then
    echo "Mailpit running: http://127.0.0.1:${MAILPIT_UI_PORT:-8025}"
  else
    echo "Mailpit did not start; see $TOOLS/mailpit.log" >&2
    exit 1
  fi
else
  exec "$BIN" "${ARGS[@]}"
fi
