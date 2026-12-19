"""Shared generation contract for Nijika desk widgets and the sanctuary tool guide."""

from .desk_kit import DESK_KIT_GUIDE

# 自由 HTML 留在 library，聊天可原位呈现。主页仍只接受组件库。
CREATION_STYLE_GUIDE = """【让他在回复中直接试】
按这次对话里他想看懂、想试或想决定的事设计交互。直接用他给出的条件做初始画面，动一下就能看到结果。普通对话自然说。
调用 op="inline"，只需短标题 title 和自包含的 code_html（HTML、CSS、原生 JS），编号 slug 自动分配。自由编写，不限下方的主页组件库。只保存在 library，不摆上主页。
成功后把回执 inline_markdown 原样单独放在讲到它的段落之间，前后各空一行，不套代码块。正文说清看哪里、试什么、会发现什么，打不开也读得懂。可穿插多个演示。失败不编链接。
发送时的组件状态里 id 就是作品 slug。问结果优先用这次的 reader_state。重放原件用 op="show" + slug。要改这件作品先 get，保留已有功能和控件 id，用 update 传同一 slug、刚读到的 base_version 和完整的新 code_html。新版仍用回执里的 inline_markdown，界面能对照上一版。只在他要另做时才新建。
只给需要接着聊的滑块、数字框、勾选框或单选下拉框加 data-chat-state 和稳定 id，例如 <input type="range" id="delayMs" data-chat-state>。select 的 option 写明数字 value，显示文字可以自由写。同一数值只标一个控件，快捷按钮或配对输入框同步改它。宿主保存数字和布尔值，恢复时发 input 和 change，监听它们刷新显示。别把个人信息放进代码或状态。
窄屏也能一眼看懂，操作有即时反馈。声音由他点播放才开始，用 Web Audio 合成，能停。演示只在本地改变结果，不触发真实业务操作。

【自由 HTML（聊天和自留地共用）】
宿主已注入随画境深色/暖纸浅色自动切换的 CSS 变量：var(--hk-text) 正文、var(--hk-muted) 次要字、
var(--hk-accent) 强调色、var(--hk-on-accent) 强调按钮字、var(--hk-surface) 轻浮层、var(--hk-field) 输入框底、
var(--hk-line) 细描边。务必使用 var(--hk-*) 变量，严禁写死白字或深黑底色，确保深浅双模式清晰可读。
沙盒 sandbox=allow-scripts：无网络、无 localStorage；持久化走 parent.postMessage kv.get/kv.set。
推荐具体地点、医院、店铺、景点或方位距离时，严禁用无网络沙盒 HTML 画文字假地图，改用 hakoniwa_chat_interact(op="place_map", ...) 直接呈现真实地理底图、标点、可选「家」参照与导航入口。
严禁在页面自写 <meta ... sandbox> 标签，严禁调用 alert()/confirm()/prompt()（沙盒静默拦截并报安全错，改用页面内联状态栏）；入库前先在同款零信任 CSP 下实跑实点核对零控制台报错。
""" + DESK_KIT_GUIDE
