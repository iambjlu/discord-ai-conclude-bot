// app/AppModel.swift
// 兩個 bot 的總管：常駐的 tagged_reply.py ＋ 定時執行的 server.py，以及 .env 與排程設定。
import AppKit
import Foundation
import ServiceManagement

@MainActor
final class AppModel: ObservableObject {
    static let forceFlags: [(env: String, title: String)] = [
        ("FORCE_AI_SUMMARY", "AI 總結"),
        ("FORCE_DAILY_QUOTE", "每日金句"),
        ("FORCE_DAILY_AI_SUMMARY", "每日摘要彙整"),
        ("FORCE_LINK_SCREENSHOT", "連結截圖"),
        ("FORCE_WEATHER_FORECAST", "天氣預報"),
    ]

    let tagged = BotRunner(id: "tagged_reply", title: "標注回覆", script: "tagged_reply.py", keepAlive: true)
    let server = BotRunner(id: "server", title: "排程任務", script: "server.py", keepAlive: false, maxRuntime: 45 * 60)

    // 偏好（每台電腦各自，存 UserDefaults）
    @Published var scheduleEnabled: Bool { didSet { UserDefaults.standard.set(scheduleEnabled, forKey: "scheduleEnabled") } }
    @Published var intervalHours: Int { didSet { UserDefaults.standard.set(intervalHours, forKey: "intervalHours") } }
    @Published var minuteOffset: Int { didSet { UserDefaults.standard.set(minuteOffset, forKey: "minuteOffset") } }
    @Published var autoStartTagged: Bool { didSet { UserDefaults.standard.set(autoStartTagged, forKey: "autoStartTagged") } }
    @Published var showWindowOnLaunch: Bool { didSet { UserDefaults.standard.set(showWindowOnLaunch, forKey: "showWindowOnLaunch") } }
    /// 渲染圖片用的瀏覽器：auto／chrome／edge／brave／chromium（auto 時不設定，交給 renderer.py 自動偵測或 bot.env 的 BOT_BROWSER）
    @Published var browserChoice: String { didSet { UserDefaults.standard.set(browserChoice, forKey: "browserChoice") } }
    static let browserOptions: [(id: String, title: String, app: String?)] = [
        ("auto", "自動（Chrome → Edge → Brave → 內建 Chromium）", nil),
        ("chrome", "Google Chrome", "Google Chrome"),
        ("edge", "Microsoft Edge", "Microsoft Edge"),
        ("brave", "Brave", "Brave Browser"),
        ("chromium", "Playwright 內建 Chromium", nil),
    ]
    static func isInstalled(_ appName: String) -> Bool {
        let fm = FileManager.default
        return fm.fileExists(atPath: "/Applications/\(appName).app")
            || fm.fileExists(atPath: NSHomeDirectory() + "/Applications/\(appName).app")
    }
    @Published var logMaxLines: Int {
        didSet {
            UserDefaults.standard.set(logMaxLines, forKey: "logMaxLines")
            tagged.trimLogs(); server.trimLogs()
        }
    }
    static let logMaxLinesOptions = [0, 100, 300, 500, 1000, 3000]
    @Published var logToDisk: Bool { didSet { UserDefaults.standard.set(logToDisk, forKey: "logToDisk") } }
    @Published var loginItem: Bool = SMAppService.mainApp.status == .enabled
    @Published var loginItemError: String?

    @Published var permissions: [PermissionKind: PermissionStatus] = [:]
    private let localNetworkProbe = LocalNetworkProbe()

    // .env
    @Published var envText: String = ""
    @Published var envAvailability: EnvStore.Availability = .missing
    @Published var envMessage: String = ""

    @Published var lastServerRun: Date? = UserDefaults.standard.object(forKey: "lastServerRun") as? Date
    private var lastSlot: String = UserDefaults.standard.string(forKey: "lastSlot") ?? ""
    private var timer: Timer?

