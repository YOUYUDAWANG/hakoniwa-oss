# 箱庭 Mac 外壳

一个原生窗口装着线上的箱庭（https://hakoniwa.example.com）。界面全在网页里，外壳只补网页做不到的事：

- **全屏铺满刘海**：⌃⌘F 或菜单「显示 → 全屏（铺满刘海）」，网页里的全屏按钮（⌘⇧F）也接到这里。窗口缩放着盖住整块屏幕，菜单栏和 Dock 藏掉。网页顶栏收成刘海那么高的一条、拆到刘海左右两侧（左：歌词条 + 各页切换，贴刘海左缘；右：其余按钮，靠屏幕右缘）。外壳给网页 `--hk-shell-top`、`--hk-notch-left`、`--hk-notch-width` 和 `html.hk-shell-notch`，排版 CSS 在 `ShellWindowController.swift` 的 shim 里。
  系统自带的全屏不用：实测它在刘海屏上只给窗口刘海以下的高度（1312×822），硬撑进刘海那条会被压回去。代价是没有独立桌面、三指切不走、菜单栏碰顶也不出来（用户 2026-11-16 选了「只要铺满刘海」）。
- **无红绿灯窗口模式**（用户 2026-11-26 决定）：窗口模式下永久隐藏左上角红绿灯按钮，保留圆角、顶部拖拽条（双击缩放）以及全部窗口快捷键和菜单栏「窗口」动作（`⌘W` 收起、`⌘M` 最小化、`⌃⌘F` 全屏、`⌘Q` 退出）。
- **刘海播放器样式可切换**（用户 2026-11-16 可切换；2026-11-27 拍板默认「刘海两侧」）：刘海两侧（默认，不往下垂黑底或暗晕：刘海左边紧贴小封面与歌名/歌手、悬停出播控，刘海右边放单行滚动歌词）、左上角（普通款，不围着刘海）、浮字、薄纱、黑色垂落、耳夹、平时收起。在播放器上点右键选，或菜单「显示 → 刘海播放器样式」，⌥⌘S 轮换；选中的存在 UserDefaults `notchIslandStyle`（自动化测试模式下只存内存，不覆写本机偏好）。
- **刘海旁的浮字播放器**（用户 2026-11-16 选的「F 浮字」，效果图 `docs/mocks/notch-island-v4.html`）：铺刘海全屏、在放歌、不在听歌页时，围着刘海浮一块播放器，不垫黑：大封面；第一行歌名（无歌词时是歌手）、音波、上一首 / 播放暂停 / 下一首；第二行正在唱的那句（无歌词时是歌名）；第三行时间和进度线（可点跳转）。代码在 `Resources/shim.js`，只走标准接口：歌词和封面读网页顶栏歌词条，进度读页面的 `Audio`，控制走 `navigator.mediaSession` 的动作。
- **⌃⌥空格**：从任何地方叫出虹夏（打开整页对话 `#/space/talk`）；箱庭已在最前时再按一次收起。
- **原生模块框架（2026-11-29）**：`Sources/Modules/HKModule.swift` 定义统一可插拔 `HKNativeModule` 协议与 `HKModuleManager`，菜单「显示 → 原生模块」内可独立启停；首批接入两个模块：
  - **本机状态与网速（`SystemMonitorModule` + `HKSystemMetrics` + `HKTokenFlowMonitor`）**：Darwin 原生 64 位 `NET_RT_IFLIST2` 物理 `en*` 网卡测速 + IOKit `IOBlockStorageDriver` 64 位磁盘实时读写 IO + 异步只读 `magpie usage --csv --last 5m` 全引擎 Token 流速；菜单栏支持极窄双行网速（50pt）/ 含 CPU（78pt）/ 含 Token（96pt）；通过 `window.__hkShell.systemInfo` 向受信 HTTPS 箱庭网页按需提供完整本机电脑与 Token 流速快照。
  - **菜单栏图标收纳（`MenuBarVaultModule` + `HKMenuBarPrivate`）**：移植 MIT 开源 `stepn1k/CapyBar` 的 macOS 27 `MenuBarClientCore`（`MBAssessmentModeAssertion`）方案，勾选任意第三方 App 即可原生动画隐藏其菜单栏图标，支持一键「临时展开（12 秒自动收回）」与退出/崩溃自动恢复（Fail-Open）。
