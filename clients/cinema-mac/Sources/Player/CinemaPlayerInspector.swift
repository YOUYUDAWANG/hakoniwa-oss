import AppKit
import AVKit
import Foundation

// MARK: - 放映厅右侧清爽五合一玻璃侧边面板（选集 · 音轨 · 字幕 · 弹幕 · 播放）
// - 高频观影项一级直达：选集、音轨与片源版本、字幕、弹幕、播放（倍速+超分+跳片头+画面比例）；
// - 低频工程参数（色彩滑块、HDR Tone Mapping、A-B 循环、缓存清理、外部打开等）统一折叠进「高级画面与工具」；
// - 点击任何选项保留滚动位置，绝不弹回顶部；所有胶囊行自动流式换行。

extension CinemaPlayerView {
    static func formatCacheBytes(_ bytes: Int64) -> String {
        let clamped = max(0, bytes)
        if clamped == 0 { return "0 MB" }
        let gb = Double(clamped) / (1024 * 1024 * 1024)
        if gb >= 1.0 {
            return String(format: "%.2f GB", gb)
        }
        let mb = Double(clamped) / (1024 * 1024)
        if mb >= 1.0 {
            return String(format: "%.1f MB", mb)
        }
        let kb = Double(clamped) / 1024.0
        return String(format: "%.0f KB", max(1, kb))
    }

    func setVideoColorParam(_ name: String, value: Double) {
        let clamped = max(-100, min(100, value.rounded()))
        switch name {
        case "brightness": videoBrightness = clamped
        case "contrast": videoContrast = clamped
        case "saturation": videoSaturation = clamped
        case "gamma": videoGamma = clamped
        default: return
        }
        core.setAsync(name, String(Int(clamped)))
    }

    func resetVideoColorParams() {
        videoBrightness = 0
        videoContrast = 0
        videoSaturation = 0
        videoGamma = 0
        for key in ["brightness", "contrast", "saturation", "gamma"] {
            core.setAsync(key, "0")
        }
        hud.show("画面色彩已重置", symbol: "dial.low", seconds: 1.3)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .picture {
            rebuildInspectorBody()
        }
    }

    var hasCustomVideoColor: Bool {
        abs(videoBrightness) >= 1 || abs(videoContrast) >= 1 || abs(videoSaturation) >= 1 || abs(videoGamma) >= 1
    }

    func rebuildInspectorBody(preserveScroll: Bool = true) {
        guard let req = request else { return }
        let savedY = preserveScroll ? inspectorPanel.currentScrollY : 0
        let hadFieldFocus = (window?.firstResponder as? NSView)?.isDescendant(of: inspectorPanel) == true
        defer {
            if hadFieldFocus {
                window?.makeFirstResponder(self)
            }
        }
        switch inspectorPanel.activeTab {
        case .episodes:
            inspectorPanel.populateEpisodes(req.episodes, currentId: req.id) { [weak self] eid in
                guard let self else { return }
                self.setInspectorHidden(true)
                if eid != req.id { self.report(["type": "play_episode", "id": eid], force: true) }
                self.takeFocus()
                self.poke()
            }
            return

        case .audio:
            buildAudioVersionInspectorTab(req: req)

        case .subtitles:
            buildSubtitlesInspectorTab(req: req)

        case .danmaku:
            buildDanmakuInspectorTab(req: req)

        case .picture:
            buildPlaybackInspectorTab(req: req)
        }
        if preserveScroll && savedY > 1 {
            inspectorPanel.restoreScrollY(savedY)
        } else {
            inspectorPanel.restoreScrollY(0)
        }
    }

    // MARK: - 音轨与片源版本（高频一级页签）

    private func buildAudioVersionInspectorTab(req: CinemaRequest) {
        inspectorPanel.clearBody()

        let audios = core.tracks("audio")
        inspectorPanel.addSectionTitle("音轨（A）")
        if audios.isEmpty {
            let emptyNote = NSTextField(labelWithString: "当前片源为单音轨或未检测到可选音轨")
            emptyNote.font = .systemFont(ofSize: 12)
            emptyNote.textColor = NSColor.white.withAlphaComponent(0.54)
            inspectorPanel.addFullWidth(emptyNote)
        } else {
            for a in audios {
                let b = PillButton(title: a.label, height: 28)
                b.setActive(a.selected)
                b.onPress = { [weak self] in
                    guard let self else { return }
                    self.core.set("aid", a.id)
                    self.saveLocalAndRemotePref("audio_lang", value: self.trackPrefToken(a))
                    self.hud.show("音轨：\(a.label)", symbol: "waveform", seconds: 1.3)
                    self.rebuildInspectorBody()
                }
                inspectorPanel.addFullWidth(b)
            }
        }

        if !req.versions.isEmpty {
            inspectorPanel.addSectionTitle(req.versions.count > 1 ? "片源版本" : "当前片源")
            for v in req.versions {
                let b = PillButton(title: v.label, height: 28)
                b.setActive(v.selected)
                b.onPress = { [weak self] in
                    guard let self, !v.selected else { return }
                    self.setInspectorHidden(true)
                    self.report(["type": "switch_version", "source_id": v.id, "pos": self.pos], force: true)
                }
                inspectorPanel.addFullWidth(b)
            }
        }

        inspectorPanel.addSectionTitle("音频与输出")
        let nightChip = PillButton(title: nightAudioOn ? "夜间人声均衡：开" : "夜间人声均衡", symbol: "moon.stars", height: 26)
        nightChip.setActive(nightAudioOn)
        nightChip.onPress = { [weak self] in self?.toggleNightAudio() }
        inspectorPanel.addChipRow([nightChip])

        let airplayRow = NSStackView()
        airplayRow.spacing = 8
        airplayRow.alignment = .centerY
        let apLabel = NSTextField(labelWithString: "AirPlay / 系统音频路由")
        apLabel.font = .systemFont(ofSize: 12, weight: .medium)
        apLabel.textColor = NSColor.white.withAlphaComponent(0.78)
        let routePicker = AVRoutePickerView(frame: NSRect(x: 0, y: 0, width: 26, height: 26))
        routePicker.isRoutePickerButtonBordered = false
        routePicker.setRoutePickerButtonColor(.white, for: .normal)
        routePicker.setRoutePickerButtonColor(cinemaAmber, for: .active)
        routePicker.translatesAutoresizingMaskIntoConstraints = false
        routePicker.widthAnchor.constraint(equalToConstant: 26).isActive = true
        routePicker.heightAnchor.constraint(equalToConstant: 26).isActive = true
        airplayRow.addArrangedSubview(apLabel)
        airplayRow.addArrangedSubview(NSView())
        airplayRow.addArrangedSubview(routePicker)
        inspectorPanel.addFullWidth(airplayRow)

        let curAudioDev = core.string("audio-device") ?? "auto"
        let devs = core.audioDevices().prefix(5)
        if devs.count > 1 {
            for dev in devs {
                let b = PillButton(title: dev.description, height: 25)
                b.setActive(curAudioDev == dev.name)
                b.onPress = { [weak self] in
                    guard let self else { return }
                    self.core.setAsync("audio-device", dev.name)
                    self.hud.show("音频输出：\(dev.description)", symbol: "hifispeaker", seconds: 1.4)
                    self.rebuildInspectorBody()
                }
                inspectorPanel.addFullWidth(b)
            }
        }

        let curAudioDelay = core.double("audio-delay") ?? 0
        inspectorPanel.addSectionTitle(abs(curAudioDelay) < 0.01 ? "音画同步延迟" : String(format: "音画同步（当前 %+.1fs）", curAudioDelay))
        let aDelayChips: [(String, Double?)] = [("-0.5s", -0.5), ("-0.1s", -0.1), ("归零", nil), ("+0.1s", 0.1), ("+0.5s", 0.5)]
        inspectorPanel.addChipRow(aDelayChips.map { label, delta in
            let b = PillButton(title: label, height: 24)
            b.onPress = { [weak self] in
                guard let self else { return }
                let next = delta.map { (self.core.double("audio-delay") ?? 0) + $0 } ?? 0
                self.core.setAsync("audio-delay", String(format: "%.2f", next))
                self.hud.show(String(format: "音频延迟 %+.1fs", next), symbol: "waveform", seconds: 1.1)
                self.rebuildInspectorBody()
            }
            return b
        })
    }

