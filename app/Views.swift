// app/Views.swift
import AppKit
import SwiftUI

private func describe(_ s: BotRunner.State) -> (text: String, color: Color) {
    switch s {
    case .stopped: return ("已停止", .secondary)
    case .running: return ("運行中", .green)
    case .backoff(let n): return ("\(n) 秒後重啟", .orange)
    case .finished(let c): return (c == 0 ? "上次執行完成" : "上次異常結束（\(c)）", c == 0 ? .secondary : .red)
    }
}

/// 排程任務是「跑完就結束」的，閒置時有開排程就顯示「等待下次排程」，而不是「已停止」
private func describeServer(_ s: BotRunner.State, scheduled: Bool) -> (text: String, color: Color) {
    if case .stopped = s { return scheduled ? ("等待下次排程", .secondary) : ("排程已關閉", .secondary) }
    return describe(s)
}

private func describe(_ p: PermissionStatus) -> (text: String, color: Color) {
    switch p {
    case .checking: return ("檢查中…", .secondary)
    case .granted: return ("✅ 已允許", .green)
    case .denied: return ("❌ 未允許", .red)
    case .unknown: return ("無法確認", .orange)
    }
}

private let timeFmt: DateFormatter = {
    let f = DateFormatter(); f.dateFormat = "M/d HH:mm"; return f
}()

// MARK: - 選單列

struct MenuContent: View {
    @ObservedObject var model: AppModel
    @ObservedObject private var tagged: BotRunner
    @ObservedObject private var server: BotRunner
    @Environment(\.openWindow) private var openWindow
    @State private var memory: MemoryUsage?   // 選單展開時取樣一次，不即時更新

    init(model: AppModel) {
        self.model = model
        _tagged = ObservedObject(wrappedValue: model.tagged)
        _server = ObservedObject(wrappedValue: model.server)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Discord AI Conclude Bot").font(.headline)
            Button("開啟主視窗") {
                closePanel()
                NSApp.setActivationPolicy(.regular)
                openWindow(id: "main"); NSApp.activate(ignoringOtherApps: true)
            }
            Divider()
            row(tagged.title, describe(tagged.state))
            row(server.title, describeServer(server.state, scheduled: model.scheduleEnabled))
            if let next = model.nextRun { Text("下次排程：\(timeFmt.string(from: next))").font(.caption).foregroundStyle(.secondary) }
            if let m = memory {
                VStack(alignment: .leading, spacing: 1) {
                    Text("記憶體使用：\(m.summary)")
                    Text(m.detail).foregroundStyle(.tertiary)
                }.font(.caption).foregroundStyle(.secondary)
            }
            if model.permissions.values.contains(.denied) { Text("有權限未允許，請開啟主視窗查看").font(.caption).foregroundStyle(.orange) }
            if model.envAvailability != .ready { Text(model.envMessage).font(.caption).foregroundStyle(.orange) }
            Divider()
            if tagged.isRunning {
                Button("重新啟動標注回覆") { closePanel(); model.restartTagged() }
                Button("停止標注回覆") { closePanel(); model.userStopTagged() }
            } else {
                Button("啟動標注回覆") { closePanel(); model.userStartTagged() }
            }
            Button(server.isRunning ? "排程任務執行中…" : "立即執行排程任務") { closePanel(); model.requestRunServer() }
                .disabled(server.isRunning)
            Divider()
            Button("結束") { closePanel(); NSApp.terminate(nil) }
        }
        .buttonStyle(.plain)
        .padding(14)
        .frame(width: 250, alignment: .leading)
        .onAppear { memory = MemoryUsage.snapshot() }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { _ in
            memory = MemoryUsage.snapshot()     // 選單視窗重新打開時再取樣一次
        }
    }

    /// 點按任何按鈕後收合選單列彈窗
    private func closePanel() { NSApp.keyWindow?.close() }

    private func row(_ name: String, _ d: (text: String, color: Color)) -> some View {
        HStack { Circle().fill(d.color).frame(width: 8, height: 8); Text(name); Spacer(); Text(d.text).foregroundStyle(.secondary).font(.caption) }
    }
}