- 独立窗口和 Dock 图标；关窗口只是收起，⌘Q 退出。外站链接交给默认浏览器。
- **放映厅用 mpv 放**（2026-11-16 用户选了「内置 mpv」）：WKWebView 是 Safari 内核，一个 MKV 都放不了。网页（`cinema-view.js`）看到 `window.__hkShell.cinema` 就把开播交给外壳：`postMessage({cinema: {action: 'play', id, url, title, start, hasNext, subtitles}})`。外壳用 libmpv 的 OpenGL 渲染接口把画面画进一层盖在网页上的原生视图（`MPVCore.swift`、`CinemaPlayerView.swift`），每秒用 `window.__hkCinemaEvent({type: 'time', pos, dur, paused})` 报进度，看完、下一集、关掉也报回去，由网页写回 Emby、记观看记录。键：空格 / K 暂停，←→ 退进 10 秒（⇧ 30 秒），↑↓ 音量，F 全屏，C 换字幕，A 换音轨，N 下一集，M 静音，Esc 关。
  libmpv 用的是 Homebrew 装的（`brew install mpv`，`/opt/homebrew/lib/libmpv.2.dylib`），没打进包里，所以只在装了 mpv 的这台 Mac 上能用；`brew uninstall mpv` 会让 app 打不开。
