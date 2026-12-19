# 箱庭 · iPhone & Apple Watch

这是箱庭的手机与手表客户端（底层签名与工程 Target 名保留 `Hibi` / `org.hakoniwa.hibi`，以保护真机已授健康权限与通行密钥）。打开先看现在有什么要盯的、虹夏在做什么、哪些事要你定；可以跟虹夏说，也可以记一笔。

- 手表（Apple Watch Ultra 2）与手机按 10 分钟切段录音（16kHz 单声道 32kbps AAC `.m4a`），支持 Ultra 2 操作按钮一键开启采集或标记重点片段。
- 手机收到录音后先用本机 Apple Neural Engine（`SoundAnalysis`）离线滤除纯静音与无人声片段；有人声或打星标的片段加密直传「箱庭」并自动归档谷歌网盘，手机本地缓存默认保留 7 天。
- 「箱庭」感官接口：`POST /api/connectors/voice-audio`（原音片段上传）、`GET /api/connectors/voice-status`（今日采集与网盘归档状态）、`POST /api/connectors/day-log`（到访地点）、`POST /api/connectors/apple-health`（健康 54 项）。

## 替我盯着

在主对话说「替我盯这笔退款，周五还没到账再叫我」。告诉虹夏等什么、什么时候看；有关联邮件、流水号或交付编号就一并给她。在「后台动态 → 定时回看与跟进」可以看她记下的条件和时间，不需要让手机一直开着。

这是到期核对，不是实时监控。虹夏用箱庭已经收到的记录找凭据，不会自动登录银行或替你催人。有对应的凭据且内容符合才结案；没找到、数据没同步或没有可靠的关联编号，就回来告诉你没能确认。你可以在原对话里改期、取消或亲口确认。

## 开发

```bash
cp Config/Secrets.example.xcconfig Config/Secrets.xcconfig   # 填 HIBI_API_KEY
xcodegen generate
open Hibi.xcodeproj
```

手表端用低功耗后台会话（不读心率、不写假运动记录）保持随身录音运行，仅供自用。

## 改界面后怎么看效果

改手机或手表的界面，要在模拟器里摆出样例数据实际截图看过再说改好了。

手机（用样例数据把台面、对话、设置各种状态摆一遍；平时跑测试这条直接通过、什么都不做）：

```bash
TEST_RUNNER_HK_SHOT_DIR=/tmp/shots \
TEST_RUNNER_HK_WALL_DIR="$(git rev-parse --show-toplevel)/hakoniwa/static/nijika" \
xcodebuild test -project Hibi.xcodeproj -scheme Hibi \
  -destination 'platform=iOS Simulator,name=iPhone 17' \
  -only-testing:HibiTests/DesignShotTests CODE_SIGNING_ALLOWED=NO
```

每摆好一页会在目录里写一个 `<名字>.ready`；另开一个脚本看到它就 `xcrun simctl io <设备> screenshot`，再写 `<名字>.done`，截到的是带状态栏的真画面。没有脚本守着时会自己存一张不带状态栏的 `<名字>-view.png`。要看大字号：先 `xcrun simctl ui <设备> content_size extra-extra-extra-large`。

手表（调试版认这几个环境变量，不碰麦克风）：

```bash
SIMCTL_CHILD_HK_STATE=rec,mark,sched SIMCTL_CHILD_HK_TIME=10:06 SIMCTL_CHILD_HK_BATT=88 \
xcrun simctl launch <手表模拟器> org.hakoniwa.hibi.watchkitapp -watch.faceStyle 1
xcrun simctl io <手表模拟器> screenshot --mask=alpha face.png   # 带真实的屏幕圆角
```

`HK_STATE` 里可以写 `idle`、`rec`（在运行）、`mark`（已标记）、`pend`（有待传）、`warn`（要看一眼）、`err`、`sched`（有下一个日程）；`HK_TAB=1` 直接开第二页，`HK_AOD=1` 看息屏的样子，`HK_WIDGETS=1` 把系统表盘上的小组件各种状态摆出来。Ultra 2 的屏幕四角是很大的圆角：角上的东西离左右边至少 18pt、离上下边至少 22pt。
