# 看图 · Hakoniwa Gallery（macOS 独立版）

独立 macOS 看图客户端（显示名「看图」，Bundle ID：`org.hakoniwa.gallery`，Team：``），复用原箱庭 Mac 壳中拆出的原生看图核心（瀑布流、全屏鉴赏、详情页、胶片条、连续阅读器、SDWebImage），同时保持旧 Mac 壳（`clients/mac`）里的看图入口完整可用。

## 目录结构

- `Shared/`：独立「看图」与旧箱庭 Mac 壳共同编译的共享核心（零 WebKit、零 `ShellNavTab`）
  - `GalleryAuth.swift`：认证会话契约（支持 Passkey `hk_session` 与 OIDC `hk_oidc_session`，严格同源隔离）
  - `GalleryData.swift`：数据模型、混排整理、偏好、`GalleryAPI`、`GalleryImages`（SDWebImage + `hk-img://` 永久缓存）、`GalleryMotion`、`GalleryTheme`
  - `GalleryView.swift`：瀑布流网格与悬浮胶囊工具条（4 固定顶栏标签：全部/壁纸/画作/曲绘），支持 `.embeddedShell` / `.standalone` 两种顶栏模式
  - `GalleryViewer.swift`：全屏大图、缩放、动图播放、手势关闭
  - `GalleryDetail.swift`：作品详情页、标签与作者作品流
  - `GalleryFilmstrip.swift`：多图底部缩略图胶片条
  - `GalleryReader.swift`：多图连续阅读器
- `Sources/App/`：独立 App 入口、原生菜单栏与主窗口控制器
- `Sources/Core/`：
  - `GalleryKeychain.swift`：macOS Keychain 会话持久化（Service `org.hakoniwa.gallery`）与可替换存储协议
  - `GalleryAuthManager.swift`：Passkey（`/api/auth/login/options` + `ASAuthorization` + `/api/auth/login/verify`）与零 WebKit OIDC（`ASWebAuthenticationSession` + `/api/auth/oidc/login?native_scheme=hkgallery` → `hkgallery://auth/oidc?code=...` → `POST /api/auth/oidc/native-exchange`）真实认证管理器
  - `GalleryAuthWindowController.swift`：独立箱庭账号登录与状态面板
  - `GalleryWallCatalog.swift`：零 WebKit 壁纸目录加载器（`JavaScriptCore` 直读前端单一真源 `os-skin.js` + `wallpaper-data.js`，313 张、7 主题，远端优先 + 打包真源离线兜底）
  - `MangaModels.swift` / `MangaAPIClient.swift`：原生漫画数据模型与 `/api/books/manga/` 客户端（复用同源会话 Cookie，显式处理 401/403）
  - `MangaOfflineStore.swift`：原生本机离线存储与下载调度器（`Application Support/org.hakoniwa.gallery/MangaOffline/entries/<book>_<chapter>/` 存页图与 `manifest.json`，页图先落盘再原子推进 `saved`，严格维持「停止即连续前缀」与重启自检）
  - `MangaLibraryStore.swift`：本地书架缓存、阅读进度/书签/收藏持久化与待同步队列，联网按 `progress.at` 时间戳合并 `/api/books/manga/shelf`
- `Sources/Windows/`：
  - `MangaWindowController.swift`：原生漫画书架、本机离线视图、三图源发现与作品详情/章节下载管理窗口（零 WebKit）
  - `MangaReaderView.swift`：全幅原生漫画阅读器（复用 `Shared/GalleryReader.swift` 的 `ReaderStrip`，支持连续纵向/连续横向/一页一屏、缩放、键盘翻页 `←→`/空格/`PgUp`/`PgDn`/书签/亮度与离线前缀阅读）
- `Tests/`：
  - `GalleryMacTests.swift` / `MangaTests.swift`：无宿主逻辑单元测试（不启动 `GalleryMac.app`）

## 离线数据迁移说明

- 旧箱庭 Mac 壳（`clients/mac` 的 `MangaWindow.swift`）将离线漫画保存在 `WKWebView` 的 IndexedDB（库名 `hk.manga.offline`）中。
- 独立「看图」为保证零 WebKit 边界，使用独立的原生目录存储（`~/Library/Application Support/org.hakoniwa.gallery/MangaOffline`），**不会自动读取或迁移旧壳 IndexedDB 中的已下载漫画**；旧壳入口继续保持可用，独立版可按章节重新下载。

## 里程碑边界

- **M1（已完成）**：独立工程骨架 + 共享核心拆出 + 去壳依赖 + 独立顶栏 + 登录接口桩 + 本机漫画占位，保证双工程可编译。
- **M2（已完成）**：以 Passkey / 零 WebKit OIDC（`ASWebAuthenticationSession` + Pocket ID）+ Keychain 替换 `GalleryAuthStub`；零 WebKit 挂载 313 张、7 主题壁纸单一真源（直连换链 + OCI 回退 + `hk-img://wall:*` 永久缓存）；服务端 AASA 已收录 `.org.hakoniwa.gallery`；双工程构建与无宿主单测通过。（Apple Developer Profile 签名分发与 MacBook 真机验收待后续执行。）
- **M3（已完成 · 待 MacBook 真机验收）**：
  - **已完成**：移除 `MangaPlaceholderWindow.swift`，落地全原生漫画书架（`/api/books/manga/shelf` + 离线筛选 + 三图源发现）、作品详情与章节级离线下载/暂停/续传/删除（连续前缀语义 + 崩溃自检）、复用 `ReaderStrip` 的原生阅读器（缩放、键盘翻页 `←→`/空格/`PgUp`/`PgDn`、亮度、书签、本地与服务端进度同步）、`applyTheme` 深浅主题联动、以及无宿主单元测试覆盖。
  - **未覆盖 / 待后续**：MacBook 真机视觉与交互实测（Mac Studio 遵循 ref 不安装不运行看图 App）；双页对开并排阅读（当前支持连续纵向 / 连续横向 / 一页一屏）；旧壳 IndexedDB 自动迁移（设计上不做）；Apple Developer Profile 签名分发。

## 构建（Mac Studio 红线：只编译，不安装不运行）

无签名编译检查（无需 Apple Developer Profile）：

```bash
cd clients/gallery-mac
xcodegen generate
xcodebuild -project GalleryMac.xcodeproj -scheme GalleryMac -configuration Debug -destination 'platform=macOS,arch=arm64' -derivedDataPath build/DerivedData CODE_SIGNING_ALLOWED=NO build
```

执行无宿主逻辑单元测试（仅运行 `xctest`，不启动看图 App）：

```bash
cd clients/gallery-mac
xcodebuild -project GalleryMac.xcodeproj -scheme GalleryMac -configuration Debug -destination 'platform=macOS,arch=arm64' -derivedDataPath build/DerivedData CODE_SIGNING_ALLOWED=NO test
```

签名打包（待 Apple Developer 注册 `org.hakoniwa.gallery` Provisioning Profile 且服务端 AASA 纳入 `.org.hakoniwa.gallery` 后执行）：

```bash
cd clients/gallery-mac
xcodebuild -project GalleryMac.xcodeproj -scheme GalleryMac -configuration Release -allowProvisioningUpdates build
```
