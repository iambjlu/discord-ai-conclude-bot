# 專案架構

## 總覽
Discord 機器人，專為學習社群（StudentCrew）設計，結合 AI 摘要、自動化截圖、天氣預報等功能，包成 macOS 選單列 App（`DiscordBot.app`）。App 用 Swift 管理兩個 Python 行程：
常駐的 `tagged_reply.py` 與定時執行、跑完自動結束的 `server.py`。環境變數放在 `.env`（API keys、頻道 IDs 等，不進 git；App 版改用 iCloud 的 `bot.env`），修改後需重新啟動 bot。

直接執行（不經 App）：
```bash
.venv/bin/python3 server.py        # 排程機器人（執行完自動結束）
.venv/bin/python3 tagged_reply.py  # 對話機器人（需常駐）
```

## Python 腳本

### `server.py`（排程任務）
登入 Discord，依 `get_settings()` 的各 `*_MODE`／`*_SCHEDULE_MODULO` 執行各項任務後結束。
- 主要函數：`run_ai_summary()`（抓頻道最近 X 小時訊息，Gemini 摘要）、`run_daily_quote()`（統計昨天最多反應的訊息並渲染金句圖）、`run_daily_ai_summary()`（每日摘要彙整）、`run_link_screenshot()`（抓頻道中的 URL，用 iPad 模擬器截圖）、`run_weather_forecast()`（抓 CWA 天氣資料，生成各地區天氣卡）、`generate_choice_solver()`（選擇困難建議）、`generate_minesweeper()`（踩地雷小遊戲）。
- 排程設定（`get_settings`）：`AI_SUMMARY_SCHEDULE_MODULO`（AI 摘要間隔，預設每 4 小時）；`DAILY_QUOTE_MODE`、`LINK_SCREENSHOT_MODE`、`WEATHER_MODE`、`AI_SUMMARY_MODE`（0 關閉、1 排程、2 強制）。
- 模型清單（`SERVER_MODEL_LIST`，以及 `tagged_reply.py` 的 `TAGGED_MODEL_LIST`／`TAGGED_SMART_MODEL_LIST`）要寫成 `a,b,c`，不加引號：python-dotenv 會略過 `"a","b"` 寫法，在 App 中會因此讀不到而改用程式內建清單。
- 摘要必要關鍵字：`server_retry_without_these_keyword="提及的規劃","結論"`（預設不設定＝關閉），由 `_env_keyword_list()` 讀取；python-dotenv 會略過 `"a","b"` 寫法，所以環境變數沒有時直接讀 `BOT_ENV_FILE`（App）或專案的 `.env`，彎引號也接受。`run_ai_summary`／`run_daily_ai_summary` 的輸出（含 `try_local_summary()`）經 `missing_keywords()` 檢查，缺少任何一個就視為失敗，依序換下一個模型（本地 → Gemini 清單）；全部不合格時照「所有模型失敗」處理，不發送該摘要。
- 本地模型摘要：`try_local_summary()` 是非同步的（等待期間不卡住 Discord 心跳），用戶端 `max_retries=0`，整個請求限時 `LOCAL_SUMMARY_TIMEOUT` 秒（預設 300），逾時就中斷連線、退回 Gemini。
- Playwright 瀏覽器路徑：`os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", <專案>/browsers)`，避免被系統 cache 清理；安裝命令 `PLAYWRIGHT_BROWSERS_PATH=browsers python -m playwright install chromium`。
- 連結截圖需要 macOS + Xcode（iOS 模擬器），用 `xcrun simctl` 的 iPad 模擬器截圖；截圖暫存檔寫入系統暫存資料夾（`tempfile.gettempdir()`，檔名含 pid 避免衝突），送出後立即刪除，不會寫進 App 內部。