    // MARK: - 字幕（主/次字幕 + 字号与时间轴 + 在线搜索；高级样式可折叠）

    private func buildSubtitlesInspectorTab(req: CinemaRequest) {
        inspectorPanel.clearBody()
        let subs = core.tracks("sub")
        let curSid = core.string("sid") ?? "no"
        let curSec = core.string("secondary-sid") ?? "no"

        inspectorPanel.addSectionTitle("主字幕")
        let offMain = PillButton(title: "关闭", height: 26)
        offMain.setActive(curSid == "no")
        offMain.onPress = { [weak self] in
            self?.core.set("sid", "no")
            self?.saveLocalAndRemotePref("sub_lang", value: "no")
            self?.updateSubButtonActive()
            self?.rebuildInspectorBody()
        }
        inspectorPanel.addChipRow([offMain])
        for t in subs {
            let b = PillButton(title: t.label, height: 26)
            b.setActive(t.id == curSid)
            b.onPress = { [weak self] in
                guard let self else { return }
                self.core.set("sid", t.id)
                self.saveLocalAndRemotePref("sub_lang", value: self.trackPrefToken(t))
                self.updateSubButtonActive()
                self.rebuildInspectorBody()
            }
            inspectorPanel.addFullWidth(b)
        }

        if subs.count > 1 {
            inspectorPanel.addSectionTitle("双语顶部次字幕")
            let offSec = PillButton(title: "关", height: 25)
            offSec.setActive(curSec == "no")
            offSec.onPress = { [weak self] in
                self?.core.set("secondary-sid", "no")
                self?.saveLocalAndRemotePref("sec_sub_lang", value: "no")
                self?.updateSubButtonActive()
                self?.rebuildInspectorBody()
            }
            inspectorPanel.addChipRow([offSec])
            for t in subs where t.id != curSid {
                let b = PillButton(title: t.label, height: 26)
                b.setActive(t.id == curSec)
                b.onPress = { [weak self] in
                    guard let self else { return }
                    self.core.set("secondary-sid", t.id)
                    self.saveLocalAndRemotePref("sec_sub_lang", value: self.trackPrefToken(t))
                    self.updateSubButtonActive()
                    self.rebuildInspectorBody()
                }
                inspectorPanel.addFullWidth(b)
            }
        }

        let curDelay = core.double("sub-delay") ?? 0
        inspectorPanel.addSectionTitle(abs(curDelay) < 0.01 ? "字号与时间轴" : String(format: "字号与时间轴（当前 %+.1fs）", curDelay))
        if req.videoCut == "tv" {
            let cutTip = NSTextField(wrappingLabelWithString: req.videoCutLabel.isEmpty ? "当前为 TV 制式片源，外挂 BD 字幕如有错轴可用下方 ±5s / ±0.5s 快速对齐（按集自动记住）。" : "\(req.videoCutLabel) · 外挂字幕如有错轴可用下方 ±5s / ±0.5s 对齐并自动记住。")
            cutTip.font = .systemFont(ofSize: 11.5)
            cutTip.textColor = NSColor(srgbRed: 0.91, green: 0.66, blue: 0.29, alpha: 0.92)
            inspectorPanel.addFullWidth(cutTip)
        }
        let scaleChips = [("小", 0.85), ("标准", 1.0), ("大", 1.2), ("特大", 1.4)].map { name, val -> PillButton in
            let b = PillButton(title: name, height: 25)
            b.setActive(abs(subScale - val) < 0.06)
            b.onPress = { [weak self] in self?.setSubScale(val) }
            return b
        }
        inspectorPanel.addChipRow(scaleChips)

        let delayChips: [(String, Double?)] = [("-5s", -5.0), ("-0.5s", -0.5), ("归零", nil), ("+0.5s", 0.5), ("+5s", 5.0)]
        inspectorPanel.addChipRow(delayChips.map { label, d in
            let b = PillButton(title: label, height: 25)
            b.onPress = { [weak self] in self?.adjustSubDelay(d) }
            return b
        })

        inspectorPanel.addSectionTitle("在线搜索字幕")
        let langRow = [("chi", "中文"), ("jpn", "日语"), ("eng", "英语")].map { code, name -> PillButton in
            let b = PillButton(title: name, height: 25)
            b.setActive(subSearchLang == code && (subSearching || !subSearchItems.isEmpty))
            b.onPress = { [weak self] in self?.openOnlineSubtitleSearch(lang: code) }
            return b
        }
        inspectorPanel.addChipRow(langRow)
        if !subSearchContextHint.isEmpty {
            let hint = NSTextField(wrappingLabelWithString: subSearchContextHint)
            hint.font = .systemFont(ofSize: 11.5)
            hint.textColor = NSColor.white.withAlphaComponent(0.58)
            inspectorPanel.addFullWidth(hint)
        }
        if subSearching {
            let note = NSTextField(labelWithString: "正在搜索匹配的在线字幕…")
            note.font = .systemFont(ofSize: 12); note.textColor = NSColor.white.withAlphaComponent(0.6)
            inspectorPanel.bodyStack.addArrangedSubview(note)
        } else if !subSearchError.isEmpty {
            let note = NSTextField(wrappingLabelWithString: subSearchError)
            note.font = .systemFont(ofSize: 12); note.textColor = NSColor.white.withAlphaComponent(0.65)
            inspectorPanel.addFullWidth(note)
        } else {
            let hasPrimary = curSid != "no"
            for it in subSearchItems.prefix(10) {
                let subParts = [it.provider, it.format.uppercased(), it.matchNote].filter { !$0.isEmpty }
                let row = makeCandidateCard(
                    title: it.name,
                    subtitle: subParts.joined(separator: " · "),
                    primaryLabel: "用这版",
                    secondaryLabel: hasPrimary ? "叠双语" : nil,
                    onPrimary: { [weak self] in
                        guard let self, !self.subDownloading else { return }
                        self.subDownloading = true
                        self.hud.show("正在下载字幕…", symbol: "arrow.down.circle", seconds: 0)
                        self.report(["type": "download_sub", "id": req.id, "subtitle_id": it.id, "lang": it.lang, "secondary": false], force: true)
                    },
                    onSecondary: hasPrimary ? { [weak self] in
                        guard let self, !self.subDownloading else { return }
                        self.subDownloading = true
                        self.hud.show("正在叠加双语次字幕…", symbol: "arrow.down.circle", seconds: 0)
                        self.report(["type": "download_sub", "id": req.id, "subtitle_id": it.id, "lang": it.lang, "secondary": true], force: true)
                    } : nil
                )
                inspectorPanel.addFullWidth(row)
            }
        }

        // 低频字幕样式与文件工具折叠区
        let advToggle = PillButton(
            title: (showSubtitleAdvanced ? "▾ " : "▸ ") + "更多字幕样式与文件",
            height: 26
        )
        advToggle.setActive(showSubtitleAdvanced)
        advToggle.onPress = { [weak self] in
            self?.showSubtitleAdvanced.toggle()
            self?.rebuildInspectorBody()
        }
        inspectorPanel.addFullWidth(advToggle)

        if showSubtitleAdvanced {
            inspectorPanel.addSectionTitle("字幕位置与样式")
            let posChips: [(String, Int)] = [("靠上", 84), ("偏高", 92), ("标准", 100)]
            inspectorPanel.addChipRow(posChips.map { label, val in
                let b = PillButton(title: label, height: 24)
                b.setActive(userSubPos == val)
                b.onPress = { [weak self] in
                    guard let self else { return }
                    self.userSubPos = val
                    self.updateSubtitleClearance()
                    self.hud.show("字幕位置：\(label)", symbol: "arrow.up.and.down", seconds: 1.0)
                    self.rebuildInspectorBody()
                }
                return b
            })
            let boxBtn = PillButton(title: subBackBoxOn ? "黑底盒：开" : "黑底盒：关", height: 24)
            boxBtn.setActive(subBackBoxOn)
            boxBtn.onPress = { [weak self] in
                guard let self else { return }
                self.subBackBoxOn.toggle()
                self.core.setAsync("sub-back-color", self.subBackBoxOn ? "#96000000" : "#00000000")
                self.rebuildInspectorBody()
            }
            let assModes: [(String, String)] = [("ASS 缩放", "scale"), ("ASS 统一样式", "force")]
            var styleRow: [NSView] = [boxBtn]
            for (title, mode) in assModes {
                let b = PillButton(title: title, height: 24)
                b.setActive(subAssOverrideMode == mode)
                b.onPress = { [weak self] in
                    guard let self else { return }
                    self.subAssOverrideMode = mode
                    self.core.setAsync("sub-ass-override", mode)
                    self.rebuildInspectorBody()
                }
                styleRow.append(b)
            }
            inspectorPanel.addChipRow(styleRow)

            let fineDelayChips: [(String, Double?)] = [("-0.1s", -0.1), ("+0.1s", 0.1)]
            inspectorPanel.addChipRow(fineDelayChips.map { label, d in
                let b = PillButton(title: label, height: 24)
                b.onPress = { [weak self] in self?.adjustSubDelay(d) }
                return b
            })

            let localChip = PillButton(title: "载入本地字幕文件…", height: 26)
            localChip.onPress = { [weak self] in self?.pickLocalSubtitle() }
            let askChip = PillButton(title: "问虹夏当前台词（⇧D）", symbol: "sparkles", height: 26)
            askChip.onPress = { [weak self] in self?.askNijikaCurrentLine() }
            inspectorPanel.addFullWidth(localChip)
            inspectorPanel.addFullWidth(askChip)
        }
    }

