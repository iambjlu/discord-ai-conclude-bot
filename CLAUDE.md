# Discord AI Conclude Bot — CLAUDE.md

Discord 機器人（AI 摘要、截圖、天氣預報），包成 macOS 選單列 App。架構、核心檔案、函數、排程設定、執行方式與注意事項都記錄在 `Readme_Architecture.md`。

# 專案規則

- 請使用中文（繁體）進行回應
- 做事之前先根據指令，列出 todo list再一步一步執行
- 如果我指出有發生問題，但是描述不夠清楚的話，則你先執行過一遍先了解問題，真的不了解才來問我詳細資訊


## 更動規範
在開始進行更動前，請先閱讀`Readme_Architecture.md`了解專案架構
如果真的找不到才用grep一個一個搜尋

在此專案中做任何更動（程式碼、設定、架構等），都必須：

1. 將變更內容同步更新到 `Readme_Architecture.md` （直接寫入對應程式檔所屬的章節裡面，不要獨立出來變成新章節，並且不要提及是何時的何計劃。）
2. 建立 git commit（原始更動 + Readme 更新一起 commit，或分開 commit 皆可）

此步驟不可省略。

## 完成後編譯與測試流程

每次任務完成後，必須執行：

- 說明有沒有需要重新編譯哪個程式、需不需要重新開
- 把有修改到的程式重新編譯，確認沒有發生錯誤。如果遇到該程序正在使用，則強制停止它然後再重新編譯
- App 編譯成功後，打包並覆蓋 GitHub Release（`release-darwin-arm64`）的 `DiscordBot.zip`，確認上傳成功後刪除本地 zip：
  ```bash
  ditto -c -k --keepParent build/DiscordBot.app build/DiscordBot.zip
  gh release upload release-darwin-arm64 build/DiscordBot.zip --clobber --repo iambjlu/discord-ai-conclude-bot && rm build/DiscordBot.zip
  ```
- 如果是參考md進行的任務，請在最後回頭檢視各項任務是否皆已確實完成或是有無新的任務(如有要求做完打✅，則先重新讀取有無新內容再打✅)
- 待辦事項全部完成並 commit 後，執行 `git push origin main` 推上 GitHub

以上全部無誤才算完成
