# 书箱 · Shuxi（macOS 独立客户端）

箱庭图书能力的独立 macOS 原生客户端（显示名「书箱」，Bundle ID：`example.com`，Team：``），与 iPhone 版「书箱」（`org.hakoniwa.shuxi`）共用同一箱庭书库、阅读进度、划线笔记与漫画书架，无需启动箱庭桌面端即可独立安装、独立登录、离线阅读与跨端续读。

## 目录与共享边界

- `Sources/App/`
  - `ShuxiMacApp.swift`：独立窗口入口、侧栏导航（书架 / 书城 / 笔记）、深链与文件拖入、全局听读控制条
  - `ShuxiMacDelegate.swift`：应用级退出（`⌘Q` / 注销）离线队列补传（最多等 2 秒，单次安全回复）
  - `MacSignInView.swift`：独立 Passkey 通行密钥与手动访问密钥登录，不依赖箱庭登录态
  - `MacTheme.swift`：暖纸浅色 / 暖黑深色视觉系统
- `Sources/Shelf/`
  - `MacShelfView.swift` / `MacShelfSupport.swift`：顶部「继续阅读」+ 普通书与在线漫画同层封面墙、已下载筛选、搜索、本地文件拖入（先存本机负 ID 副本，显式右键同步云端）
  - `MacBookstoreView.swift`：书城双模式（图书搜索+格式筛选 / 在线漫画三图源浏览与搜索）
  - `MacNotesView.swift`：跨书全局笔记工作台（颜色/书籍/关键词筛选、离线缓存兜底、原位编辑、Markdown 导出、点击直达原文 CFI/页码）
- `Sources/Reader/`
  - `MacEPUBReaderView.swift` / `MacEPUBReaderViewModel.swift` / `MacFoliateReaderController.swift` / `MacReaderWebView.swift`：随包同源 `foliate-js` + `books-core.js` + `reader-bridge.html`，支持日文竖排注音、横排中文、版心/字号/主题（`client="mac"` 独立设备偏好）、键盘/触控板翻页、离线优先查词、冲突横幅
  - `MacPDFReaderView.swift`：原生 `PDFKit`（单页/连续/双页对开、缩放、密码解锁、异步跨页搜索、`PDFOutline` 目录、跨端划线批注、扫描页识别 + Apple `Vision` 按需 OCR 识字查词）
  - `MacComicReaderView.swift`：原生 CBZ 与在线漫画统一阅读器（日漫右翻 RTL / 左开 / 双页对开含首页单页防奇数封面错位与宽图独显 / 条漫滚动、裁边、智能背景、按话离线下载与 Outbox 同步）
  - `MacBookTTSPlayer.swift` / `MacReaderAudioBar.swift`：原生 `AVAudioPlayer` + `MPNowPlayingInfoCenter` / `MPRemoteCommandCenter` + 离线 `AVSpeechSynthesizer` 兜底，支持跨章自动续播
  - `MacCoReadingSheet.swift`：页内「问小夏」共读抽屉（直连 `/api/chat/threads` SSE，携带书籍/章节/选段防剧透上下文）
- 复用的共享代码（不复制第二套）：
  - `clients/mac-shared/MacSessionKeychain.swift`（Data Protection Keychain + `LAContext.interactionNotAllowed = true`，日常使用零钥匙串弹窗）
  - `clients/books-ios/Sources/Core/*` 与 `clients/books-ios/Sources/Books/{BookModels,BookLocalStore,BookOfflineDictionary,BookOfflineEngine,BookTTSModels,ComicImagePipeline,MangaNativeStore,ReaderBridgeShared,ShuxiModel+Books}.swift`

## 深链与旧入口交接

- URL Scheme：`shuxi://`
  - `shuxi://shelf`：回到书架
  - `shuxi://books/{id}`（可选 `?cfi=...`）：打开指定书籍并可选直达原文锚点
  - `shuxi://listen/{id}`：打开指定书籍并起播原生听读
  - `shuxi://manga/{id}`：直接进入在线漫画原生阅读器
- 文档类型：支持从 Finder 打开或拖入 `.epub` / `.pdf` / `.cbz` / `.txt` / `.mobi` / `.azw3` / `.fb2`（先存本机副本，不静默上传）。
- 旧箱庭 Mac 客户端（`clients/mac`）：「前往」菜单已提供「书箱（独立客户端）」直达交接（未安装时回退网页版）；旧版「离线漫画下载（旧版）」保留以兼容原有 IndexedDB 下载。

## 账号隔离与凭据安全

- 每个「服务器 + 服务端身份」拥有独立命名空间 `~/Library/Application Support/ShuxiAccounts/<scope>/`（本机书、封面缓存、快照、进度队列、`Outbox.json`、`NativeManga/`）及独立钥匙串项。
- 正式 Release 包严禁内置访问密钥（`Config/Secrets.xcconfig` 中 `HIBI_API_KEY` 必须为空，`scripts/package.sh` 会做强制拦截）；Passkey 依赖服务端 `/.well-known/apple-app-site-association` 收录 `.example.com`（已上线）。

## 构建、测试、打包与分发

遵循 Mac Studio 工程边界（年轮 `ref`）：**Studio 只负责编译、签名、打包与单元测试，不在 Studio 安装或运行正式娱乐客户端；正式包只安装到 MacBook。**

```bash
# 仅跑单元测试（Debug，无签名）
bash clients/books-mac/scripts/package.sh --test

# 跑单元测试 + 生成 Apple Development 正式签名 Release 包与 DMG
bash clients/books-mac/scripts/package.sh --test --release

# 完整构建签名、生成 DMG 并同步安装到 MacBook /Applications/书箱.app
bash clients/books-mac/scripts/package.sh --test --release --install-macbook
```

生成的 DMG 位于 `clients/books-mac/build/书箱-<version>-<build>.dmg`（不进 Git）。
