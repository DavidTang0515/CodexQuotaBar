#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_BUNDLE="$ROOT_DIR/native/build/CodexQuotaBar.app"

"$ROOT_DIR/script/build.sh" >/dev/null

/usr/bin/open -a "$APP_BUNDLE"