### `renderer.py`（圖片渲染）
用 Playwright 把 HTML 範本渲染成圖片（金句戰報、天氣卡），結果以記憶體 buffer 回傳，不落地成檔案；依賴 `browsers/` 內的 Chromium。
- 天氣卡每小時的天氣圖示依「天氣現象」文字依序判斷，先符合者採用：雷 ⛈️ → 雨 🌧️ → 晴 ☀️ → 陰 ☁️ → 雲 ⛅，都不符合為 ☁️；降雨機率圖示 0% 為 🌂，其餘 ☔，超過 50% 文字為紅色、否則藍色。
- 瀏覽器由 `launch_browser()` 選擇：App 設定頁的下拉選單（傳入 `BOT_BROWSER`，優先於 `bot.env`）或環境變數 `BOT_BROWSER`（`chrome`／`edge`／`brave`／`chromium` 或執行檔完整路徑）指定，未設定則依序自動偵測 Chrome → Edge → Brave，都沒有才用 Playwright 的 Chromium。
- 啟動瀏覽器時帶 `LEAN_CHROMIUM_ARGS`（關閉磁碟快取、當機回報、背景網路與同步），並使用 `new_context()`（無痕，Cookies／歷史只在記憶體），以減少硬碟寫入。

### `tagged_reply.py`（對話機器人）
常駐，監聽 @Bot 提及並回覆；不寫暫存檔。本地模型（OpenAI 相容服務）由 `LOCAL_AI_ENABLED`（預設 true，設 false 即停用）與 `LOCAL_AI_SERVER`／`LOCAL_AI_MODEL`／`LOCAL_AI_API_KEY` 控制；另有 `LOCAL_CHAT_PREFERRED`（預設 false；true 時 `tagged_reply.py` 未加關鍵字的訊息預設走本地模型，`/聰明模型` 仍走聰明模型，`/雲端模型` 或 `CLOUD_AI_KEYWORD` 簡易關鍵字強制走一般雲端模型）、`LOCAL_SUMMARY_PREFERRED`（預設 false；true 時 `server.py` 的 `run_ai_summary`／`run_daily_ai_summary` 經 `try_local_summary()` 先用本地模型總結，失敗退回 Gemini，頁尾由 `summary_footer()` 依實際模型產生）`LOCAL_AI_SEARCH`（預設 false；true 時本地模型的提示詞把「時效性資訊不回答」改為可搜尋後回答，頁尾不再註明不參考網路資料，雲端模型不變）與 `LOCAL_AI_KEYWORD`／`CLOUD_AI_KEYWORD`／`SMART_AI_KEYWORD`（本地、一般雲端、雲端聰明模型的簡易關鍵字如 `/local`、`/cloud`、`/smart`，分別與 `/本地模型`、`/雲端模型`、`/聰明模型` 並存；回覆頁尾由 `build_mode_hint()` 每種模型各佔一行列出用法（🏡 本地、☁️ 一般雲端、💡 聰明），預設模式不需關鍵字故不列出，無內容時整段省略）；以上優先選項都需本地模型已啟用才生效，否則維持原本方案；停用或任一必要欄位為空時不建立連線，使用 `/本地模型` 關鍵字時，`local_ai_unavailable_reason()` 會分開回報原因：已停用、未設定、初始化失敗（含錯誤內容）；連線逾時等呼叫時的錯誤則由原本的「模型發生錯誤」訊息回報。
- 本地模型失敗處理：用戶端 `max_retries=0`，每次回覆經 `local_call()` 限時 `LOCAL_AI_TIMEOUT` 秒（預設 120，含檔案格式退回的重試），超過即取消請求、中斷連線。`LOCAL_AI_CLOUD_FALLBACK`（預設 false）為 true 且有 `GEMINI_API_KEY` 時，呼叫出錯、逾時或回應空白會先由 `report_local_failure()` 顯示錯誤，再用雲端模型回覆（文字聊天與圖片辨識皆適用；雲端只補讀 txt／html 與圖片），頁尾註明本次改由雲端回應。
- 本地模型讀檔：由 `LOCAL_AI_FILE_SUPPORT`（預設 true）控制。開啟時，標注訊息（或被回覆的訊息）中圖片以外的附件不分類型，都以 `build_file_part()` 包成 OpenAI Responses API 的 `input_file` 原樣傳送（檔案只經過記憶體），圖片同時轉成 `input_image`，結果由 `from_responses()` 轉回 Chat Completions 的樣子；沒有檔案的訊息仍用 Chat Completions。`create_with_file_fallback()` 在服務回 400／404／405／413／415／422／500／501 時依序退回：Chat Completions 的 `file` 格式（官方規格只保證 PDF）→ 不附檔，純文字檔放進提示詞，其餘提示模型不要猜測。關閉時不傳任何檔案，只保留原本把 txt／html 內容放進提示詞的做法。上限：單檔 `LOCAL_FILE_MAX_BYTES`（10 MB）、同則訊息合計 `LOCAL_FILE_TOTAL_BYTES`（20 MB）。訊息同時有圖片與檔案時走一般聊天流程一起送。讀圖只由 `LOCAL_AI_IMAGE_SUPPORT` 控制，與讀檔開關互不影響；關閉讀圖時本地模型不送圖片，改走聊天流程。回覆頁尾列出已附上與未讀取的檔案。雲端模型只讀 txt／html。
- 待命時省記憶體：`google.genai`、`openai` 以 `_LazyModule` 延遲載入，`genai_client`／`local_ai_client` 為第一次使用才建立的 property；Discord 連線設定 `max_messages=100`、`member_cache_flags=none()`、`chunk_guilds_at_startup=False`（程式只用訊息附帶的 member 資料取暱稱）；`setup_hook` 啟動背景任務：處理過被提及的訊息後安靜 60 秒才呼叫一次 `release_memory()`（`gc.collect()` ＋ `malloc_zone_pressure_relief`），完全閒置時沒有任何定時喚醒（省電）。