    init() {
        let d = UserDefaults.standard
        scheduleEnabled = d.object(forKey: "scheduleEnabled") as? Bool ?? true
        intervalHours = d.object(forKey: "intervalHours") as? Int ?? 2
        minuteOffset = d.object(forKey: "minuteOffset") as? Int ?? 3
        autoStartTagged = d.object(forKey: "autoStartTagged") as? Bool ?? true
        logToDisk = d.bool(forKey: "logToDisk")
        logMaxLines = d.object(forKey: "logMaxLines") as? Int ?? 500
        browserChoice = d.string(forKey: "browserChoice") ?? "auto"
        showWindowOnLaunch = d.object(forKey: "showWindowOnLaunch") as? Bool ?? true
        AppModel.current = self
        // 啟動時視為「這一輪已處理」，避免一開 App 就自動跑排程（會發總結打擾別人）
        if let slot = currentSlot(Date()) { lastSlot = slot.id }
        refreshEnv()
        startTimer()
    }

    private func startTimer() {
        // 排程是以分鐘為單位，不需要頻繁醒來；放寬 tolerance 讓系統把喚醒合併，閒置更省電
        let t = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { _ in
            MainActor.assumeIsolated { AppModel.current?.tick() }
        }
        t.tolerance = 20
        timer = t
        tick()
    }

    // MARK: - .env

    func refreshEnv() {
        envAvailability = EnvStore.availability()
        switch envAvailability {
        case .ready:
            envText = EnvStore.read() ?? ""
            envMessage = ""
        case .downloading: envMessage = "正在從 iCloud 下載設定檔…"
        case .missing: envMessage = "iCloud 上還沒有設定檔，請在「設定檔」頁建立"
        }
    }

    /// 存檔；restart 為 true 時，標注回覆有在跑就重新啟動讓新設定生效，否則等下次啟動才套用
    func saveEnv(restart: Bool = true) {
        do {
            try EnvStore.write(envText)
            envAvailability = .ready
            envMessage = "已儲存到 iCloud Drive"
            guard tagged.isRunning else { return }
            if restart { restartTagged() } else { envMessage = "已儲存，標注回覆下次啟動時生效" }
        } catch {
            envMessage = "儲存失敗：\(error.localizedDescription)"
        }
    }

    private func botEnv(extra: [String: String] = [:]) -> [String: String] {
        var e = extra
        e["BOT_ENV_FILE"] = EnvStore.file.path
        if browserChoice != "auto" { e["BOT_BROWSER"] = browserChoice }
        return e
    }

    /// bot.env 裡啟用中的 LOCAL_AI_SERVER 位址（用來在要權限時實際連一次）
    func localAIEndpoint() -> URL? {
        var enabled = true, server: String?
        for raw in envText.split(separator: "\n") {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("#") { continue }
            if line.hasPrefix("LOCAL_AI_ENABLED=") { enabled = !["false", "0", "no"].contains(line.dropFirst(17).lowercased()) }
            if line.hasPrefix("LOCAL_AI_SERVER=") { server = String(line.dropFirst(16)).trimmingCharacters(in: .whitespaces) }
        }
        guard enabled, let s = server, !s.isEmpty else { return nil }
        return URL(string: s)
    }

    /// 把會用到的權限實際試一次，結果寫進 permissions（也記到日誌方便查）
    func checkPermissions() {
        for kind in PermissionKind.allCases { permissions[kind] = .checking }
        localNetworkProbe.start(endpoint: localAIEndpoint()) { [weak self] in self?.setPermission(.localNetwork, $0) }
        // 可能卡在系統詢問對話框，所以放到背景執行
        Task {
            let cloud = await Task.detached { Permissions.checkICloudDrive() }.value
            setPermission(.iCloudDrive, cloud)
            if cloud == .granted { refreshEnv() }
        }
    }

    private func setPermission(_ kind: PermissionKind, _ status: PermissionStatus) {
        permissions[kind] = status
        NSLog("[permission] %@：%@", kind.title, String(describing: status))
    }

    // MARK: - 控制

    func startTagged() {
        refreshEnv()
        guard envAvailability == .ready else { return }
        tagged.start { self.botEnv() }
    }
    func stopTagged() { tagged.stop() }
    func restartTagged() { refreshEnv(); tagged.restart { self.botEnv() } }

