#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
MOD_DIR="$ROOT_DIR/clients/mac/Sources/Modules"
TOOL_DIR="$ROOT_DIR/clients/mac/Tools/StudioProbe"
OUT_BIN="${1:-$HOME/.local/bin/hk-studio-probe}"

mkdir -p "$(dirname "$OUT_BIN")"
TMP_OBJ="$(mktemp /tmp/hk-sensors.XXXXXX.o)"
trap 'rm -f "$TMP_OBJ"' EXIT

clang -fobjc-arc -O2 -c "$MOD_DIR/HKHardwareSensors.m" -o "$TMP_OBJ"
swiftc -O \
  -import-objc-header "$MOD_DIR/HKHardwareSensors.h" \
  "$TOOL_DIR/main.swift" \
  "$TMP_OBJ" \
  -framework Foundation \
  -framework IOKit \
  -framework SystemConfiguration \
  -o "$OUT_BIN"

chmod +x "$OUT_BIN"
echo "Built $OUT_BIN"
