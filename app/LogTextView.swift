// app/LogTextView.swift
// 日誌頁的文字區：用 NSTextView，才能跨行選取、⌘A／⌘C 與 ⌘F 搜尋（SwiftUI 的 Text 無法跨元件選取）。
import AppKit
import SwiftUI

struct LogTextView: NSViewRepresentable {
    let source: String      // 哪一份日誌；切換時整份重建
    let lines: [String]
    let dropped: Int        // 開頭累計已移除幾行，用來只更新有變動的部分

    func makeCoordinator() -> LogTextUpdater { LogTextUpdater() }
    func makeNSView(context: Context) -> NSScrollView { context.coordinator.makeScrollView() }
    func updateNSView(_ view: NSScrollView, context: Context) {
        context.coordinator.update(source: source, lines: lines, dropped: dropped)
    }
}

/// 不靠 Edit 選單也能用 ⌘F 開啟搜尋列
private final class FindableTextView: NSTextView {
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection([.command, .shift, .option, .control]) == .command,
           event.charactersIgnoringModifiers?.lowercased() == "f" {
            let item = NSMenuItem()
            item.tag = NSTextFinder.Action.showFindInterface.rawValue
            performTextFinderAction(item)
            return true
        }
        return super.performKeyEquivalent(with: event)
    }
}

@MainActor
final class LogTextUpdater {
    private(set) var textView: NSTextView!
    private var scroll: NSScrollView!
    private var source: String?
    private var start = 0               // 畫面上第一行的累計行號
    private var lengths: [Int] = []     // 每行（含換行）的 UTF-16 長度
    private static let attributes: [NSAttributedString.Key: Any] = [
        .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .regular), .foregroundColor: NSColor.labelColor,
    ]

    func makeScrollView() -> NSScrollView {
        let tv = FindableTextView(usingTextLayoutManager: false)
        tv.isEditable = false
        tv.isSelectable = true
        tv.isRichText = false
        tv.usesFindBar = true
        tv.isIncrementalSearchingEnabled = true
        tv.backgroundColor = .textBackgroundColor
        tv.textContainerInset = NSSize(width: 4, height: 8)
        tv.isVerticallyResizable = true
        tv.isHorizontallyResizable = false
        tv.autoresizingMask = [.width]
        tv.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: .greatestFiniteMagnitude)
        tv.textContainer?.widthTracksTextView = true
        tv.layoutManager?.allowsNonContiguousLayout = true      // 只排版看得到的部分
        let sv = NSScrollView()
        sv.hasVerticalScroller = true
        sv.documentView = tv
        textView = tv; scroll = sv
        return sv
    }

    /// 單行過長會拖慢排版，畫面上截斷（「複製全部」仍是完整內容）
    private func display(_ line: String) -> String {
        (line.utf16.count > 2000 ? String(line.prefix(2000)) + "…" : line) + "\n"
    }

    private func characterIndex(atY y: CGFloat) -> Int {
        guard let lm = textView.layoutManager, let tc = textView.textContainer else { return 0 }
        let point = NSPoint(x: 0, y: y - textView.textContainerOrigin.y)
        return lm.characterIndexForGlyph(at: lm.glyphIndex(for: point, in: tc))
    }

    private func lineTop(at index: Int) -> CGFloat? {
        guard let lm = textView.layoutManager, index < textView.string.utf16.count else { return nil }
        return lm.lineFragmentRect(forGlyphAt: lm.glyphIndexForCharacter(at: index), effectiveRange: nil).minY
            + textView.textContainerOrigin.y
    }

    func update(source newSource: String, lines: [String], dropped: Int) {
        guard let storage = textView.textStorage else { return }
        let rebuild = source != newSource || dropped < start || dropped + lines.count < start + lengths.count
        let removeCount = rebuild ? lengths.count : min(dropped - start, lengths.count)
        let kept = rebuild ? 0 : lengths.count - removeCount
        let added = lines.dropFirst(kept).map(display)
        source = newSource; start = dropped
        guard removeCount > 0 || !added.isEmpty else { return }

        let clip = scroll.contentView
        let atBottom = clip.bounds.maxY >= textView.frame.maxY - 20
        var selection = textView.selectedRange()
        let removed = lengths.prefix(removeCount).reduce(0, +)
        // 往上看舊日誌時，記住畫面最上方的字和它的位置，更新後捲回同一處
        var anchor: (index: Int, offset: CGFloat)?
        if removed > 0, !rebuild, !atBottom, case let index = characterIndex(atY: clip.bounds.minY), index >= removed,
           let y = lineTop(at: index) {
            anchor = (index - removed, y - clip.bounds.minY)
        }

        storage.beginEditing()
        if removed > 0 { storage.deleteCharacters(in: NSRange(location: 0, length: removed)) }
        if !added.isEmpty { storage.append(NSAttributedString(string: added.joined(), attributes: Self.attributes)) }
        storage.endEditing()
        lengths.removeFirst(removeCount)
        lengths.append(contentsOf: added.map(\.utf16.count))

        // 開頭被裁掉時，選取範圍跟著往前移
        let end = max(0, selection.upperBound - removed)
        selection.location = max(0, selection.location - removed)
        selection.length = rebuild ? 0 : max(0, end - selection.location)
        if rebuild { selection.location = 0 }
        textView.setSelectedRange(selection)

        if rebuild || (atBottom && selection.length == 0) {
            textView.scrollToEndOfDocument(nil)
        } else if let anchor, let y = lineTop(at: anchor.index) {
            clip.scroll(to: NSPoint(x: 0, y: max(0, y - anchor.offset)))
            scroll.reflectScrolledClipView(clip)
        }
    }
}