- **原生看图（样板）**（2026-11-18 用户问「做成真正的 app 而不是套壳浏览器会不会更好」，随后说「做一版看看」）：进看图页（`#/space/gallery`）时不挂网页那一页，外壳盖上一层原生界面，给用户对比手感。照他的 PinPix 做：瀑布流（间距 4、圆角 12，图就是卡片），工具条是浮在图上的暖黑玻璃胶囊，往下滚收起；点开从格子放大铺满、关掉缩回格子；左右滑跟手翻页（多图作品一页页翻）、捏合缩放、放大后才取原图、下拉关闭；双击收藏（跟网页版的「双击收藏」设置走）、方向键移选框、按住空格预览松开回去、`/` 搜索、⌘± 和捏合调列数、`1` `2` `3` 换来源、`[` `]` 换分类、Esc 退回。
  数据全走箱庭现成的 `/api/gallery/*`，登录用网页窗口里那份会话（打开时把 cookie 拷给 URLSession）；图片磁盘缓存 2GB，在后台解码并直接缩到要显示的像素数。代码：`GalleryData.swift`（条目、接口、图片）、`GalleryView.swift`（网格和工具条）、`GalleryViewer.swift`（大图）；和网页的交接在 `shim.js`「看图交给外壳」一段：拦下去看图页的 hashchange，叫外壳盖上原生界面，关掉时地址退回原页。
  **第二版（同日）**：用户试了第一版说「主要是没有打磨过 动画太油腻拖沓 看图的话像是jhentai那样就挺成熟了」「看图的时候会黑屏一下 非常影响体验」「我觉得可能也多参考原生的photo应用 去用原生组件的话性能应该能很好」。改了：动画一律短、不回弹、不挡操作（`GalleryMotion`，时长和网页版的 `--dur-1/2`、`--ease-snappy` 对齐；有新操作进来，没走完的动画直接落定；收尾按时间落定，不等系统回调）；多图作品进连续阅读（`GalleryReader.swift`，读网页版那份 `reader_mode / reader_gap / reader_fit / reader_width`，默认左右连续），点左右三分之一翻页、点中间收放工具条，底下是页码和跳页滑杆；点开的过渡多留两帧、没载入的图先垫小图，不露黑底。还没做：底部缩略图条（JHenTai 和照片应用都有）、双页和右→左、自动翻页。
  **第三版（同日）**：预期「点开的时候还是黑 我觉得你不要自己造轮子 去找找开源项目」。点开黑的真因是过渡用的图层被系统排到黑底板下面（挪进最上层的视图里修掉，实测脚本有「点开中途必须看得到图」的回归）。然后把手写的部分换成现成的：图片下载、缓存、解码、动图播放用 [SDWebImage](https://github.com/SDWebImage/SDWebImage)（MIT，SwiftPM 依赖，见 `project.yml`）；pixiv 动图在大图里直接播（`SDAnimatedImageView`）；大图底下加缩略图条（`GalleryFilmstrip.swift`，系统的集合视图 + 流式布局 + 差量数据源）；网格的增删也交给系统的差量数据源。
  调研过的开源项目：[KeiPix](https://github.com/hosizoraru/KeiPix)（Apache-2.0，Mac 原生 pixiv 客户端）读了它的网格、阅读器、缩略图条：用的系统组件和这里是同一套（集合视图 + 自定义瀑布流布局、可缩放的滚动视图），但外面包着它自己的 SwiftUI 界面和数据模型，格子还是嵌 SwiftUI 的，整块搬过来不会更快，所以只照它的做法（差量数据源、缩略图条的结构、缩放倍数 2.25 / 上限 4）改，没有拷它的文件。FlowVision（GPL-3）、Pixiv-SwiftUI（AGPL-3）因许可不用；JHenTai、Pixes 是 Flutter，只参考操作方式。
  **第四版（同日，用户「可以，继续补功能」）**：作品菜单（网格里右键、大图里「更多」或按 I，是同一份系统菜单）：开头两行是标题和作者、尺寸、页数；收藏、相关作品（R）、下载到「下载」文件夹（D）、在浏览器里打开、拷贝链接、搜这个标签、屏蔽这件 / 作者 / 标签。工具条最右的设置按钮弹系统菜单：每行几张、隐藏 AI、显示敏感、角标、双击收藏、私密收藏、多图怎么看和页间距、已屏蔽的（点一下取消），都写进箱庭的 `gallery.prefs`，和网页版共用。pixiv 搜索结果页多一个「筛选」（匹配、排序、时间、最少收藏、不要 AI）。这些面板一律用 `NSMenu`，没有自己画。
  修了一个会崩的问题：换成 SDWebImage 后，加载被取消时它可能把完成回调叫不止一次，把同一个续体交了两次（快速切分类、点相关作品时必崩）。现在续体只交一次，实测脚本加了「载入中连着换分类」的回归。
  还没做：设成壁纸（网页版是页面里的回调，要网页那边留个口子）、回收站、双页和右→左、自动翻页；原生界面盖着时看不到网页顶栏，虹夏也收不到「正在看图」。
  **第五版（同日，用户「接着补剩下的」）**：我的图的回收站（作品菜单里「删除」，分类里多一个「已删除」，在里面「恢复」；走 `/api/gallery/trash`，只对 wall / draw 两种有效）；自动翻页（看多图时按 A，间隔在设置菜单里选）；一页一页翻的右到左；工具条左边多一个「去别的页」按钮：外壳读网页顶栏现在有哪些页，用系统菜单列出来，点了就关掉看图、替你点那一页（`showPagesMenu` / `leaveGallery`，shim 里配了 `galleryGone`）。
  当时还没做的设成壁纸、虹夏同看，见下面「和网页的交接」；双页仍没做。
  实测别拿真数据试删除：`trash:0` 没删成时紧跟的 `restore:0` 会恢复到别的图（2026-11-18 误恢复过用户早先删掉的一张，已用 `trash-local:` 放回）。
  **和网页的交接（2026-11-18，用户「接上」）**：箱庭网页那边加了 `static/space/gallery-native-proxy.js`——外壳带原生看图且开关开着时，网页的看图页换成一个代理，对网页外壳层和虹夏的看图会话还是同一套接口。于是：网页真的进到「看图」这一页（所在页面照常上报）；外壳把「他在看哪张」报给代理（`GalleryView.reportState` → `sendToGalleryProxy` → `window.__hkGalleryNative({type:'state'…})`），她的会话快照就是原生这边的状态；她下的指令（下一张、上一张、关掉、收藏、相关、列数、换来源、打开某张）由代理发 `{gallery:{action:'command', id, name, args}}` 过来，`GalleryView.perform` 做完回执；我的图里的壁纸可以「设成壁纸」，交给代理走网页那套挂壁纸。shim 里看网页有没有 `__hkGalleryNativeProxy` 记号：有就不再拦换页，没有（旧版网页）还是老办法。切「看图用原生界面」开关会重新载入网页（看图页是原生代理还是网页版是进页面时定的），会打断正在放的歌。
  **双页（2026-11-18，用户「做双页」）**：设置菜单「多图怎么看」里多了「双页」「双页（右到左，漫画）」和「双页时封面单独一页」，读写的还是网页版那几项（`reader_mode` 的 `double` / `double_rtl`、`reader_first_alone`）。分法和网页版阅读器一样：封面单独一摊（可关），之后两两一组；一摊算一张幻灯，`ZoomPage` 里两层图等高并排、合起来等比放进整页，缩放时一起缩。右到左时第一页在右边、左键是下一摊。页码显示成「2–3 / 12」。缩略图条只亮这一摊的第一页。
  **默认关着**：用户 2026-11-18 试过后的结论是「不如网页版」（点的按钮，还没说差在哪），看图照旧用网页版。菜单「显示 → 看图用原生界面」可以打开（存在 UserDefaults `nativeGallery`）；「前往 → 看图」⌘3。
  样板没做、要回网页版用的：多图阅读器的各种设置（照 JHenTai 那套）、动图播放、屏蔽作品 / 作者 / 标签的管理、回收站、设成壁纸、相关作品、搜索筛选、设置面板。原生界面盖着时网页顶栏看不到，换页要先退回（Esc 或左上角）。虹夏那边也收不到「正在看图」。
  实测：`scripts/test-gallery.sh`（开测试窗口真取图、点开、翻页、缩放、关掉）。实测指令见 `ShellWindowController.runGalleryTest` 和 `GalleryView.testCommand`。
  注意：应用名是中文，Swift 类的默认 ObjC 名带中文，`NSCollectionView` 初始化时把类名转 C 字符串会直接崩，所以它的子类都用 `@objc(HK…)` 起了英文名。

## 编译

```bash
xcodegen generate
xcodebuild -project Hakoniwa.xcodeproj -scheme Hakoniwa -configuration Release -derivedDataPath build -allowProvisioningUpdates build
```

## 登录（通行密钥）

网页窗口里用通行密钥，要两边都认这个 app：

1. app 带 `webcredentials:hakoniwa.example.com` 关联域名，用 Team  签名（需要这台 Mac 在开发者账号里登记过）；
2. 服务器的 `/.well-known/apple-app-site-association` 列上 `.org.hakoniwa.hakoniwa`。

只做临时签名（`CODE_SIGN_IDENTITY=- CODE_SIGN_ENTITLEMENTS=`）时窗口、全屏、快捷键都能用，但通行密钥会被系统直接拒绝。

2026-11-16 已登记这台 Mac（-allowProvisioningDeviceRegistration）并装到 /Applications/箱庭.app，通行密钥登录实测通过。
刚改完服务器文件后，本机要等 Apple 的缓存（app-site-association.cdn-apple.com）更新、再重装一次 app 才认；
被拒时系统日志里是 `is not associated with domain`（查日志用 `/usr/bin/log`，zsh 里的 `log` 是内建命令）。
