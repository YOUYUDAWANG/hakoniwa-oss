#!/usr/bin/env bash
# 无线编译、签名并安装「影厅」iOS 客户端到局域网已配对的 iPhone（无需插 USB 线）。
# 用法：
#   bash clients/cinema-ios/scripts/install-wireless.sh
#   bash clients/cinema-ios/scripts/install-wireless.sh --device <UDID> --configuration Debug
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IOS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BUNDLE_ID="org.hakoniwa.cinema"
APP_NAME="影厅.app"
CONFIGURATION="Release"
DEVICE_ID="${CINEMA_IOS_DEVICE:-}"
LAUNCH=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --device)
      DEVICE_ID="${2:?missing value for --device}"
      shift 2
      ;;
    --configuration)
      CONFIGURATION="${2:?missing value for --configuration}"
      shift 2
      ;;
    --no-launch)
      LAUNCH=0
      shift
      ;;
    -h|--help)
      sed -n '2,6p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 2
      ;;
  esac
done

TMP_JSON="$(mktemp /tmp/cinema-ios-devices.XXXXXX.json)"
# 复用固定 DerivedData 避免每次无线装机都全量重拉并重编 MPVKit / SDWebImage。
DERIVED_DATA="${CINEMA_IOS_DERIVED_DATA:-/tmp/hakoniwa-cinema-ios-dd}"
mkdir -p "$DERIVED_DATA"
cleanup() {
  rm -f "$TMP_JSON"
}
trap cleanup EXIT

if [[ -z "$DEVICE_ID" ]]; then
  xcrun devicectl list devices --json-output "$TMP_JSON" >/dev/null
  DEVICE_ID="$(python3 - "$TMP_JSON" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
devices = data.get("result", {}).get("devices", [])
candidates = []
for d in devices:
    hw = d.get("hardwareProperties", {})
    conn = d.get("connectionProperties", {})
    if hw.get("reality") != "physical" or hw.get("platform") != "iOS":
        continue
    if conn.get("pairingState") != "paired":
        continue
    udid = hw.get("udid") or d.get("identifier")
    if not udid:
        continue
    score = 0
    if conn.get("tunnelState") == "connected":
        score += 10
    if hw.get("deviceType") == "iPhone":
        score += 5
    candidates.append((score, udid, d.get("deviceProperties", {}).get("name", ""), conn.get("transportType", "")))
candidates.sort(reverse=True)
if candidates:
    print(candidates[0][1])
PY
)"
fi

if [[ -z "$DEVICE_ID" ]]; then
  echo "未找到局域网内已配对的实体 iPhone，请确认手机与 Mac Studio 在同一 Wi-Fi 下。" >&2
  exit 1
fi

echo "==> 目标设备: $DEVICE_ID ($CONFIGURATION)"
cd "$IOS_DIR"

if command -v xcodegen >/dev/null 2>&1; then
  echo "==> 重新生成 CinemaIOS.xcodeproj"
  xcodegen generate >/dev/null
fi

echo "==> 编译并签名 $APP_NAME"
xcodebuild \
  -project CinemaIOS.xcodeproj \
  -scheme CinemaIOS \
  -configuration "$CONFIGURATION" \
  -destination "id=$DEVICE_ID" \
  -derivedDataPath "$DERIVED_DATA" \
  -allowProvisioningUpdates \
  build

APP_PATH="$DERIVED_DATA/Build/Products/${CONFIGURATION}-iphoneos/${APP_NAME}"
if [[ ! -d "$APP_PATH" ]]; then
  echo "构建产物不存在: $APP_PATH" >&2
  exit 1
fi

echo "==> 无线推送安装到 iPhone..."
xcrun devicectl device install app --device "$DEVICE_ID" "$APP_PATH"

if [[ "$LAUNCH" -eq 1 ]]; then
  echo "==> 尝试拉起 $BUNDLE_ID..."
  if ! xcrun devicectl device process launch --device "$DEVICE_ID" "$BUNDLE_ID" 2>/dev/null; then
    echo "安装已成功。若手机当前处于锁屏状态，解锁后直接在桌面打开「影厅」即可。"
  fi
fi