    // MARK: - 弹幕（开关 + 换源 + 区域透明度置顶，细粒度轨道与过滤折叠）

    private func buildDanmakuInspectorTab(req: CinemaRequest) {
        inspectorPanel.clearBody()
        let toggleChip = PillButton(title: danmakuView.enabled ? "弹幕：已开启（\(dmTotalCount) 条）" : "弹幕：已关闭（点击开启）", height: 28)
        toggleChip.setActive(danmakuView.enabled)
        toggleChip.onPress = { [weak self] in self?.toggleDanmaku() }
        inspectorPanel.addFullWidth(toggleChip)

        if !dmMatchedTitle.isEmpty {
            let infoStr = [dmMatchedTitle, dmEpisodeTitle].filter { !$0.isEmpty }.joined(separator: " · ")
            let curNote = NSTextField(wrappingLabelWithString: "当前源：\(infoStr)")
            curNote.font = .systemFont(ofSize: 11.5); curNote.textColor = NSColor.white.withAlphaComponent(0.66)
            inspectorPanel.addFullWidth(curNote)
        } else if !dmLastError.isEmpty {
            let errNote = NSTextField(wrappingLabelWithString: dmLastError)
            errNote.font = .systemFont(ofSize: 11.5); errNote.textColor = cinemaAmber
            inspectorPanel.addFullWidth(errNote)
        } else if !dmLoadingForId.isEmpty {
            let loadingNote = NSTextField(labelWithString: "正在匹配并拉取弹幕…")
            loadingNote.font = .systemFont(ofSize: 11.5); loadingNote.textColor = NSColor.white.withAlphaComponent(0.6)
            inspectorPanel.bodyStack.addArrangedSubview(loadingNote)
        }

        inspectorPanel.addSectionTitle("显示区域与不透明度")
        inspectorPanel.addChipRow([("1/4 屏", 0.28), ("半屏", 0.50), ("3/4 屏", 0.76)].map { label, r in
            let b = PillButton(title: label, height: 25)
            b.setActive(abs(Double(danmakuView.areaRatio) - r) < 0.08)
            b.onPress = { [weak self] in
                self?.danmakuView.areaRatio = CGFloat(r)
                UserDefaults.standard.set(r, forKey: "cinema.dmArea")
                self?.rebuildInspectorBody()
            }
            return b
        })
        inspectorPanel.addChipRow([("轻柔 50%", 0.50), ("标准 82%", 0.82), ("清晰 96%", 0.96)].map { label, a in
            let b = PillButton(title: label, height: 25)
            b.setActive(abs(Double(danmakuView.opacityLevel) - a) < 0.08)
            b.onPress = { [weak self] in
                self?.danmakuView.opacityLevel = CGFloat(a)
                UserDefaults.standard.set(a, forKey: "cinema.dmOpacity")
                self?.rebuildInspectorBody()
            }
            return b
        })

        inspectorPanel.addSectionTitle("切换或搜索弹幕源（番名 / BV 号回车）")
        let searchField = CinemaSearchField(placeholder: req.seriesName.isEmpty ? req.title : req.seriesName)
        searchField.onSubmit = { [weak self] q in
            guard let self, !q.isEmpty else { return }
            self.danmakuView.enabled = true
            self.danmakuBtn.setActive(true)
            self.requestDanmakuLoad(query: q, sourceKey: nil)
            self.window?.makeFirstResponder(self)
        }
        searchField.onEscape = { [weak self] in
            guard let self else { return }
            self.window?.makeFirstResponder(self)
        }
        inspectorPanel.addFullWidth(searchField)

        for cand in dmCandidates.prefix(6) {
            let active = (!dmSourceKey.isEmpty && cand.sourceKey == dmSourceKey)
            var metaParts = [cand.sourceTag]
            if cand.danmakuCount > 0 { metaParts.append("\(cand.danmakuCount) 条") }
            if cand.duration > 0 { metaParts.append(cinemaFmtTime(Double(cand.duration))) }
            let card = makeCandidateCard(
                title: cand.title,
                subtitle: metaParts.joined(separator: " · "),
                primaryLabel: active ? "使用中" : "选这源",
                secondaryLabel: nil,
                highlight: active,
                onPrimary: { [weak self] in
                    guard let self else { return }
                    self.danmakuView.enabled = true
                    self.danmakuBtn.setActive(true)
                    self.requestDanmakuLoad(query: nil, sourceKey: cand.sourceKey)
                },
                onSecondary: nil
            )
            inspectorPanel.addFullWidth(card)
        }

        // 高级弹幕外观、偏移、屏蔽与时间轴折叠区
        let dmAdvToggle = PillButton(
            title: (showDanmakuAdvanced ? "▾ " : "▸ ") + "更多弹幕设置、屏蔽词与时间轴",
            height: 26
        )
        dmAdvToggle.setActive(showDanmakuAdvanced)
        dmAdvToggle.onPress = { [weak self] in
            self?.showDanmakuAdvanced.toggle()
            self?.rebuildInspectorBody()
        }
        inspectorPanel.addFullWidth(dmAdvToggle)

        if showDanmakuAdvanced {
            inspectorPanel.addSectionTitle("轨道与色彩（底端默认关，防压字幕）")
            let scrollChip = PillButton(title: "滚动", height: 24)
            scrollChip.setActive(danmakuView.showScroll)
            scrollChip.onPress = { [weak self] in
                guard let self else { return }
                self.danmakuView.showScroll.toggle()
                UserDefaults.standard.set(self.danmakuView.showScroll, forKey: "cinema.dmShowScroll")
                self.rebuildInspectorBody()
            }
            let topChip = PillButton(title: "顶部", height: 24)
            topChip.setActive(danmakuView.showTop)
            topChip.onPress = { [weak self] in
                guard let self else { return }
                self.danmakuView.showTop.toggle()
                UserDefaults.standard.set(self.danmakuView.showTop, forKey: "cinema.dmShowTop")
                self.rebuildInspectorBody()
            }
            let botChip = PillButton(title: "底部", height: 24)
            botChip.setActive(danmakuView.showBottom)
            botChip.onPress = { [weak self] in
                guard let self else { return }
                self.danmakuView.showBottom.toggle()
                UserDefaults.standard.set(self.danmakuView.showBottom, forKey: "cinema.dmShowBottom")
                self.rebuildInspectorBody()
            }
            let colorChip = PillButton(title: "彩色", height: 24)
            colorChip.setActive(danmakuView.allowColor)
            colorChip.onPress = { [weak self] in
                guard let self else { return }
                self.danmakuView.allowColor.toggle()
                UserDefaults.standard.set(self.danmakuView.allowColor, forKey: "cinema.dmAllowColor")
                self.rebuildInspectorBody()
            }
            let simpChip = PillButton(title: "繁→简", height: 24)
            simpChip.setActive(danmakuView.convertToSimplified)
            simpChip.onPress = { [weak self] in
                guard let self else { return }
                self.danmakuView.convertToSimplified.toggle()
                UserDefaults.standard.set(self.danmakuView.convertToSimplified, forKey: "cinema.dmToSimplified")
                self.rebuildInspectorBody()
            }
            inspectorPanel.addChipRow([scrollChip, topChip, botChip, colorChip, simpChip])

            inspectorPanel.addSectionTitle("字号、密度与流速")
            inspectorPanel.addChipRow([("小", 0.85), ("标准", 1.0), ("大", 1.2)].map { label, sc -> PillButton in
                let b = PillButton(title: label, height: 24)
                b.setActive(abs(Double(danmakuView.fontScale) - sc) < 0.06)
                b.onPress = { [weak self] in
                    self?.danmakuView.fontScale = CGFloat(sc)
                    UserDefaults.standard.set(sc, forKey: "cinema.dmFontScale")
                    self?.rebuildInspectorBody()
                }
                return b
            })
            inspectorPanel.addChipRow(CinemaDanmakuDensity.allCases.map { d -> PillButton in
                let b = PillButton(title: "密度·\(d.label)", height: 24)
                b.setActive(danmakuView.density == d)
                b.onPress = { [weak self] in
                    self?.danmakuView.density = d
                    UserDefaults.standard.set(d.rawValue, forKey: "cinema.dmDensity")
                    self?.rebuildInspectorBody()
                }
                return b
            })
            inspectorPanel.addChipRow([("慢", 0.8), ("匀速", 1.0), ("快", 1.25)].map { label, sp -> PillButton in
                let b = PillButton(title: label, height: 24)
                b.setActive(abs(danmakuView.scrollSpeedScale - sp) < 0.05)
                b.onPress = { [weak self] in
                    self?.danmakuView.scrollSpeedScale = sp
                    UserDefaults.standard.set(sp, forKey: "cinema.dmScrollSpeed")
                    self?.rebuildInspectorBody()
                }
                return b
            })

            inspectorPanel.addSectionTitle("时间轴偏移（当前 \(String(format: "%+.1fs", danmakuView.timeOffset))）")
            let offChips: [(String, Double?)] = [("-10s", -10.0), ("-0.5s", -0.5), ("-0.1s", -0.1), ("归零", nil), ("+0.1s", 0.1), ("+0.5s", 0.5), ("+10s", 10.0)]
            inspectorPanel.addChipRow(offChips.map { label, d in
                let b = PillButton(title: label, height: 24)
                b.onPress = { [weak self] in self?.adjustDanmakuOffset(d) }
                return b
            })

            // 屏蔽词 / 正则过滤
            let filterTitle = danmakuView.blockRules.isEmpty
                ? "屏蔽词 / 正则过滤"
                : "屏蔽词 / 正则（\(danmakuView.blockRules.count) 条 · 已过滤 \(danmakuView.filteredCount)）"
            let filterToggle = PillButton(title: (dmShowFilterSection ? "▾ " : "▸ ") + filterTitle, height: 25)
            filterToggle.setActive(dmShowFilterSection || !danmakuView.blockRules.isEmpty)
            filterToggle.onPress = { [weak self] in
                self?.dmShowFilterSection.toggle()
                self?.rebuildInspectorBody()
            }
            inspectorPanel.addFullWidth(filterToggle)

            if dmShowFilterSection {
                let ruleField = CinemaSearchField(placeholder: "输入关键词或 /正则/（逗号分隔，回车添加）")
                ruleField.onSubmit = { [weak self] raw in
                    guard let self else { return }
                    let parsed = CinemaDanmakuFilter.parseInput(raw)
                    guard !parsed.isEmpty else { return }
                    self.addDanmakuBlockRules(parsed)
                    self.window?.makeFirstResponder(self)
                }
                ruleField.onEscape = { [weak self] in
                    guard let self else { return }
                    self.window?.makeFirstResponder(self)
                }
                inspectorPanel.addFullWidth(ruleField)

                if !danmakuView.blockRules.isEmpty {
                    let ruleChips: [NSView] = danmakuView.blockRules.prefix(12).map { rule in
                        let chip = PillButton(title: "\(rule) ×", tip: "点击移除这条屏蔽规则", height: 23)
                        chip.onPress = { [weak self] in
                            self?.removeDanmakuBlockRule(rule)
                        }
                        return chip
                    }
                    inspectorPanel.addChipRow(ruleChips)
                }
            }

            // 弹幕时间轴浏览
            if !danmakuView.rawItems.isEmpty {
                let browseToggle = PillButton(
                    title: (dmShowBrowseSection ? "▾ " : "▸ ") + "浏览 / 搜索弹幕时间轴（\(danmakuView.rawItems.count) 条）",
                    height: 25
                )
                browseToggle.setActive(dmShowBrowseSection)
                browseToggle.onPress = { [weak self] in
                    self?.dmShowBrowseSection.toggle()
                    self?.rebuildInspectorBody()
                }
                inspectorPanel.addFullWidth(browseToggle)

                if dmShowBrowseSection {
                    let browseField = CinemaSearchField(placeholder: "搜弹幕关键词回车（点击跳时刻，右键屏蔽）")
                    browseField.stringValue = dmBrowseQuery
                    browseField.onSubmit = { [weak self] q in
                        guard let self else { return }
                        self.dmBrowseQuery = q
                        self.rebuildInspectorBody()
                        self.window?.makeFirstResponder(self)
                    }
                    browseField.onEscape = { [weak self] in
                        guard let self else { return }
                        self.window?.makeFirstResponder(self)
                    }
                    inspectorPanel.addFullWidth(browseField)

                    let qLower = dmBrowseQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                    let matched: [CinemaDanmakuItem]
                    if qLower.isEmpty {
                        let around = danmakuView.rawItems.filter { abs($0.t - pos) <= 90 }
                        matched = Array((around.isEmpty ? danmakuView.rawItems : around).prefix(20))
                    } else {
                        matched = Array(danmakuView.rawItems.filter { $0.s.lowercased().contains(qLower) }.prefix(24))
                    }
                    if matched.isEmpty {
                        let emptyNote = NSTextField(labelWithString: "没有匹配「\(dmBrowseQuery)」的弹幕")
                        emptyNote.font = .systemFont(ofSize: 11.5)
                        emptyNote.textColor = NSColor.white.withAlphaComponent(0.55)
                        inspectorPanel.bodyStack.addArrangedSubview(emptyNote)
                    } else {
                        for dm in matched {
                            let row = DanmakuBrowseRow(
                                time: dm.t,
                                text: dm.s,
                                onSeek: { [weak self] in
                                    self?.seekAbsolute(max(0, dm.t - 1.0), exact: false)
                                    self?.hud.show("已跳至 \(cinemaFmtTime(dm.t))", symbol: "text.bubble.fill", seconds: 1.3)
                                },
                                onBlock: { [weak self] in
                                    self?.addDanmakuBlockRules([dm.s])
                                }
                            )
                            inspectorPanel.addFullWidth(row)
                        }
                    }
                }
            }
        }
    }

