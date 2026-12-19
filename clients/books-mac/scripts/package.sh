#!/usr/bin/env bash
set -euo pipefail

# 书箱（macOS 独立客户端）可重复构建、签名验证、DMG 打包与 MacBook 安装脚本。
# 红线（年轮 ref）：Mac Studio 只做编译、签名、打包和非界面单测，不在 Studio 安装或运行娱乐客户端。

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD_DIR="$PROJECT_DIR/build"
DERIVED_DATA="$BUILD_DIR/DerivedData"
STAGE_DIR="$BUILD_DIR/dmg-stage"

RUN_TESTS=0
BUILD_RELEASE=0
INSTALL_HOST=""

usage() {
  cat <<'EOF'
用法：
  bash clients/books-mac/scripts/package.sh [--test] [--release] [--install-macbook [ssh-host]]

选项：
  --test                  生成工程并运行 ShuxiMacTests（Debug，无签名，不启动正式包）
  --release               生成并构建 Apple Development 正式签名 Release 包，核验零内置密钥并生成 DMG
  --install-macbook HOST  把刚打好的签名 Release 书箱.app 同步到 MacBook /Applications（默认 ssh host: macbook）
EOF
}

if [[ $# -eq 0 ]]; then
  RUN_TESTS=1
  BUILD_RELEASE=1
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --test) RUN_TESTS=1; shift ;;
    --release) BUILD_RELEASE=1; shift ;;
    --install-macbook)
      BUILD_RELEASE=1
      if [[ $# -ge 2 && "$2" != --* ]]; then
        INSTALL_HOST="$2"; shift 2
      else
        INSTALL_HOST="macbook"; shift
      fi
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage >&2; exit 2 ;;
  esac
done

cd "$PROJECT_DIR"

if [[ ! -f Config/Secrets.xcconfig ]]; then
  cp Config/Secrets.example.xcconfig Config/Secrets.xcconfig
  echo "已按模板初始化 Config/Secrets.xcconfig（空密钥，仅走 Passkey）"
fi

echo "==> 生成 ShuxiMac.xcodeproj"
xcodegen generate

if [[ "$RUN_TESTS" -eq 1 ]]; then
  echo "==> 运行 ShuxiMacTests"
  xcodebuild \
    -project ShuxiMac.xcodeproj \
    -scheme ShuxiMac \
    -configuration Debug \
    -destination 'platform=macOS' \
    -derivedDataPath "$DERIVED_DATA" \
    CODE_SIGNING_ALLOWED=NO \
    test
fi

if [[ "$BUILD_RELEASE" -eq 1 ]]; then
  echo "==> 构建签名 Release 包"
  find "$DERIVED_DATA" -name '*.cstemp' -delete 2>/dev/null || true
  xcodebuild \
    -project ShuxiMac.xcodeproj \
    -scheme ShuxiMac \
    -configuration Release \
    -destination 'platform=macOS' \
    -derivedDataPath "$DERIVED_DATA" \
    build

  APP_PATH="$DERIVED_DATA/Build/Products/Release/书箱.app"
  [[ -d "$APP_PATH" ]] || { echo "未找到产物: $APP_PATH" >&2; exit 1; }

  echo "==> 核验签名与零内置密钥"
  codesign --verify --deep --strict --verbose=1 "$APP_PATH"
  API_KEY="$(/usr/libexec/PlistBuddy -c 'Print :HibiAPIKey' "$APP_PATH/Contents/Info.plist" 2>/dev/null || true)"
  API_KEY="$(printf '%s' "$API_KEY" | tr -d '[:space:]')"
  if [[ -n "$API_KEY" ]]; then
    echo "安全拦截：Release 包内检测到非空 HibiAPIKey，拒绝打包与分发！请清空 Config/Secrets.xcconfig 后重试。" >&2
    exit 1
  fi

  VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP_PATH/Contents/Info.plist")"
  BUILD_NUM="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$APP_PATH/Contents/Info.plist")"
  SERVER_URL="$(/usr/libexec/PlistBuddy -c 'Print :HibiServer' "$APP_PATH/Contents/Info.plist")"
  DMG_PATH="$BUILD_DIR/书箱-${VERSION}-${BUILD_NUM}.dmg"

  echo "==> 生成安装包 DMG: $DMG_PATH"
  rm -rf "$STAGE_DIR" "$DMG_PATH"
  mkdir -p "$STAGE_DIR"
  ditto "$APP_PATH" "$STAGE_DIR/书箱.app"
  ln -s /Applications "$STAGE_DIR/Applications"
  hdiutil create \
    -volname "书箱 ${VERSION}" \
    -srcfolder "$STAGE_DIR" \
    -ov \
    -format UDZO \
    "$DMG_PATH" >/dev/null
  rm -rf "$STAGE_DIR"

  SHA256="$(shasum -a 256 "$DMG_PATH" | awk '{print $1}')"
  DMG_SIZE="$(du -h "$DMG_PATH" | awk '{print $1}')"
  echo "产物摘要:"
  echo "  App     : $APP_PATH"
  echo "  Version : ${VERSION} (${BUILD_NUM})"
  echo "  Server  : ${SERVER_URL}"
  echo "  KeyLen  : 0"
  echo "  DMG     : $DMG_PATH (${DMG_SIZE})"
  echo "  SHA-256 : $SHA256"

  if [[ -n "$INSTALL_HOST" ]]; then
    echo "==> 同步至 ${INSTALL_HOST}:/Applications/书箱.app"
    ssh "$INSTALL_HOST" 'osascript -e "tell application \"书箱\" to quit" 2>/dev/null || true; sleep 1; pkill -x 书箱 2>/dev/null || true'
    rsync -a --delete "$APP_PATH/" "${INSTALL_HOST}:/Applications/书箱.app/"
    ssh "$INSTALL_HOST" 'codesign --verify --deep --strict /Applications/书箱.app && /usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" -c "Print :CFBundleVersion" /Applications/书箱.app/Contents/Info.plist && open -a /Applications/书箱.app && sleep 2 && pgrep -ax 书箱 && echo "securityagent=$(pgrep -x SecurityAgent || true)"'
  fi
fi
