import AppKit

// 箱庭的 macOS 外壳：一个原生窗口装着线上的箱庭网页。界面全在网页里，这里只补网页做不到的事：
// 全屏时铺满刘海、全局快捷键叫出虹夏、Dock 图标和独立窗口。
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