### 其他
`hello_msg.py`（系統資訊推播，分段發送時每一段開頭都有截止符號 `-# 🤖`，`tagged_reply.py` 讀歷史訊息、回覆前後文與圖片辨識背景時，符號之後的內容一律不讀）、`get_message.py`、`tcc.py`、`sender/`、`split_long_image/`、`image_reg/`。

## Swift App（`app/`）

### `BotRunner.swift`
管理一個 Python 子行程（啟動、停止、常駐型當掉自動重啟、一次性逾時）並收集日誌。
- 日誌預設只保留在記憶體，最多保留行數可在設定頁調整（UserDefaults `logMaxLines`，選項 0／100／300／500／1000／3000，預設 500，0＝不保留；調小時立即裁剪）。
- 「把日誌寫入硬碟」開啟（UserDefaults `logToDisk`）時才寫入 `~/Library/Logs/DiscordAIConcludeBot/<id>.log`：檔案持續開著寫入、以位元組計數判斷超過 5 MB 輪替；關閉時不建立資料夾也不開檔。

### 狀態列圖示（`DiscordBotApp.swift` 的 `MenuIcon`）
依序判斷：排程任務執行中或標注回覆正在處理訊息 → `text.bubble.badge.sparkles.fill`；標注回覆啟動中（尚未登入）或等待重啟 → `ellipsis.bubble.fill`；其餘依「是否啟用排程 × 標注回覆是否在跑」分為 `text.bubble.badge.clock.fill`／`text.bubble.badge.clock`／`text.bubble.fill`／`text.bubble`。舊版 macOS（如 15）沒有 `text.bubble.badge.sparkles.fill`，直接使用會變成空白但仍可點按，因此 `MenuIcon.icon` 先檢查系統有無該符號，沒有就用 `app/icons/` 的同名模板圖檔（打包到 `Resources/icons`），再沒有則用 `text.bubble.fill`。圖示說明與圖片見 `README.md`（圖檔在 `docs/icons/`）。
「已登入」由 `BotRunner` 偵測日誌行 `Bot 已登入` 得知（`isReady`）；「正在處理訊息」由 `tagged_reply.py` 的 `on_message` 包裝層在處理被提及的訊息前後印出 `[bot-state] busy`／`[bot-state] idle`（`isBusy`），`BotRunner` 解析後不放進日誌。

### `AppModel.swift`
兩個 `BotRunner` 的總管、排程計時（每 60 秒檢查，tolerance 20 秒讓系統合併喚醒以省電，每約 10 分鐘呼叫 `malloc_zone_pressure_relief` 釋放記憶體）、`bot.env` 讀寫、偏好設定（UserDefaults，含 `logToDisk`、`logMaxLines`、`browserChoice`）。`browserChoice`（auto／chrome／edge／brave／chromium）非 auto 時以 `BOT_BROWSER` 傳給 Python。

### `Views.swift`
主視窗：最上方是標題「Discord AI Conclude Bot」，其下為狀態（最上方為權限檢查結果）、設定（含渲染瀏覽器下拉選單、「把日誌寫入硬碟」開關）、日誌、設定檔分頁。選單列面板展開時顯示記憶體使用量；最上方是不可點的標題「Discord AI Conclude Bot」，其下是「開啟主視窗」，再依序為狀態列、標注回覆控制、立即執行排程任務、結束，點按任何按鈕後都會先收合彈窗（`closePanel()`）。設定檔分頁可「儲存並重新啟動標注回覆」（⌘S）或「只儲存」（⇧⌘S，`saveEnv(restart: false)`，標注回覆下次啟動、排程任務下次執行時才套用）。日誌分頁用 `LogTextView` 顯示，並有「複製全部」（複製完整內容）。

