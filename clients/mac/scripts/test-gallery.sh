#!/bin/bash
# 原生看图的冒烟实测：开一个测试窗口（用本机已登录的箱庭会话），真的取图、点开、翻页、缩放、关掉，核对结果。
# 用法：先编 Debug 版，再跑 scripts/test-gallery.sh。会弹出一个箱庭窗口约 40 秒，不动正在用的那个。
# 不测收藏：那会真的写进 pixiv / 拼趣账号。
set -euo pipefail
cd "$(dirname "$0")/.."
APP="build/Build/Products/Debug/箱庭.app/Contents/MacOS/箱庭"
[ -x "$APP" ] || { echo "先编 Debug 版：xcodebuild -project Hakoniwa.xcodeproj -scheme Hakoniwa -configuration Debug -derivedDataPath build build"; exit 2; }
LOG="$(mktemp -t hakoniwa-gallery-test)"
MID="$(mktemp -t hakoniwa-gallery-mid).png"   # 点开动画中途的一帧
# 多图连续阅读要 pixiv 的图才测得到；测完把你上次停的来源换回去
WAS="$(defaults read org.hakoniwa.hakoniwa galleryNativeSource 2>/dev/null || echo pixiv)"
STEPS="js:location.hash='#/space/gallery';wait:5;source:pixiv;wait:6;state"
# 回归：图片还在载入时连着换分类（大量加载被取消），不能崩（2026-11-18 换图片库后崩过）
STEPS+=";delay:0.15;cat:follow;cat:ranking;cat:recommended;cat:ranking;cat:recommended;delay:0.4;wait:5;state"
STEPS+=";delay:0.05;open-single;shot:$MID;delay:0.4;wait:1;viewer:state;viewer:zoom;wait:1.3;viewer:state;viewer:unzoom;wait:0.5"  # 单图：点开、放大取原图
STEPS+=";viewer:next;viewer:next;viewer:next;wait:0.6;viewer:state;viewer:pull-down;wait:0.8;state"   # 连按三下不被动画卡住、下拉关闭
STEPS+=";open-multi;wait:1.2;viewer:state;viewer:next;wait:0.5;viewer:state;viewer:slider=1;wait:0.4;viewer:state;viewer:film=2;wait:0.5;viewer:state;viewer:film=1;wait:0.4"  # 多图：连续阅读、翻页、滑杆和缩略图条跳页
STEPS+=";click:1100,400;wait:0.5;viewer:state;key:53;wait:0.8;state"                                  # 点右边三分之一翻页，Esc 关
STEPS+=";key:125;key:49;wait:0.8;viewer:state;keyup:49;wait:0.8;state"                                # 按住空格预览，松开回去
STEPS+=";full;wait:1.5;full;wait:1.5;source:$WAS;wait:0.5;key:53;wait:1.5;state;js:location.hash;quit" # 切全屏后 Esc 仍能退回原页
# 原生看图默认关着，实测时用启动参数临时打开（不改本机存的开关）
HAKONIWA_TEST_LOG="$LOG" HAKONIWA_TEST_GALLERY="$STEPS" "$APP" -nativeGallery YES >/dev/null 2>&1 || true
cut -c27- "$LOG"
fail=0
check() { if grep -Eq "$2" "$LOG"; then echo "✓ $1"; else echo "✗ $1"; fail=1; fi; }
check "载入中连着换分类不崩，最后还取得到图" "cat:recommended → ok"
if [ "$(grep -c "state → source=pixiv cat=recommended items=[1-9]" "$LOG")" -lt 2 ]; then echo "✗ 连着换分类之后没再取到图（多半是崩了）"; fail=1; fi
check "从网页进看图换成原生并取到图" "state → source=pixiv cat=[a-z:0-9]+ items=[1-9]"
check "点开单图" "viewer:state → item=[0-9]+ page=0 image=[0-9]+x[0-9]+ mag=1.0 mode=单页"
check "放大后换成原图" "mag=2.5 mode=单页"
check "动画到点落定、不留尾巴" "chrome=(true|false) pending=false"
if grep -q "pending=true" "$LOG"; then echo "✗ 有动画没落定"; fail=1; fi
check "多图进连续阅读" "page=0 image=[0-9]+x[0-9]+ mag=1.0 mode=(左右|上下)连续"
check "连续阅读里翻到下一页（按键、点右侧）" "page=1 image=[0-9]+x[0-9]+ mag=1.0 mode=(左右|上下)连续"
check "点缩略图条跳到那一页" "page=1 .*缩略图 [0-9]+ 张 当前第 2 张"
check "下拉关闭、Esc、空格预览松开都回到网格" "viewer=无"
check "关掉后看图收起" "state → 看图没开"
check "地址退回原来那页" "js #/space/(desk|talk|music)?"
# 回归：点开的动画中途不能是黑的（2026-11-18 过渡用的图被排到黑底下面，中途整屏全黑，那一帧的 PNG 只有几十 KB）
MIDSIZE=$(stat -f %z "$MID" 2>/dev/null || echo 0)
if [ "$MIDSIZE" -gt 400000 ]; then echo "✓ 点开的中途看得到图（${MIDSIZE} 字节）"; else echo "✗ 点开的中途是黑的（${MIDSIZE} 字节）"; fail=1; fi
rm -f "$LOG" "$MID"
exit $fail