    // MARK: - 播放（一级清爽：倍速 + Anime4K 超分 + 跳片头 + 画面比例；低频工程项折叠进「高级画面与工具」）

    private func buildPlaybackInspectorTab(req: CinemaRequest) {
        inspectorPanel.clearBody()

        inspectorPanel.addSectionTitle("实时码率与网络（按 I 固定浮层）")
        let statsField = NSTextField(wrappingLabelWithString: core.mediaStats(hdrOn: hdrOn))
        statsField.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        statsField.textColor = NSColor.white.withAlphaComponent(0.86)
        statsField.isSelectable = true
        inspectorPanel.addFullWidth(statsField)
        let pinStatsBtn = PillButton(
            title: statsBox.isHidden ? "在画面左上角常驻显示（I）" : "隐藏画面左上角信息浮层（I）",
            symbol: "speedometer",
            height: 24
        )
        pinStatsBtn.setActive(!statsBox.isHidden)
        pinStatsBtn.onPress = { [weak self] in self?.toggleStatsHUD() }
        inspectorPanel.addChipRow([pinStatsBtn])

        inspectorPanel.addSectionTitle("播放倍速（[ / ]，跨集记住）")
        inspectorPanel.addChipRow([0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0].map { r in
            let b = PillButton(title: r == 1.0 ? "1×" : String(format: "%.2g×", r), height: 26)
            b.setActive(abs(speed - r) < 0.02)
            b.onPress = { [weak self] in self?.setSpeed(r) }
            return b
        })

        inspectorPanel.addSectionTitle("Anime4K 实时动漫超分（G）")
        inspectorPanel.addChipRow(Anime4KPreset.allCases.map { p in
            let b = PillButton(title: p.shortLabel, tip: p.label, height: 26)
            b.setActive(anime4k == p)
            b.onPress = { [weak self] in self?.setAnime4K(p) }
            return b
        })

        inspectorPanel.addSectionTitle("跳片头与画面比例（V）")
        let autoChip = PillButton(title: autoSkipIntro ? "自动跳片头：开" : "自动跳片头", symbol: "forward.frame", height: 26)
        autoChip.setActive(autoSkipIntro)
        autoChip.onPress = { [weak self] in
            guard let self else { return }
            self.autoSkipIntro.toggle()
            UserDefaults.standard.set(self.autoSkipIntro, forKey: "cinema.autoSkipIntro")
            self.rebuildInspectorBody()
        }
        var quickRow: [NSView] = [autoChip]
        for p in AspectPreset.allCases {
            let b = PillButton(title: p.label, height: 26)
            b.setActive(aspectPreset == p)
            b.onPress = { [weak self] in self?.applyAspect(p) }
            quickRow.append(b)
        }
        inspectorPanel.addChipRow(quickRow)

        if !req.seriesId.isEmpty {
            let markChip = PillButton(title: "设当前时刻（\(cinemaFmtTime(pos))）为本剧片头终点", symbol: "flag", height: 26)
            markChip.onPress = { [weak self] in self?.saveCurrentPosAsIntroEnd() }
            inspectorPanel.addFullWidth(markChip)
        }

        // 章节目录（存在多章节时按需展开）
        if seekBar.chapters.count > 1 {
            let chToggle = PillButton(
                title: (showChaptersSection ? "▾ " : "▸ ") + "章节目录（\(seekBar.chapters.count)）",
                height: 26
            )
            chToggle.setActive(showChaptersSection)
            chToggle.onPress = { [weak self] in
                self?.showChaptersSection.toggle()
                self?.rebuildInspectorBody()
            }
            inspectorPanel.addFullWidth(chToggle)

            if showChaptersSection {
                let curIdx = currentChapterIndex()
                for (idx, ch) in seekBar.chapters.enumerated() {
                    let row = ChapterRow(time: ch.time, title: ch.title, current: idx == curIdx) { [weak self] in
                        guard let self else { return }
                        self.setInspectorHidden(true)
                        self.jumpToChapter(index: idx)
                        self.takeFocus()
                        self.poke()
                    }
                    inspectorPanel.addFullWidth(row)
                }
            }
        }

        // 低频工程参数折叠区：色彩滑块、HDR Tone Mapping、缩放去隔行、A-B 循环、缓存与外部打开
        let advTitle = hasCustomVideoColor ? "高级画面与工具（已调色）" : "高级画面与工具"
        let advToggle = PillButton(
            title: (showAdvancedPictureTools ? "▾ " : "▸ ") + advTitle,
            height: 26
        )
        advToggle.setActive(showAdvancedPictureTools || hasCustomVideoColor)
        advToggle.onPress = { [weak self] in
            self?.showAdvancedPictureTools.toggle()
            self?.rebuildInspectorBody()
        }
        inspectorPanel.addFullWidth(advToggle)

        if showAdvancedPictureTools {
            inspectorPanel.addSectionTitle("色彩微调")
            let colorRows: [(String, String, Double)] = [
                ("亮度", "brightness", videoBrightness),
                ("对比度", "contrast", videoContrast),
                ("饱和度", "saturation", videoSaturation),
                ("Gamma", "gamma", videoGamma),
            ]
            for (label, prop, currentVal) in colorRows {
                let row = CinemaColorSliderRow(title: label, value: currentVal) { [weak self] nextVal in
                    self?.setVideoColorParam(prop, value: nextVal)
                }
                inspectorPanel.addFullWidth(row)
            }
            let resetColorBtn = PillButton(title: "重置色彩", symbol: "arrow.counterclockwise", height: 24)
            resetColorBtn.setActive(hasCustomVideoColor)
            resetColorBtn.onPress = { [weak self] in self?.resetVideoColorParams() }
            inspectorPanel.addChipRow([resetColorBtn])

            inspectorPanel.addSectionTitle("HDR 与色调映射")
            let hdrBtn = PillButton(title: hdrPassthroughEnabled ? "HDR 透传：开" : "HDR 透传：关（SDR）", height: 24)
            hdrBtn.setActive(hdrPassthroughEnabled)
            hdrBtn.onPress = { [weak self] in
                guard let self else { return }
                self.hdrPassthroughEnabled.toggle()
                self.core.setAsync("target-colorspace-hint", self.hdrPassthroughEnabled ? "yes" : "no")
                self.hud.show(self.hdrPassthroughEnabled ? "已开启 HDR 原生透传" : "已切回 SDR 色调映射", symbol: "sun.max", seconds: 1.3)
                self.rebuildInspectorBody()
            }
            var hdrRow: [NSView] = [hdrBtn]
            for (label, mode) in [("自动", "auto"), ("BT.2446a", "bt.2446a"), ("Spline", "spline"), ("Hable", "hable")] {
                let b = PillButton(title: label, height: 24)
                b.setActive(toneMappingMode == mode)
                b.onPress = { [weak self] in
                    guard let self else { return }
                    self.toneMappingMode = mode
                    self.core.setAsync("tone-mapping", mode)
                    self.rebuildInspectorBody()
                }
                hdrRow.append(b)
            }
            inspectorPanel.addChipRow(hdrRow)

            inspectorPanel.addSectionTitle("缩放、去隔行与快进步长")
            let zoomChips: [(String, Double)] = [("100%", 0.0), ("110%", 0.14), ("125%", 0.32), ("150%", 0.58)]
            var zoomRow: [NSView] = zoomChips.map { label, val in
                let b = PillButton(title: label, height: 24)
                b.setActive(abs(videoZoomLevel - val) < 0.05)
                b.onPress = { [weak self] in
                    guard let self else { return }
                    self.videoZoomLevel = val
                    self.core.setAsync("video-zoom", String(format: "%.2f", val))
                    self.hud.show("画面缩放 \(label)", symbol: "plus.magnifyingglass", seconds: 1.0)
                    self.rebuildInspectorBody()
                }
                return b
            }
            let deintBtn = PillButton(title: "去隔行", height: 24)
            deintBtn.setActive(deinterlaceEnabled)
            deintBtn.onPress = { [weak self] in
                guard let self else { return }
                self.deinterlaceEnabled.toggle()
                self.core.setAsync("deinterlace", self.deinterlaceEnabled ? "yes" : "no")
                self.hud.show(self.deinterlaceEnabled ? "去隔行已开启" : "去隔行已关闭", symbol: "lines.measurement.horizontal", seconds: 1.2)
                self.rebuildInspectorBody()
            }
            zoomRow.append(deintBtn)
            inspectorPanel.addChipRow(zoomRow)

            let speedStepRow: [NSView] = [2.0, 2.5, 3.0].map { r in
                let b = PillButton(title: String(format: "长按 %.2g×", r), height: 24)
                b.setActive(abs(holdBoostSpeed - r) < 0.05)
                b.onPress = { [weak self] in
                    self?.holdBoostSpeed = r
                    UserDefaults.standard.set(r, forKey: "cinema.holdSpeed")
                    self?.rebuildInspectorBody()
                }
                return b
            } + [80.0, 85.0, 90.0].map { sec in
                let b = PillButton(title: "跳 +\(Int(sec))s", height: 24)
                b.setActive(abs(skipStepSeconds - sec) < 1)
                b.onPress = { [weak self] in
                    self?.skipStepSeconds = sec
                    UserDefaults.standard.set(sec, forKey: "cinema.skipStepSeconds")
                    self?.rebuildInspectorBody()
                }
                return b
            }
            inspectorPanel.addChipRow(speedStepRow)

            inspectorPanel.addSectionTitle("实用工具与外部打开")
            let shotChip = PillButton(title: "截图（⇧S）", height: 24)
            shotChip.onPress = { [weak self] in self?.takeScreenshot() }
            let abLabel: String = {
                if let a = abPointA, let b = abPointB {
                    return "A-B \(cinemaFmtTime(min(a, b)))→\(cinemaFmtTime(max(a, b)))"
                }
                if let a = abPointA { return "A点 \(cinemaFmtTime(a))" }
                return "A-B 循环"
            }()
            let abChip = PillButton(title: abLabel, height: 24)
            abChip.setActive(abState > 0)
            abChip.onPress = { [weak self] in self?.toggleABLoop() }
            let statChip = PillButton(title: "媒体诊断（I）", height: 24)
            statChip.setActive(!statsBox.isHidden)
            statChip.onPress = { [weak self] in self?.toggleStatsHUD() }
            let iinaChip = PillButton(title: "用 IINA 打开", height: 24)
            iinaChip.onPress = { [weak self] in self?.report(["type": "handoff", "app": "iina", "pos": self?.pos ?? 0], force: true) }
            let infuseChip = PillButton(title: "用 Infuse 打开", height: 24)
            infuseChip.onPress = { [weak self] in self?.report(["type": "handoff", "app": "infuse", "pos": self?.pos ?? 0], force: true) }
            inspectorPanel.addChipRow([shotChip, abChip, statChip, iinaChip, infuseChip])

            inspectorPanel.addSectionTitle("视频磁盘缓存")
            let cacheRow = NSStackView()
            cacheRow.spacing = 8
            cacheRow.alignment = .centerY
            let cacheInfo = NSTextField(labelWithString: "计算中…")
            cacheInfo.font = .monospacedDigitSystemFont(ofSize: 12, weight: .medium)
            cacheInfo.textColor = NSColor.white.withAlphaComponent(0.75)
            let clearCacheBtn = PillButton(title: "清空缓存", symbol: "trash", height: 24)
            clearCacheBtn.onPress = { [weak self, weak cacheInfo] in
                clearCacheBtn.isEnabled = false
                Task { @MainActor [weak self, weak cacheInfo] in
                    await CinemaDiskCache.shared.clearAsync()
                    cacheInfo?.stringValue = "已占用 \(CinemaPlaybackPolicy.formatCacheBytes(0))"
                    clearCacheBtn.isEnabled = true
                    self?.hud.show("已清空视频磁盘缓存", symbol: "trash", seconds: 1.4)
                }
            }
            cacheRow.addArrangedSubview(cacheInfo)
            cacheRow.addArrangedSubview(NSView())
            cacheRow.addArrangedSubview(clearCacheBtn)
            inspectorPanel.addFullWidth(cacheRow)
            Task { @MainActor [weak cacheInfo] in
                let bytes = await CinemaDiskCache.shared.currentBytesAsync()
                cacheInfo?.stringValue = "已占用 \(CinemaPlaybackPolicy.formatCacheBytes(bytes))"
            }
        }
    }

