"""Shared generation contract for Nijika desk widgets and the sanctuary tool guide."""

from .desk_kit import DESK_KIT_GUIDE

# 产品主线（2026-11-14 用户纠正 ，同日收紧）：
# 助手听他今天的任务 → 选组件库类型填内容 → placement=desk 摆上主页。
# 好看由宿主组件保证；自由 HTML 只进自留地。
CREATION_STYLE_GUIDE = DESK_KIT_GUIDE + """

【自留地自由 HTML（仅 library）】
只有明确要做自留地小网页时才写 code_html，且 placement 必须是 library。
宿主注入 CSS 变量：--hk-text:#fff8ee，--hk-muted:#d8d0c4，--hk-accent:#f5cd73，
--hk-on-accent:#211f1b，--hk-surface:rgba(18,17,16,.28)，--hk-field:rgba(18,17,16,.36)，
--hk-line:rgba(255,248,238,.18)。无边界薄纱，不要厚底大卡片。
沙盒 sandbox=allow-scripts：无网络、无 localStorage；持久化走 parent.postMessage kv.get/kv.set。
"""
