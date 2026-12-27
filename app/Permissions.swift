// app/Permissions.swift
// 每次開啟 App 都把會用到的系統權限實際試一次，結果顯示在主視窗「狀態」分頁。
// macOS 沒有查詢「區域網路」的 API，只能實際做一次需要權限的動作；
// 尚未決定時這個動作同時會讓系統跳出詢問，不必等到 bot 用到才發現。
import AppKit
import Foundation
import Network

enum PermissionKind: CaseIterable, Identifiable {
    case localNetwork, iCloudDrive
    var id: Self { self }

    var title: String {
        switch self {
        case .localNetwork: return "區域網路"
        case .iCloudDrive: return "iCloud Drive（設定檔）"
        }
    }

    /// 系統設定 › 隱私權與安全性 裡對應的頁面
    var settingsAnchor: String {
        switch self {
        case .localNetwork: return "Privacy_LocalNetwork"
        case .iCloudDrive: return "Privacy_FilesAndFolders"
        }
    }
}

enum PermissionStatus { case checking, granted, denied, unknown }

enum Permissions {
    static func openSettings(_ kind: PermissionKind) {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(kind.settingsAnchor)") {
            NSWorkspace.shared.open(url)
        }
    }

    /// iCloud Drive（bot.env 所在）：實際讀一次資料夾
    static func checkICloudDrive() -> PermissionStatus {
        _ = EnvStore.availability()
        do {
            _ = try FileManager.default.contentsOfDirectory(at: EnvStore.folder, includingPropertiesForKeys: nil)
            return .granted
        } catch CocoaError.fileReadNoPermission {
            return .denied
        } catch {
            return .unknown     // 資料夾還不存在等情況
        }
    }
}

/// 區域網路：廣播一個自己的 Bonjour 服務再去找它，找得到代表已允許。
/// （Python 子行程的區網連線會算在這個 App 頭上，所以只要 App 取得權限，bot 就能連到區網的 AI 服務。）
@MainActor
final class LocalNetworkProbe {
    private static let type = "_discordbot._tcp"    // 需列在 Info.plist 的 NSBonjourServices
    private let name = UUID().uuidString
    private var service: NetService?
    private var browser: NWBrowser?
    private var connection: NWConnection?
    private var status = PermissionStatus.checking

    func start(endpoint: URL?, update: @escaping @MainActor (PermissionStatus) -> Void) {
        stop()
        status = .checking
        // NetService 只做廣播、不開監聽埠，不會觸發防火牆詢問
        let service = NetService(domain: "local.", type: Self.type, name: name, port: 9)
        service.publish()
        self.service = service

        let browser = NWBrowser(for: .bonjour(type: Self.type, domain: nil), using: NWParameters())
        browser.stateUpdateHandler = { [weak self] state in
            // -65570 = kDNSServiceErr_PolicyDenied。詢問對話框還開著時也會先收到，所以繼續等
            guard case .waiting(let error) = state, case .dns(let code) = error, code == -65570 else { return }
            MainActor.assumeIsolated { self?.status = .denied; update(.denied) }
        }
        browser.browseResultsChangedHandler = { [weak self] results, _ in
            MainActor.assumeIsolated {
                guard let self, results.contains(where: {
                    if case .service(let n, _, _, _) = $0.endpoint { return n == self.name }
                    return false
                }) else { return }
                self.status = .granted
                update(.granted)
                self.stop()
            }
        }
        browser.start(queue: .main)
        self.browser = browser

        // 有設定本機 AI 位址時實際連一次
        if let ep = endpoint, let host = ep.host,
           let port = NWEndpoint.Port(rawValue: UInt16(ep.port ?? (ep.scheme == "https" ? 443 : 80))) {
            connection = NWConnection(host: NWEndpoint.Host(host), port: port, using: .tcp)
            connection?.start(queue: .global())
        }

        DispatchQueue.main.asyncAfter(deadline: .now() + 60) { [weak self, weak browser] in
            MainActor.assumeIsolated {
                guard let self, let browser, self.browser === browser else { return }
                if self.status == .checking { update(.unknown) }
                self.stop()
            }
        }
    }

    private func stop() {
        service?.stop(); service = nil
        browser?.cancel(); browser = nil
        connection?.cancel(); connection = nil
    }
}
