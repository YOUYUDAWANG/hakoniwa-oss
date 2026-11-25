noVNC 1.7.0（@novnc/novnc，MPL-2.0），原样放进来，没有改动：`core/` 和它依赖的 `vendor/pako`。
虹夏的屏幕页（static/space/screen-view.js）用它连画面；版本和 Hermes Desktop 用的一致（apps/desktop/package.json 里是 1.7.0）。
升级：`npm pack @novnc/novnc@<版本>`，解开后把 core、vendor、LICENSE.txt 整个换掉。
