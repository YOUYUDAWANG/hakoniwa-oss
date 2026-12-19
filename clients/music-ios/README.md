# 音栖 · iPhone 播放摸底

## 构建

```sh
cd clients/music-ios
xcodegen generate
open Yinqi.xcodeproj
```

在 Xcode 选 `Yinqi` scheme 和接入的 iPhone。部署目标为 iOS 26.0，使用团队 `` 自动签名。首次真机登录需要箱庭站点的 Associated Domains 配置包含 `.org.hakoniwa.yinqi`，且 iPhone 已有该站点的通行密钥。`project.yml` 生成工程、Info.plist 和签名权限配置。

如果开发签名的包在登录时报 1004「not associated with domain」，请在 iPhone 的「设置 → 开发者」里打开「关联域名开发」（Associated Domains Development）。开启后重装一次 App。

模拟器单元测试：

```sh
xcodebuild -project Yinqi.xcodeproj -scheme Yinqi \
  -destination 'platform=iOS Simulator,name=iPhone 18 Pro' \
  -derivedDataPath /tmp/yinqi-derived-data CODE_SIGNING_ALLOWED=NO test
```

## 自动检查

在「音栖 → 自动检查」点「开始」，或在 Xcode 的运行参数里加 `-probe`，登录后会自动打开并开始一次。检查扫描至多 30 页随机曲目，FLAC、MP3、Opus、Ogg、M4A 各选两首，再让其中两首 FLAC 请求省流版。正常轮次按当前网络选择版本。需要比较常规版和省流版时，在 Wi-Fi 下运行。

每项从点歌起最多 45 秒。检查等待播放器起播和报告实际时长，跳到末尾前 8 秒，等待自然结束和下一首起播。每条结果显示跳转耗时。时长差超过 2 秒、无法按预期拖动、未自然结束或未进入下一首都会显示为未通过。缺少样本也会显示。检查结束或停止时恢复原队列和位置。

可在 Xcode 的 Devices and Simulators 里下载真机应用容器，打开 `AppData/Documents`：

- `probe.jsonl` 逐行记录解析、起播、缓冲、跳转、自然结束、中断、音频路由和前后台变化。`seekDone` 记录跳转落点（秒）和耗时（毫秒）。播放期间每 30 秒记录进度。5 MB 轮转到 `probe.previous.jsonl`。起播耗时以 AVPlayer 首次处于播放状态且播放头前进为判据。
- `probe-summary.json` 保存最近一次自动检查的结果、实际时长、实际音源版本，以及跳转、播完和切歌证据。

Wi-Fi 和移动网络各跑一轮，并手动验收锁屏和耳机控制、后台连续播放 30 分钟、来电恢复、AirPlay，以及和手机箱庭录音同时开启时的声音与蓝牙输出。看心跳的位置是否持续推进，输出端口是否从 A2DP 等立体声路径切到 HFP。