### `LogTextView.swift`
日誌頁的文字區，包裝 `NSTextView`（TextKit 1、非連續排版），可跨行選取、⌘A／⌘C、⌘F 搜尋。`LogTextUpdater` 依 `BotRunner.droppedLines`（開頭累計移除行數）只增刪有變動的行，上千行也不會卡；停在底部且沒有選取文字時才自動捲到最新，往上看舊日誌時畫面停在原處；單行超過 2000 字在畫面上截斷。

### `MemoryUsage.swift`
選單列展開時取樣一次（不即時更新）：用 `ps` 找出 App 的所有子行程，再以 `proc_pid_rusage` 的 `phys_footprint`（與活動監視器相同，不含與系統共用的部分）加總 App 本體與子行程（Python、瀏覽器）的記憶體，顯示在選單列面板。

### `Permissions.swift`
每次開啟 App 都由 `AppModel.checkPermissions()` 把會用到的權限實際試一次（macOS 沒有查詢區域網路的 API），尚未決定時系統會同時跳出詢問；結果顯示在主視窗「狀態」分頁最上方的「權限」區（可重新檢查、開啟系統設定對應頁面），有未允許的項目時選單列面板也會提示，結果另以 `NSLog` 記錄（`[permission]`）。
- 區域網路：`LocalNetworkProbe` 用 `NetService` 廣播自己的 `_discordbot._tcp` 服務再用 `NWBrowser` 尋找，找到＝允許、收到 `PolicyDenied`＝未允許（之後按允許會自動轉為允許）、60 秒沒結果＝無法確認；`bot.env` 有啟用的 `LOCAL_AI_SERVER` 時也實際連線一次。
- iCloud Drive：讀一次 `bot.env` 所在資料夾。
`Info.plist` 需有 `NSLocalNetworkUsageDescription` 與 `NSBonjourServices`（含 `_discordbot._tcp`，由 `build_app.sh` 寫入）。臨時簽章每次打包身分都會改變，重新打包後權限需重新允許。

### `EnvStore.swift`
`bot.env` 放在 iCloud Drive（`DiscordAIConcludeBot/bot.env`），換電腦登入 iCloud 即可讀到。

### `DiscordBotApp.swift`、`make_icon.swift`
App 進入點與選單列、圖示產生。

### `core_run.sh` / `launch.py`（打包進 App 的 `core/`）
`run.sh` 在 `~/Library/Application Support/DiscordAIConcludeBot` 建立 venv、安裝套件；Chromium 的來源依序為：App 內附的 `browsers/`、系統已安裝的 Chrome／Edge／Brave（`renderer.py` 優先使用，此時不下載）、否則首次下載到 Application Support；設定 `PYTHONDONTWRITEBYTECODE=1` 避免寫入位元碼。`launch.py` 載入 iCloud 的 `bot.env` 後執行指定腳本（App 傳入的 `BOT_BROWSER` 會蓋過 `bot.env`）。

## 打包
`./build_app.sh` 以 `swiftc` 編譯並組出 `build/DiscordBot.app`（目前機器架構、macOS 14+、ad-hoc 簽章）。
預設不內附瀏覽器，App 約 1 MB；`BUNDLE_BROWSERS=1 ./build_app.sh` 才會把 `browsers/` 一起內附（約多 500 MB，免首次下載）。
編譯成功後以 `ditto` 壓成 `DiscordBot.zip`，用 `gh release upload --clobber` 覆蓋 GitHub Release `release-darwin-arm64` 的同名檔案，上傳成功後刪除本地 zip（指令見 `CLAUDE.md`）。所有工作完成並 commit 後再 push 到 `main`，讓原始碼與 Release 一致。

## 搬家需求
目標機需有 Python 3.11 以上、登入同一個 iCloud、對 App 執行 `xattr -cr` 解除 Gatekeeper；CPU 架構不同需重新打包；連結截圖另需 Xcode 與 iPad 模擬器。
