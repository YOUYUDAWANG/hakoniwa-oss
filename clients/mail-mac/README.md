# 信箱 · Hakoniwa Mail（macOS 原生独立版）

独立 macOS 聚合邮箱客户端（显示名「信箱」，Bundle ID：`org.hakoniwa.mail`，URL Scheme：`hkmail` / `mailto`，Team：``），复接箱庭服务端聚合邮箱内核（Gmail OAuth + 多路 IMAP），并内置原生本地离线缓存与三栏桌面交互。

## 核心能力

- **三栏桌面工作室**：左轨多视图与多账号色标导航 + 中栏时间分组/平台簇聚合会话流 + 右栏高保真阅读台与可展开快速回复
- **全功能独立多窗口写信**：支持同时开多个写信/回复/全回/转发窗口，To/Cc/Bcc、人脉与发件联系人实时补全、拖拽 15 MB 加密附件上传、转发自动复制原附件、2 秒云端草稿自动保存、10 秒零网络真撤回发送与等回复追踪
- **安全与高保真阅读**：服务端白名单净化 + 客户端纵深清洗、同源受控 `WKURLSchemeHandler` 隐私图片代理（零 Cookie 泄漏）、原纸白/暗房阅读切换、宽版账单自动等比缩放无双滚动条、6 维本地反钓鱼横幅、外链跨站域名防钓鱼确认、AI 原排版双语对照翻译、`.ics` 日程邀请冲突检测与一键写入箱庭日历
- **降噪与护盾**：阅读顶栏「读过即筛」智能门卫、平台簇一键全已读/全归存档、邮局护盾与一键智能筛查（先预览后执行）、多选批量操作、本地盲索引与一键远端全量历史搜索
- **零弹窗钥匙串与离线缓存**：复用 `clients/mac-shared/MacSessionKeychain.swift`（Data Protection Keychain），支持 Passkey 与 Pocket ID（OIDC）双登录；本地原子持久化缓存支持冷启动秒开与断网阅读

## 构建与无宿主单测（Mac Studio 只编译打包，装机到 MacBook）

```bash
cd clients/mail-mac
xcodegen generate
xcodebuild -project MailMac.xcodeproj -scheme MailMac -configuration Debug -destination 'platform=macOS,arch=arm64' -derivedDataPath build/DerivedData CODE_SIGNING_ALLOWED=NO build
xcodebuild -project MailMac.xcodeproj -scheme MailMac -configuration Debug -destination 'platform=macOS,arch=arm64' -derivedDataPath build/DerivedData CODE_SIGNING_ALLOWED=NO test
```
