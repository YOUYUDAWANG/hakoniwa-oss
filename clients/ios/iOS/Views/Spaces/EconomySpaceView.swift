import Charts
import PhotosUI
import SwiftUI
import UIKit

/// 账本与经营（作为「更多」二级页推入，原生液态玻璃分段胶囊切换四本账）。
struct EconomySpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    enum BookTab: String, CaseIterable, Identifiable, Hashable {
        case personal, daigou, partner, mercari
        var id: String { rawValue }
        var title: String {
            switch self {
            case .personal: "个人收支"
            case .daigou: "代购"
            case .partner: "合伙卡牌"
            case .mercari: "自营生意"
            }
        }
        var bookName: String {
            switch self {
            case .personal: "个人收支"
            case .daigou: "代购"
            case .partner: "合伙卡牌"
            case .mercari: "自营生意"
            }
        }
    }

    private struct DrillTarget: Identifiable {
        var kind: String
        var ident: String
        var title: String
        var id: String { "\(kind):\(ident)" }
    }

    @State private var tab: BookTab
    @State private var addingTx = false
    @State private var editingTx: EconomyRecentItem?
    @State private var drillTarget: DrillTarget?

    init(initialBook: BookTab = .personal) {
        _tab = State(initialValue: initialBook)
    }

    var body: some View {
        Group {
            if !life.owner {
                VStack(spacing: 12) {
                    Spacer()
                    Text("解锁后查看四本账与收支明细。").hkFont(15).foregroundStyle(palette.inkMuted)
                    SpaceActionPill(label: "解锁箱庭", style: .primary) {
                        Task { await life.loginWithPasskey() }
                    }
                    Spacer()
                }
            } else {
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 22) {
                        if let err = life.spaceErrors[.economy] {
                            SpaceStatusBanner(message: err) {
                                Task { await life.loadSpace(.economy, force: true) }
                            }
                        }

                        if life.spaceLoading.contains(.economy) && life.observatory == nil {
                            ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, minHeight: 160)
                        } else if let obs = life.observatory {
                            switch tab {
                            case .personal:
                                personalFinanceSection(obs.personalFinance)
                            case .daigou:
                                daigouSection(obs.books?.daigou)
                            case .partner:
                                businessBookSection(obs.books?.partner, emptyHint: "合伙卡牌账目前没有近 30 天记录。", sheetKind: "book_partner")
                            case .mercari:
                                mercariAndOwnSection(obs.mercariStudio, own: obs.books?.own)
                            }
                        } else {
                            Text("暂时读不到经济数据。")
                                .hkFont(14.5)
                                .foregroundStyle(palette.inkMuted)
                        }
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 8)
                    .padding(.bottom, 30)
                }
                .hkScrollEdgeSoft(.top)
                .hkTopSafeAreaBar {
                    SpaceSegmentedControl(items: BookTab.allCases, selection: $tab) { $0.title }
                        .padding(.horizontal, 18)
                        .padding(.top, 4)
                        .padding(.bottom, 8)
                }
                .refreshable {
                    await life.loadSpace(.economy, force: true)
                }
            }
        }
        .background { MusePageBackdrop() }
        .navigationTitle("账本")
        .workShelf(for: .economy)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if life.owner {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        HibiHaptics.light()
                        addingTx = true
                    } label: {
                        Image(systemName: "plus")
                    }
                    .accessibilityLabel("记一笔账")
                }
            }
        }
        .task {
            await life.loadSpace(.economy)
        }
        .sheet(isPresented: $addingTx) {
            TransactionEditorSheet(existing: nil, defaultBook: tab.bookName)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
        .sheet(item: $editingTx) { item in
            TransactionEditorSheet(existing: item, defaultBook: item.book)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
        .sheet(item: $drillTarget) { target in
            CellarDrilldownSheet(kind: target.kind, ident: target.ident, fallbackTitle: target.title)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    // MARK: - 1. 个人生活账

    @ViewBuilder
    private func personalFinanceSection(_ block: OwnerFinanceBlock?) -> some View {
        if let block {
            HStack(alignment: .top, spacing: 16) {
                SpaceMetricBlock(
                    label: "本月已花",
                    value: formatSpent(block),
                    sub: block.expenseNote.isEmpty ? (block.note.isEmpty ? nil : block.note) : block.expenseNote,
                    hero: true
                )
                if let rem = block.budgetRemaining, block.budgetTotal > 0 {
                    SpaceMetricBlock(
                        label: "预算余量",
                        value: SpaceMoneyFormat.format(rem, currency: block.currency),
                        sub: "月预算 \(SpaceMoneyFormat.format(block.budgetTotal, currency: block.currency))",
                        tone: rem >= 0 ? palette.mint : palette.coral
                    )
                } else if block.upcomingSubTotal > 0 {
                    SpaceMetricBlock(
                        label: "月固定订阅",
                        value: SpaceMoneyFormat.format(block.upcomingSubTotal, currency: block.currency)
                    )
                }
            }

            if !block.dailySeries.isEmpty {
                trendChartCard(title: "近 30 天每日支出", series: block.dailySeries, accent: palette.accent)
            }

            let reconciled = reconciledCategories(block.categories, total: block.monthSpent, currency: block.currency)
            if !reconciled.isEmpty {
                SpaceThinRule()
                VStack(alignment: .leading, spacing: 12) {
                    SpaceSectionTitle(title: "支出去向", count: reconciled.count)
                    ForEach(reconciled) { cat in
                        if cat.name == "其余" {
                            categoryBarRow(cat)
                        } else {
                            Button {
                                drillTarget = DrillTarget(kind: "personal_finance", ident: "category:\(cat.name)", title: "个人 · \(cat.name)")
                            } label: {
                                categoryBarRow(cat)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }

            recentTransactionsList(block.recentItems, title: "近期个人流水")
        } else {
            Text("个人生活账目前读不到。").hkFont(14.5).foregroundStyle(palette.inkMuted)
        }
    }

    // MARK: - 2. 代购垫资账

    @ViewBuilder
    private func daigouSection(_ book: DaigouBookBlock?) -> some View {
        if let book {
            HStack(alignment: .top, spacing: 16) {
                SpaceMetricBlock(
                    label: "尚未收回垫资",
                    value: formatCurrencyMap(book.outstandingByCurrency),
                    sub: "累计垫付 \(formatCurrencyMap(book.paidByCurrency))",
                    tone: (book.outstandingByCurrency.values.reduce(0, +) > 0) ? palette.accentText : palette.mint,
                    hero: true
                )
                SpaceMetricBlock(
                    label: "本月已垫",
                    value: formatCurrencyMap(book.paidMonthByCurrency),
                    sub: "已收回 \(formatCurrencyMap(book.backByCurrency))"
                )
            }
            if !book.note.isEmpty {
                Text(book.note).hkFont(13.5).foregroundStyle(palette.inkMuted)
            }
            recentTransactionsList(book.items, title: "代购流水")
        } else {
            Text("代购账目前没有记录。点右上角「记一笔」可直接记入代购账本。").hkFont(14.5).foregroundStyle(palette.inkMuted)
        }
    }

    // MARK: - 3. 合伙卡牌账

    @ViewBuilder
    private func businessBookSection(_ book: BusinessBookBlock?, emptyHint: String, sheetKind: String) -> some View {
        if let book {
            HStack(alignment: .top, spacing: 16) {
                SpaceMetricBlock(
                    label: "30 天实收",
                    value: SpaceMoneyFormat.format(book.received30d, currency: book.currency),
                    sub: book.orders30d > 0 ? "\(book.orders30d) 笔成交" : "近 30 天",
                    hero: true
                )
                if let profit = book.profitJpy, book.costMissing == 0 {
                    SpaceMetricBlock(
                        label: "你的利润",
                        value: SpaceMoneyFormat.format(profit, currency: "JPY"),
                        sub: "支出 \(SpaceMoneyFormat.format(book.spent30d, currency: "JPY"))",
                        tone: profit >= 0 ? palette.mint : palette.coral
                    )
                } else {
                    SpaceMetricBlock(
                        label: "30 天支出",
                        value: SpaceMoneyFormat.format(book.spent30d, currency: "JPY"),
                        sub: book.costMissing > 0 ? "\(book.costMissing) 笔待补成本" : nil
                    )
                }
            }

            if !book.gaps.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(book.gaps, id: \.self) { gap in
                        Text("· \(gap)")
                            .hkFont(12.5)
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }

            if !book.series.isEmpty {
                trendChartCard(title: "近 30 天每日实收", series: book.series, accent: palette.mint)
            }

            if !book.categories.isEmpty {
                SpaceThinRule()
                VStack(alignment: .leading, spacing: 12) {
                    SpaceSectionTitle(title: "支出构成", count: book.categories.count)
                    ForEach(book.categories.prefix(6)) { cat in
                        Button {
                            drillTarget = DrillTarget(kind: sheetKind, ident: "category:\(cat.name)", title: "\(book.book) · \(cat.name)")
                        } label: {
                            categoryBarRow(cat)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            recentTransactionsList(book.recentItems, title: "\(book.book)流水")
        } else {
            Text(emptyHint).hkFont(14.5).foregroundStyle(palette.inkMuted)
        }
    }

    // MARK: - 4. 自营生意与煤炉经营（严格对齐真实字段，绝不显示假 ¥0 利润）

    @ViewBuilder
    private func mercariAndOwnSection(_ mc: MercariStudioBlock?, own: BusinessBookBlock?) -> some View {
        if let mc {
            HStack(alignment: .top, spacing: 16) {
                SpaceMetricBlock(
                    label: "30 天回款实收",
                    value: SpaceMoneyFormat.format(mc.received30d, currency: "JPY"),
                    sub: mc.settledCount > 0 ? "已结算 \(mc.settledCount) 单" : "近 30 天结算口径",
                    tone: mc.received30d > 0 ? palette.mint : palette.inkPrimary,
                    hero: true
                )
                SpaceMetricBlock(
                    label: "在途待结算",
                    value: SpaceMoneyFormat.format(mc.inTransitTotal, currency: "JPY"),
                    sub: mc.awaitingShipmentCount > 0 ? "\(mc.awaitingShipmentCount) 单待发货" : "采购 \(SpaceMoneyFormat.format(mc.purchases30d, currency: "JPY"))"
                )
            }

            if let shop = mc.shop, (shop.mine?.costMissing ?? 0) > 0 || shop.netMissing > 0 {
                let notes = [
                    (shop.mine?.costMissing ?? 0) > 0 ? "\(shop.mine?.costMissing ?? 0) 笔共同/自营单缺进货成本，暂不伪造净利" : nil,
                    shop.netMissing > 0 ? "\(shop.netMissing) 笔待同步平台结算明细" : nil,
                ].compactMap { $0 }
                Text(notes.joined(separator: " · "))
                    .hkFont(12.5)
                    .foregroundStyle(palette.inkMuted)
            }

            if !mc.dailySeries.isEmpty {
                trendChartCard(title: "近 30 天回款走势", series: mc.dailySeries, accent: palette.mint)
            }

            if !mc.funnel.isEmpty {
                SpaceThinRule()
                let maxCount = max(1, mc.funnel.map(\.count).max() ?? 1)
                VStack(alignment: .leading, spacing: 12) {
                    SpaceSectionTitle(title: "订单漏斗", count: mc.funnel.count, trailing: "点按看订单")
                    ForEach(mc.funnel) { stage in
                        Button {
                            drillTarget = DrillTarget(kind: "mercari", ident: "stage:\(stage.stage)", title: "煤炉 · \(stage.label)")
                        } label: {
                            VStack(alignment: .leading, spacing: 5) {
                                HStack {
                                    Text(stage.label)
                                        .hkFont(14.5, .medium)
                                        .foregroundStyle(palette.inkPrimary)
                                    Spacer()
                                    if stage.amount > 0 {
                                        Text(SpaceMoneyFormat.format(stage.amount, currency: "JPY"))
                                            .hkFont(13.5, .regular, mono: true)
                                            .foregroundStyle(palette.inkMuted)
                                    }
                                    Text("\(stage.count) 单")
                                        .hkFont(14.5, .bold, mono: true)
                                        .foregroundStyle(palette.inkPrimary)
                                        .frame(minWidth: 52, alignment: .trailing)
                                }
                                GeometryReader { g in
                                    ZStack(alignment: .leading) {
                                        Capsule().fill(palette.surfaceMuted).frame(height: 6)
                                        Capsule().fill(stage.stage == "settled" ? palette.mint : palette.inkSecondary.opacity(0.65))
                                            .frame(width: stage.count > 0 ? max(8, g.size.width * CGFloat(stage.count) / CGFloat(maxCount)) : 0, height: 6)
                                    }
                                }
                                .frame(height: 6)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            if let own, !own.recentItems.isEmpty {
                recentTransactionsList(own.recentItems, title: "自营采购与流水")
            }
        } else {
            Text("煤炉经营数据目前读不到。").hkFont(14.5).foregroundStyle(palette.inkMuted)
        }
    }

    // MARK: - 共用图表与列表部件

    private func trendChartCard(title: String, series: [EconomyDailyPoint], accent: Color) -> some View {
        EconomyInteractiveTrendChart(title: title, series: series, accent: accent)
    }

    private func categoryBarRow(_ cat: EconomyCategory) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                Text(cat.name)
                    .hkFont(14.5, .medium)
                    .foregroundStyle(palette.inkPrimary)
                Spacer()
                Text(SpaceMoneyFormat.format(cat.amount, currency: cat.currency))
                    .hkFont(14.5, .semibold, mono: true)
                    .foregroundStyle(palette.inkPrimary)
                if cat.ratio > 0 {
                    Text("\(cat.ratio)%")
                        .hkFont(12, .medium, mono: true)
                        .foregroundStyle(palette.inkMuted)
                        .frame(width: 36, alignment: .trailing)
                }
            }
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    Capsule().fill(palette.surfaceMuted).frame(height: 5)
                    Capsule().fill(palette.inkPrimary.opacity(0.75))
                        .frame(width: max(5, g.size.width * CGFloat(min(100, max(0, cat.ratio))) / 100.0), height: 5)
                }
            }
            .frame(height: 5)
        }
        .contentShape(Rectangle())
    }

    @ViewBuilder
    private func recentTransactionsList(_ items: [EconomyRecentItem], title: String) -> some View {
        if !items.isEmpty {
            SpaceThinRule()
            VStack(alignment: .leading, spacing: 12) {
                SpaceSectionTitle(title: title, count: items.count)
                ForEach(Array(items.prefix(20).enumerated()), id: \.element.id) { idx, item in
                    if idx > 0 { SpaceThinRule() }
                    Button {
                        editingTx = item
                    } label: {
                        HStack(alignment: .firstTextBaseline, spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(item.merchant)
                                    .hkFont(15, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                                    .lineLimit(1)
                                Text([item.date, item.category, item.person].filter { !$0.isEmpty }.joined(separator: " · "))
                                    .hkFont(12.5)
                                    .foregroundStyle(palette.inkMuted)
                            }
                            Spacer(minLength: 6)
                            Text((item.direction == "收入" ? "+" : "") + SpaceMoneyFormat.format(item.amount, currency: item.currency))
                                .hkFont(15, .semibold, mono: true)
                                .foregroundStyle(item.direction == "收入" ? palette.mint : palette.inkPrimary)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    /// 分类合计自动闭合：如果前 6 项之和小于总花费，补上「其余」一行，绝不让数字对不上账。
    private func reconciledCategories(_ raw: [EconomyCategory], total: Double?, currency: String) -> [EconomyCategory] {
        var top = Array(raw.prefix(6))
        guard let total, total > 0, !top.isEmpty else { return top }
        let shownSum = top.filter { $0.currency == currency }.reduce(0.0) { $0 + $1.amount }
        let remainder = total - shownSum
        if remainder > 1 {
            let pct = Int(((remainder / total) * 100).rounded())
            top.append(EconomyCategory(name: "其余", amount: remainder, currency: currency, ratio: max(1, pct)))
        }
        return top
    }

    private func formatSpent(_ block: OwnerFinanceBlock) -> String {
        if let spent = block.monthSpent {
            return SpaceMoneyFormat.format(spent, currency: block.currency)
        }
        if !block.monthSpentByCurrency.isEmpty {
            return formatCurrencyMap(block.monthSpentByCurrency)
        }
        return "读不到"
    }

    private func formatCurrencyMap(_ map: [String: Double]) -> String {
        let nonZero = map.filter { abs($0.value) >= 0.01 }.sorted { $0.value > $1.value }
        guard !nonZero.isEmpty else { return "¥0" }
        return nonZero.prefix(2).map { SpaceMoneyFormat.format($0.value, currency: $0.key) }.joined(separator: " + ")
    }
}

/// 支持手指按住左右滑动读数的走势图（Apple Stocks 式顶栏实时读数 + 触觉刻度反馈，零遮挡气泡）。
private struct EconomyInteractiveTrendChart: View {
    @Environment(\.hkPalette) private var palette
    let title: String
    let series: [EconomyDailyPoint]
    let accent: Color
    var currency: String = "JPY"

    @State private var selectedDate: String?

    private var activePoint: EconomyDailyPoint? {
        guard let selectedDate else { return nil }
        return series.first { $0.date == selectedDate }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                SpaceSectionTitle(title: title)
                Spacer(minLength: 8)
                if let pt = activePoint {
                    Text("\(String(pt.date.suffix(5))) · \(SpaceMoneyFormat.format(pt.amount, currency: currency))")
                        .hkFont(13, .semibold, mono: true)
                        .foregroundStyle(palette.inkPrimary)
                } else {
                    Text("按住滑动读数")
                        .hkFont(11.5)
                        .foregroundStyle(palette.inkMuted)
                }
            }

            Chart {
                ForEach(series) { pt in
                    AreaMark(
                        x: .value("日期", pt.date),
                        y: .value("金额", pt.amount)
                    )
                    .interpolationMethod(.monotone)
                    .foregroundStyle(
                        LinearGradient(colors: [accent.opacity(0.28), accent.opacity(0.01)], startPoint: .top, endPoint: .bottom)
                    )
                    LineMark(
                        x: .value("日期", pt.date),
                        y: .value("金额", pt.amount)
                    )
                    .interpolationMethod(.monotone)
                    .lineStyle(StrokeStyle(lineWidth: 2))
                    .foregroundStyle(accent)
                }

                if let pt = activePoint {
                    RuleMark(x: .value("日期", pt.date))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                        .foregroundStyle(palette.inkMuted)
                    PointMark(
                        x: .value("日期", pt.date),
                        y: .value("金额", pt.amount)
                    )
                    .symbolSize(52)
                    .foregroundStyle(accent)
                }
            }
            .chartXSelection(value: $selectedDate)
            .chartXAxis(.hidden)
            .chartYAxis {
                AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { _ in
                    AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3, 3]))
                        .foregroundStyle(palette.divider)
                    AxisValueLabel()
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundStyle(palette.inkMuted)
                }
            }
            .frame(height: 136)
            .onChange(of: selectedDate) { _, next in
                if next != nil { HibiHaptics.selection() }
            }
        }
    }
}

/// 原生记一笔 / 改账 / 挪账本 / 删记录表单（直通 /api/c/transactions）。
private struct TransactionEditorSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let existing: EconomyRecentItem?
    private static let books = ["个人收支", "代购", "合伙卡牌", "自营生意"]
    private static let currencies = ["JPY", "CNY", "USD", "EUR", "HKD"]
    private static let directions = ["支出", "收入", "转账"]
    private static let categories = ["餐饮", "日用", "交通", "住房", "通讯订阅", "数码", "医疗", "学业科研", "娱乐", "人情", "公司经营", "收入", "转账", "其他"]

    @State private var book: String
    @State private var merchant: String
    @State private var amountText: String
    @State private var currency: String
    @State private var direction: String
    @State private var category: String
    @State private var date: Date
    @State private var note: String
    @State private var saving = false
    @State private var confirmingDelete = false
    @State private var errText: String?
    @State private var pickedPhoto: PhotosPickerItem?
    @State private var showingCamera = false
    @State private var parsingReceipt = false
    @State private var parsedHint: String?

    init(existing: EconomyRecentItem?, defaultBook: String) {
        self.existing = existing
        _book = State(initialValue: Self.books.contains(existing?.book ?? "") ? (existing?.book ?? defaultBook) : defaultBook)
        _merchant = State(initialValue: existing?.merchant ?? "")
        _amountText = State(initialValue: existing.map { $0.amount == floor($0.amount) ? String(Int($0.amount)) : String($0.amount) } ?? "")
        _currency = State(initialValue: existing?.currency ?? "JPY")
        _direction = State(initialValue: existing?.direction ?? "支出")
        _category = State(initialValue: existing?.category.isEmpty == false ? (existing?.category ?? "餐饮") : "餐饮")
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyy-MM-dd"
        _date = State(initialValue: existing.flatMap { fmt.date(from: $0.date) } ?? Date())
        _note = State(initialValue: existing?.note ?? "")
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let errText {
                        Text(errText).hkFont(13).foregroundStyle(palette.coral)
                    }

                    if existing == nil {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 8) {
                                PhotosPicker(selection: $pickedPhoto, matching: .images) {
                                    HStack(spacing: 6) {
                                        if parsingReceipt {
                                            ProgressView().controlSize(.small)
                                        } else {
                                            Image(systemName: "doc.text.viewfinder")
                                                .font(.system(size: 14, weight: .semibold))
                                        }
                                        Text(parsingReceipt ? "正在识图…" : "选小票 / 支付截图填表")
                                            .hkFont(13.5, .semibold)
                                    }
                                    .foregroundStyle(palette.inkPrimary)
                                    .padding(.horizontal, 13)
                                    .padding(.vertical, 9)
                                    .background(palette.surface, in: Capsule())
                                }
                                .disabled(parsingReceipt || saving)

                                if UIImagePickerController.isSourceTypeAvailable(.camera) {
                                    Button {
                                        showingCamera = true
                                    } label: {
                                        HStack(spacing: 5) {
                                            Image(systemName: "camera.fill")
                                                .font(.system(size: 13, weight: .semibold))
                                            Text("拍小票")
                                                .hkFont(13.5, .semibold)
                                        }
                                        .foregroundStyle(palette.inkPrimary)
                                        .padding(.horizontal, 13)
                                        .padding(.vertical, 9)
                                        .background(palette.surface, in: Capsule())
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(parsingReceipt || saving)
                                }
                            }
                            if let parsedHint {
                                Text(parsedHint)
                                    .hkFont(12.5)
                                    .foregroundStyle(palette.mint)
                            }
                        }
                    }

                    VStack(alignment: .leading, spacing: 6) {
                        Text("所属账本")
                            .hkFont(12.5, .semibold)
                            .foregroundStyle(palette.inkMuted)
                        WrappingFlowRow(spacing: 8) {
                            ForEach(Self.books, id: \.self) { bk in
                                SpaceActionPill(label: bk, style: book == bk ? .recommended : .secondary) {
                                    book = bk
                                }
                            }
                        }
                    }

                    TextField("商家 / 摘要（如 松屋、Suica、进货）", text: $merchant)
                        .hkFont(16, .medium)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    HStack(spacing: 10) {
                        TextField("金额", text: $amountText)
                            .keyboardType(.decimalPad)
                            .hkFont(22, .bold, mono: true)
                            .padding(12)
                            .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                        Picker("币种", selection: $currency) {
                            ForEach(Self.currencies, id: \.self) { Text($0).tag($0) }
                        }
                        .pickerStyle(.menu)
                        .padding(.horizontal, 10)
                        .frame(height: 50)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }

                    HStack(spacing: 10) {
                        Picker("方向", selection: $direction) {
                            ForEach(Self.directions, id: \.self) { Text($0).tag($0) }
                        }
                        .pickerStyle(.segmented)
                    }

                    HStack(spacing: 10) {
                        Picker("分类", selection: $category) {
                            ForEach(Self.categories, id: \.self) { Text($0).tag($0) }
                        }
                        .pickerStyle(.menu)
                        .padding(.horizontal, 12)
                        .frame(height: 42)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                        Spacer()
                        DatePicker("", selection: $date, displayedComponents: .date)
                            .labelsHidden()
                    }

                    TextField("备注（加密封存，选填）", text: $note, axis: .vertical)
                        .hkFont(14.5)
                        .lineLimit(2...4)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    if let existing, Int(existing.id) != nil {
                        Button("删除这条记录", role: .destructive) {
                            confirmingDelete = true
                        }
                        .hkFont(14.5, .medium)
                        .padding(.top, 8)
                    }
                }
                .padding(18)
            }
            .scrollDismissesKeyboard(.interactively)
            .hkKeyboardDismissToolbar()
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(existing == nil ? "记一笔" : "修改记录")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "保存中…" : "保存") { save() }
                        .disabled(saving)
                }
            }
            .confirmationDialog("确认删除这条账目？", isPresented: $confirmingDelete, titleVisibility: .visible) {
                Button("删除", role: .destructive) {
                    guard let id = existing?.id else { return }
                    Task {
                        do {
                            try await life.deleteTransaction(id: id)
                            dismiss()
                        } catch {
                            errText = error.localizedDescription
                        }
                    }
                }
                Button("取消", role: .cancel) {}
            }
            .onChange(of: pickedPhoto) { _, item in
                guard let item else { return }
                Task {
                    if let raw = try? await item.loadTransferable(type: Data.self),
                       let uiImg = UIImage(data: raw) {
                        await recognizeReceipt(image: uiImg)
                    }
                    pickedPhoto = nil
                }
            }
            .fullScreenCover(isPresented: $showingCamera) {
                ReceiptCameraSheet { img in
                    showingCamera = false
                    if let img {
                        Task { await recognizeReceipt(image: img) }
                    }
                }
                .ignoresSafeArea()
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
    }

    private func recognizeReceipt(image: UIImage) async {
        guard let jpeg = Self.compressedJPEG(from: image) else {
            errText = "未能读取这张图片"
            return
        }
        parsingReceipt = true
        errText = nil
        parsedHint = nil
        defer { parsingReceipt = false }
        do {
            let draft = try await life.parseReceiptImage(jpegData: jpeg, defaultBook: book, hint: note)
            if Self.books.contains(draft.book) { book = draft.book }
            if !draft.merchant.isEmpty { merchant = draft.merchant }
            if draft.amount > 0 {
                amountText = draft.amount == floor(draft.amount) ? String(Int(draft.amount)) : String(draft.amount)
            }
            if Self.currencies.contains(draft.currency) { currency = draft.currency }
            if Self.directions.contains(draft.direction) { direction = draft.direction }
            if Self.categories.contains(draft.category) { category = draft.category }
            let fmt = DateFormatter()
            fmt.locale = Locale(identifier: "en_US_POSIX")
            fmt.dateFormat = "yyyy-MM-dd"
            if let d = fmt.date(from: draft.onDate) { date = d }
            if !draft.note.isEmpty && note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                note = draft.note
            }
            HibiHaptics.success()
            parsedHint = "已自动填入「\(book)」，核对无误点右上「保存」即可入账"
        } catch {
            errText = error.localizedDescription
        }
    }

    private static func compressedJPEG(from image: UIImage) -> Data? {
        let maxSide: CGFloat = 1600
        let w = image.size.width * image.scale
        let h = image.size.height * image.scale
        let longest = max(w, h)
        if longest <= maxSide || longest <= 0 {
            return image.jpegData(compressionQuality: 0.82)
        }
        let ratio = maxSide / longest
        let target = CGSize(width: round(w * ratio), height: round(h * ratio))
        let fmt = UIGraphicsImageRendererFormat.default()
        fmt.scale = 1
        return UIGraphicsImageRenderer(size: target, format: fmt).image { _ in
            image.draw(in: CGRect(origin: .zero, size: target))
        }.jpegData(compressionQuality: 0.82)
    }

    private func save() {
        guard let amt = Double(amountText.trimmingCharacters(in: .whitespacesAndNewlines)), amt > 0 else {
            errText = "请填写大于 0 的金额"
            return
        }
        saving = true
        errText = nil
        let dateStr = HakoniwaModel.todayDateString(from: date)
        Task {
            do {
                try await life.saveTransaction(
                    id: existing?.id,
                    book: book,
                    merchant: merchant.trimmingCharacters(in: .whitespacesAndNewlines),
                    amount: amt,
                    currency: currency,
                    direction: direction,
                    category: category,
                    onDate: dateStr,
                    note: note.trimmingCharacters(in: .whitespacesAndNewlines)
                )
                dismiss()
            } catch {
                errText = error.localizedDescription
            }
            saving = false
        }
    }
}

private struct ReceiptCameraSheet: UIViewControllerRepresentable {
    var onPick: (UIImage?) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(onPick: onPick) }

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = .camera
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {}

    final class Coordinator: NSObject, UINavigationControllerDelegate, UIImagePickerControllerDelegate {
        let onPick: (UIImage?) -> Void
        init(onPick: @escaping (UIImage?) -> Void) { self.onPick = onPick }
        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            onPick(info[.originalImage] as? UIImage)
        }
        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) {
            onPick(nil)
        }
    }
}