    func makeCandidateCard(
        title: String, subtitle: String, primaryLabel: String, secondaryLabel: String?,
        highlight: Bool = false, onPrimary: @escaping () -> Void, onSecondary: (() -> Void)?
    ) -> NSView {
        let box = NSView()
        box.wantsLayer = true
        box.layer?.cornerRadius = 9
        box.layer?.cornerCurve = .continuous
        box.layer?.backgroundColor = NSColor.white.withAlphaComponent(highlight ? 0.14 : 0.06).cgColor
        box.translatesAutoresizingMaskIntoConstraints = false

        let tLbl = NSTextField(labelWithString: title)
        tLbl.font = .systemFont(ofSize: 12, weight: .medium)
        tLbl.textColor = .white
        tLbl.lineBreakMode = .byTruncatingTail

        let sLbl = NSTextField(labelWithString: subtitle)
        sLbl.font = .systemFont(ofSize: 10.5, weight: .regular)
        sLbl.textColor = NSColor.white.withAlphaComponent(0.50)
        sLbl.lineBreakMode = .byTruncatingTail

        let leftCol = NSStackView(views: [tLbl, sLbl])
        leftCol.orientation = .vertical
        leftCol.alignment = .leading
        leftCol.spacing = 2

        let pBtn = PillButton(title: primaryLabel, height: 24)
        pBtn.setActive(highlight)
        pBtn.onPress = onPrimary
        var actions: [NSView] = [pBtn]
        if let secText = secondaryLabel, let secFn = onSecondary {
            let sBtn = PillButton(title: secText, height: 24)
            sBtn.onPress = secFn
            actions.append(sBtn)
        }
        let row = NSStackView(views: [leftCol, NSView()] + actions)
        row.alignment = .centerY
        row.spacing = 6
        row.translatesAutoresizingMaskIntoConstraints = false
        box.addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: box.leadingAnchor, constant: 9),
            row.trailingAnchor.constraint(equalTo: box.trailingAnchor, constant: -8),
            row.topAnchor.constraint(equalTo: box.topAnchor, constant: 7),
            row.bottomAnchor.constraint(equalTo: box.bottomAnchor, constant: -7),
        ])
        return box
    }

    func pickLocalSubtitle() {
        guard let win = window else { return }
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.beginSheetModal(for: win) { [weak self] res in
            guard let self, res == .OK, let url = panel.url else { self?.takeFocus(); return }
            self.core.command(["sub-add", url.path, "select", url.lastPathComponent])
            self.updateSubButtonActive()
            self.hud.show("已载入：\(url.lastPathComponent)", symbol: "captions.bubble.fill", seconds: 1.8)
            self.rebuildInspectorBody()
            self.takeFocus()
        }
    }

    func addDanmakuBlockRules(_ rules: [String]) {
        var current = danmakuView.blockRules
        var added = 0
        for r in rules where !r.isEmpty && !current.contains(r) {
            current.append(r)
            added += 1
        }
        guard added > 0 else { return }
        danmakuView.blockRules = current
        UserDefaults.standard.set(current, forKey: "cinema.dmBlockRules")
        hud.show("已添加 \(added) 条弹幕屏蔽规则", symbol: "nosign", seconds: 1.5)
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .danmaku { rebuildInspectorBody() }
    }

    func removeDanmakuBlockRule(_ rule: String) {
        let next = danmakuView.blockRules.filter { $0 != rule }
        danmakuView.blockRules = next
        UserDefaults.standard.set(next, forKey: "cinema.dmBlockRules")
        if !inspectorPanel.isHidden && inspectorPanel.activeTab == .danmaku { rebuildInspectorBody() }
    }
}