// MARK: - 主視窗

struct MainWindow: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Discord AI Conclude Bot").font(.title2.bold())
            TabView {
                StatusTab(model: model).tabItem { Label("狀態", systemImage: "gauge") }
                LogTab(model: model).tabItem { Label("日誌", systemImage: "text.alignleft") }
                EnvTab(model: model).tabItem { Label("設定檔", systemImage: "key.icloud") }
            }
        }
        .padding()
    }
}

struct StatusTab: View {
    @ObservedObject var model: AppModel
    @ObservedObject private var tagged: BotRunner
    @ObservedObject private var server: BotRunner

    init(model: AppModel) {
        self.model = model
        _tagged = ObservedObject(wrappedValue: model.tagged)
        _server = ObservedObject(wrappedValue: model.server)
    }

    var body: some View {
        Form {
            Section("權限") {
                ForEach(PermissionKind.allCases) { kind in
                    let p = describe(model.permissions[kind] ?? .checking)
                    LabeledContent(kind.title) {
                        Text(p.text).foregroundStyle(p.color)
                        Button("系統設定") { Permissions.openSettings(kind) }
                    }
                }
                Button("重新檢查") { model.checkPermissions() }
                Text("每次開啟 App 都會檢查。重新打包後若系統設定顯示已開啟、這裡卻未允許，請把開關關掉再打開。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("標注回覆（常駐）") {
                LabeledContent("狀態") { let d = describe(tagged.state); Text(d.text).foregroundStyle(d.color) }
                HStack {
                    if tagged.isRunning {
                        Button("重新啟動") { model.restartTagged() }
                        Button("停止") { model.userStopTagged() }
                    } else {
                        Button("啟動") { model.userStartTagged() }
                    }
                }
                Toggle("App 開啟時自動啟動", isOn: $model.autoStartTagged)
            }
            Section("排程任務（定時執行後自動結束）") {
                LabeledContent("狀態") { let d = describeServer(server.state, scheduled: model.scheduleEnabled); Text(d.text).foregroundStyle(d.color) }
                Toggle("啟用定時排程", isOn: $model.scheduleEnabled)
                Stepper("每 \(model.intervalHours) 小時一次", value: $model.intervalHours, in: 1...24)
                Stepper("於整點後第 \(model.minuteOffset) 分鐘", value: $model.minuteOffset, in: 0...59)
                if let n = model.nextRun { LabeledContent("下次排程", value: timeFmt.string(from: n)) }
                if let l = model.lastServerRun { LabeledContent("上次執行", value: timeFmt.string(from: l)) }
                HStack {
                    Button("立即執行（依排程判斷）") { model.requestRunServer() }.disabled(server.isRunning)
                    Menu("強制執行…") {
                        ForEach(AppModel.forceFlags, id: \.env) { f in
                            Button(f.title) { model.requestRunServer(force: [f.env]) }
                        }
                        Divider()
                        Button("全部強制") { model.requestRunServer(force: AppModel.forceFlags.map(\.env)) }
                    }.disabled(server.isRunning)
                    if server.isRunning { Button("中止") { model.stopServer() } }
                }
                Text("排程時間點為「小時是間隔倍數」；實際每項功能是否執行，仍由排程程式內的 *_SCHEDULE_MODULO 設定判斷。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("App") {
                Toggle("開機時自動啟動", isOn: Binding(get: { model.loginItem }, set: { model.setLoginItem($0) }))
                if let e = model.loginItemError { Text(e).font(.caption).foregroundStyle(.red) }
                Toggle("開啟 App 時顯示主視窗", isOn: $model.showWindowOnLaunch)
                Picker("渲染圖片的瀏覽器", selection: $model.browserChoice) {
                    ForEach(AppModel.browserOptions, id: \.id) { o in
                        let missing = o.app.map { !AppModel.isInstalled($0) } ?? false
                        Text(o.title + (missing ? "（未安裝）" : "")).tag(o.id)
                    }
                }
                Text("下次執行排程任務時生效。選擇「未安裝」的瀏覽器時會自動退回其他瀏覽器。")
                    .font(.caption).foregroundStyle(.secondary)
                Picker("日誌頁最多保留", selection: $model.logMaxLines) {
                    ForEach(AppModel.logMaxLinesOptions, id: \.self) { n in
                        Text(n == 0 ? "不保留（日誌頁為空）" : "\(n) 行").tag(n)
                    }
                }
                Text("日誌存在記憶體裡，行數越多越佔記憶體；調小會立刻裁掉舊的。").font(.caption).foregroundStyle(.secondary)
                Toggle("把日誌寫入硬碟（預設關閉）", isOn: $model.logToDisk)
                Text("關閉時日誌只保留在記憶體（日誌分頁看得到最近幾行，行數可在上方調整，結束 App 就消失），不會寫入 SSD。")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
    }
}

struct LogTab: View {
    @ObservedObject var model: AppModel
    @ObservedObject private var tagged: BotRunner
    @ObservedObject private var server: BotRunner
    @State private var which = 0

    init(model: AppModel) {
        self.model = model
        _tagged = ObservedObject(wrappedValue: model.tagged)
        _server = ObservedObject(wrappedValue: model.server)
    }

    private var runner: BotRunner { which == 0 ? tagged : server }

    var body: some View {
        VStack(alignment: .leading) {
            HStack {
                Picker("", selection: $which) { Text("標注回覆").tag(0); Text("排程任務").tag(1) }
                    .pickerStyle(.segmented).frame(width: 220).labelsHidden()
                Spacer()
                Button("複製全部") { copyAll() }.disabled(runner.logs.isEmpty)
                Button("清除") { runner.clearLogs() }
                Button("在 Finder 顯示日誌檔") { NSWorkspace.shared.open(BotRunner.logDir) }
                    .disabled(!FileManager.default.fileExists(atPath: BotRunner.logDir.path))
            }
            if model.logMaxLines == 0 {
                Text("目前設定為不保留日誌，可在「狀態」分頁的設定調整。").font(.caption).foregroundStyle(.secondary)
            }
            LogTextView(source: runner.id, lines: runner.logs, dropped: runner.droppedLines)
                .clipShape(RoundedRectangle(cornerRadius: 6))
        }
    }

    private func copyAll() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(runner.logs.joined(separator: "\n"), forType: .string)
    }
}

struct EnvTab: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(EnvStore.file.path.replacingOccurrences(of: NSHomeDirectory(), with: "~"))
                .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
            if model.envAvailability == .ready {
                TextEditor(text: $model.envText)
                    .font(.system(size: 12, design: .monospaced))
                    .scrollContentBackground(.hidden)
                    .padding(6)
                    .background(Color(nsColor: .textBackgroundColor))
                    .clipShape(RoundedRectangle(cornerRadius: 6))
                HStack {
                    Button("儲存並重新啟動標注回覆") { model.saveEnv() }.keyboardShortcut("s")
                    Button("只儲存") { model.saveEnv(restart: false) }
                        .keyboardShortcut("s", modifiers: [.command, .shift])
                        .help("儲存但不重新啟動，標注回覆下次啟動時才套用（⇧⌘S）")
                    Button("重新讀取") { model.refreshEnv() }
                    Button("在 Finder 顯示") { NSWorkspace.shared.activateFileViewerSelecting([EnvStore.file]) }
                    Text(model.envMessage).font(.caption).foregroundStyle(.secondary)
                }
                Text("內容為明碼，存在你的 iCloud Drive；換一台 Mac 登入同一個 iCloud 就能沿用。").font(.caption).foregroundStyle(.secondary)
            } else {
                Spacer()
                VStack(spacing: 10) {
                    Text(model.envMessage).foregroundStyle(.secondary)
                    HStack {
                        Button("重新檢查") { model.refreshEnv() }
                        if model.envAvailability == .missing {
                            Button("建立範本") { model.envText = EnvStore.template; model.saveEnv() }
                        }
                    }
                }.frame(maxWidth: .infinity)
                Spacer()
            }
        }
    }
}