    /// force 為要強制執行的 FORCE_* 環境變數名稱
    func runServer(force: [String] = []) {
        refreshEnv()
        guard envAvailability == .ready, !server.isRunning else { return }
        var extra: [String: String] = [:]
        for f in force { extra[f] = "true" }
        server.start { self.botEnv(extra: extra) }
        lastServerRun = Date()
        UserDefaults.standard.set(lastServerRun, forKey: "lastServerRun")
    }

    /// 手動執行排程任務前，連續確認兩次（預設按鈕都是「取消」）
    func requestRunServer(force: [String] = []) {
        guard !server.isRunning else { return }
        let names = force.isEmpty ? "依排程判斷的項目"
            : AppModel.forceFlags.filter { force.contains($0.env) }.map(\.title).joined(separator: "、")
        guard confirm("要立即執行排程任務嗎？", "將執行：\(names)。\n可能會在 Discord 頻道發送總結／圖片，打擾到其他人。", ok: "繼續") else { return }
        guard confirm("再確認一次", "真的要現在就送出嗎？（\(names)）", ok: "確定執行", destructive: true) else { return }
        runServer(force: force)
    }

    private func confirm(_ title: String, _ text: String, ok: String, destructive: Bool = false) -> Bool {
        NSApp.activate(ignoringOtherApps: true)
        let a = NSAlert()
        a.messageText = title; a.informativeText = text
        a.alertStyle = destructive ? .critical : .warning
        a.addButton(withTitle: "取消")      // 第一顆＝預設（Return）
        a.addButton(withTitle: ok)
        return a.runModal() == .alertSecondButtonReturn
    }

    func stopServer() { server.stop() }

    func shutdown() {
        timer?.invalidate()
        tagged.terminateAndWait()
        server.terminateAndWait()
    }

    func setLoginItem(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            loginItemError = nil
        } catch {
            loginItemError = "設定開機啟動失敗：\(error.localizedDescription)（App 需放在「應用程式」資料夾）"
        }
        loginItem = SMAppService.mainApp.status == .enabled
    }

    // MARK: - 排程

    /// 目前這一輪排程的時間點：小時為 intervalHours 的倍數、分鐘為 minuteOffset
    private func currentSlot(_ now: Date) -> (id: String, time: Date)? {
        let cal = Calendar.current
        var c = cal.dateComponents([.year, .month, .day, .hour], from: now)
        c.hour = (c.hour! / intervalHours) * intervalHours
        c.minute = minuteOffset; c.second = 0
        guard let t = cal.date(from: c) else { return nil }
        return ("\(c.year!)-\(c.month!)-\(c.day!)-\(c.hour!)", t)
    }

    var nextRun: Date? {
        guard scheduleEnabled, let slot = currentSlot(Date()) else { return nil }
        let now = Date()
        if slot.time > now { return slot.time }
        return Calendar.current.date(byAdding: .hour, value: intervalHours, to: slot.time)
    }

    private var tickCount = 0

    func tick() {
        tickCount += 1
        if tickCount % 10 == 0 { malloc_zone_pressure_relief(nil, 0) }   // 約每 10 分鐘把釋放的記憶體還給系統
        if autoStartTagged, envAvailability != .ready { refreshEnv() }
        if autoStartTagged, tagged.state == .stopped, !userStoppedTagged, envAvailability == .ready { startTagged() }
        guard scheduleEnabled, !server.isRunning, let slot = currentSlot(Date()) else { return }
        guard slot.id != lastSlot, Date() >= slot.time else { return }
        lastSlot = slot.id
        UserDefaults.standard.set(lastSlot, forKey: "lastSlot")
        // 睡眠醒來後最多補跑 90 分鐘內錯過的那一輪；更久以前的就略過
        if Date().timeIntervalSince(slot.time) < 90 * 60 { runServer() }
    }

    /// 使用者在 UI 手動停止後，不要被 tick 自動拉起來
    private(set) var userStoppedTagged = false
    func userStartTagged() { userStoppedTagged = false; startTagged() }
    func userStopTagged() { userStoppedTagged = true; stopTagged() }
}