/// 画面色彩调节滑块行（不抢键盘焦点，拖动实时回调 mpv，无需重建面板）。
private final class CinemaColorSliderRow: NSView {
    private let valueLabel = NSTextField(labelWithString: "0")
    private let slider = NSSlider(value: 0, minValue: -100, maxValue: 100, target: nil, action: nil)
    private let onChange: (Double) -> Void

    init(title: String, value: Double, onChange: @escaping (Double) -> Void) {
        self.onChange = onChange
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false

        let nameLabel = NSTextField(labelWithString: title)
        nameLabel.font = .systemFont(ofSize: 12, weight: .medium)
        nameLabel.textColor = NSColor.white.withAlphaComponent(0.78)
        nameLabel.translatesAutoresizingMaskIntoConstraints = false
        nameLabel.widthAnchor.constraint(equalToConstant: 48).isActive = true

        slider.doubleValue = value
        slider.isContinuous = true
        slider.controlSize = .small
        slider.refusesFirstResponder = true
        slider.appearance = NSAppearance(named: .darkAqua)
        slider.target = self
        slider.action = #selector(sliderChanged)

        valueLabel.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .medium)
        valueLabel.textColor = NSColor.white.withAlphaComponent(0.72)
        valueLabel.alignment = .right
        valueLabel.translatesAutoresizingMaskIntoConstraints = false
        valueLabel.widthAnchor.constraint(equalToConstant: 36).isActive = true
        updateReadout(value)

        let row = NSStackView(views: [nameLabel, slider, valueLabel])
        row.spacing = 8
        row.alignment = .centerY
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor),
            row.trailingAnchor.constraint(equalTo: trailingAnchor),
            row.topAnchor.constraint(equalTo: topAnchor, constant: 2),
            row.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -2),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    private func updateReadout(_ v: Double) {
        let iv = Int(v.rounded())
        valueLabel.stringValue = iv > 0 ? "+\(iv)" : "\(iv)"
    }

    @objc private func sliderChanged() {
        let v = slider.doubleValue.rounded()
        updateReadout(v)
        onChange(v)
    }
}
