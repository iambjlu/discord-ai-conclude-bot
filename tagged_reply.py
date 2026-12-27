import sys
import subprocess
import importlib.util

def check_requirements():
    required_packages = {
        'discord': 'discord.py',
        'google.genai': 'google-genai',
        'dotenv': 'python-dotenv',
        'openai': 'openai',
    }
    missing = []
    for module_name, package_name in required_packages.items():
        try:
            if importlib.util.find_spec(module_name) is None:
                missing.append(package_name)
        except (ImportError, ModuleNotFoundError):
            missing.append(package_name)
    
    if missing:
        print(f"❌ 偵測到缺少必要套件: {', '.join(missing)}")
        print("🔄 正在嘗試自動安裝...")
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install"] + missing)
            print("✅ 安裝完成！繼續執行程式...")
        except subprocess.CalledProcessError:
            print("❌ 自動安裝失敗。請手動執行以下指令安裝：")
            print(f"pip install {' '.join(missing)}")
            sys.exit(1)

check_requirements()

import discord
import os
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
import asyncio
import gc
import ctypes


class _LazyModule:
    """第一次用到才 import：google.genai 約 +33 MB、openai 約 +26 MB，待命時完全不載入"""
    def __init__(self, name):
        self._name, self._mod = name, None

    def __getattr__(self, attr):
        if self._mod is None:
            self._mod = importlib.import_module(self._name)
        return getattr(self._mod, attr)


genai = _LazyModule("google.genai")
types = _LazyModule("google.genai.types")

from dotenv import load_dotenv
openai = _LazyModule("openai")


def release_memory():
    """把 Python 已釋放的記憶體還給系統（macOS）"""
    gc.collect()
    try:
        ctypes.CDLL("/usr/lib/libSystem.B.dylib").malloc_zone_pressure_relief(None, 0)
    except Exception:
        pass
import aiohttp
import base64
import mimetypes
from types import SimpleNamespace

def _env_model_list(name):
    """讀取 .env / 環境變數的模型清單，格式如 NAME="a","b" 或 NAME=a,b；未設定或為空則回傳 None
    (python-dotenv 不支援 "a","b" 這種寫法，因此自行解析 .env)"""
    raw = os.getenv(name)
    env_path = Path(__file__).parent / ".env"
    if raw is None and env_path.is_file():
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("export "):
                    line = line[7:].strip()
                if line.startswith(f"{name}="):
                    raw = line.split("=", 1)[1]
                    break
        except Exception as e:
            print(f"⚠️ 讀取 .env 的 {name} 失敗: {e}")
    if not raw:
        return None
    items = [a or b or c for a, b, c in re.findall(r'"([^"]*)"|\'([^\']*)\'|([^,\s]+)', raw)]
    items = [m.strip() for m in items if m.strip()]
    return items or None

def clip_text(text, limit):
    return text if len(text) <= limit else text[:limit] + "\n...(內容過長，已截斷)"


def decode_text(data):
    """純文字檔回傳內容，其他（二進位檔）回傳 None"""
    try:
        return None if b"\x00" in data else data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def build_file_part(filename, data):
    """OpenAI Responses API 的檔案輸入格式 (input_file)，不限類型"""
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return {"type": "input_file", "filename": filename,
            "file_data": f"data:{mime};base64," + base64.b64encode(data).decode("ascii")}


def to_responses_part(part):
    """Chat Completions 的文字／圖片格式 → Responses API 格式"""
    if part["type"] == "image_url":
        img = part["image_url"]
        return {"type": "input_image", "image_url": img["url"], "detail": img.get("detail", "auto")}
    return {"type": "input_text", "text": part["text"]}


def from_responses(r):
    """把 Responses API 的結果包成 Chat Completions 的樣子，讓後面的程式共用"""
    if r.error:
        raise RuntimeError(f"{r.error.code}: {r.error.message}")
    usage = r.usage and SimpleNamespace(prompt_tokens=r.usage.input_tokens, completion_tokens=r.usage.output_tokens,
                                        total_tokens=r.usage.total_tokens)
    message = SimpleNamespace(role="assistant", content=r.output_text)
    return SimpleNamespace(model=r.model, usage=usage, choices=[SimpleNamespace(message=message, finish_reason=r.status)])


async def create_with_file_fallback(client, content_parts, files, max_chars, *, model, max_tokens, temperature):
    """送出訊息並附上檔案 files=[(檔名, bytes)]，服務不支援時依序退回：
    Responses API 的 input_file → Chat Completions 的 file → 不附檔（純文字檔放進提示詞，其餘請模型不要猜）。
    沒有檔案時直接用 Chat Completions。回傳 (response, 已讀取的檔名, 未讀取的檔名)"""
    async def send(parts):
        content = parts[0]["text"] if len(parts) == 1 else parts     # 沒有附圖時維持純文字格式
        return await client.chat.completions.create(model=model, messages=[{"role": "user", "content": content}],
                                                    max_tokens=max_tokens, temperature=temperature)
    if not files:
        return await send(content_parts), [], []
    file_parts = [build_file_part(n, d) for n, d in files]

    async def via_responses():
        content = [to_responses_part(x) for x in content_parts] + file_parts
        return from_responses(await client.responses.create(
            model=model, input=[{"role": "user", "content": content}], max_output_tokens=max_tokens, temperature=temperature))

    async def via_chat():
        return await send(content_parts + [{"type": "file", "file": {k: f[k] for k in ("filename", "file_data")}} for f in file_parts])

    for label, attempt in (("Responses API input_file", via_responses), ("Chat Completions file", via_chat)):
        try:
            return await attempt(), [n for n, _ in files], []
        except openai.APIStatusError as e:
            if e.status_code not in (400, 404, 405, 413, 415, 422, 500, 501):
                raise
            print(f"   ⚠️ 本地模型服務不接受檔案（{label}），改用下一種方式: {e}")
    text, read, unread = content_parts[0]["text"], [], []
    for name, data in files:
        content = decode_text(data)
        if content:
            text += f"\n\n[附件檔案: {name}]\n{clip_text(content, max_chars)}"
            read.append(name)
        else:
            unread.append(name)
    if unread:
        text += f"\n\n（系統提示：附件 {'、'.join(unread)} 無法讀取，請直接告知使用者你看不到內容，不要猜測。）"
    return await send([{"type": "text", "text": text}] + content_parts[1:]), read, unread


def get_settings():
    """回傳使用者偏好的設定參數"""
    settings = {
        "AUTHOR_NAME_LIMIT": 4,          # 名字顯示長度
        "SHOW_DATE": False,              # 是否顯示日期
        "SHOW_SECONDS": False,           # 是否顯示秒數
        "SHOW_ATTACHMENTS": False,       # 是否顯示附件網址
        "SIMPLIFY_LINKS": True,          # 連結簡化
        "TZ": timezone(timedelta(hours=8)),    # 機器人運作時區
        "BOT_NAME": "機器人",               # Bot 在對話歷史中的顯示名稱
        "TOTAL_MSG_LIMIT": 150,            # 訊息抓取總則數上限 (會有回覆時，自動分配最新/前/後各 1/3)
        "MAX_MSG_LENGTH": 150,             # 單則訊息最大長度 (超過截斷)
        "IGNORE_TOKEN": "-# 🤖",             # 截斷標記
        "ENABLE_EXEC_COMMAND": True,      # 是否啟用關鍵字執行指令
        "EXEC_COMMAND_KEYWORD": "update_bot",     # 觸發執行的關鍵字
        "TAGGED_REPLY_PROMPT_TEMPLATE": """你是這個群組的機器人。

【能力範圍】
- 只能看到這個頻道最新 {msg_limit} 則對話，無法存取其他頻道或圖片
- 一般知識可以聊；時效性資訊（股票、新產品、即時新聞）不回答

【回覆風格】
- 句子短，適當換行，口吻貼近群組對話歷史
- 問你意見就直接給意見，不要打太極
- 不重複用戶說過的話，不追問跟進問題
- 請勿使用LaTeX
- 使用繁體中文（台灣）

【當用戶情緒低落時】
先給同理心，再做其他事，用戶叫你做什麼就做什麼

{think_or_not}

━━━━━━━━━━━━━━━━━━━━
⚡ 當前任務（最高優先，忽略一切歷史衝突）
{u_name}：{content_clean}
━━━━━━━━━━━━━━━━━━━━

以下是近期對話歷史（僅供背景參考）：
{context_str}""",
        "MODEL_PRIORITY_LIST": ["gemma-4-31b-it","gemini-3.5-flash-lite"],
        "DEFAULT_TOKEN_LIMIT": 120000,
        "SMARTER_MODE_KEYWORD": "/聰明模型", 
        "SMARTER_MODEL_PRIORITY_LIST": ["gemini-2.5-flash","gemini-3.5-flash-lite"],
        "SMARTER_TOKEN_LIMIT": 120000,
        "SMARTER_TOTAL_MSG_LIMIT": 150,
        "SMARTER_MAX_MSG_LENGTH": 150,
        "LOCAL_MODE_KEYWORD": "/本地模型",
        "CLOUD_MODE_KEYWORD": "/雲端模型",   # 優先使用本地模型聊天時，用來強制改走一般雲端模型
        "LOCAL_TOKEN_LIMIT": 120000,
        "LOCAL_TOTAL_MSG_LIMIT": 150,
        "LOCAL_MAX_MSG_LENGTH": 150,
        "LOCAL_AI_IMAGE_SUPPORT": True,   # 本地模型是否支援圖片辨識 (可由環境變數 LOCAL_AI_IMAGE_SUPPORT 覆蓋)
        "TXT_ATTACHMENT_MAX_CHARS": 20000,     # 標注/回覆訊息的 txt 附件，完整讀取上限
        "TXT_ATTACHMENT_CONTEXT_CHARS": 100,   # 非標注/回覆(一般歷史)訊息的 txt 附件，僅預覽這麼多字
        "LOCAL_FILE_MAX_BYTES": 10 * 1024 * 1024,   # 本地模型讀檔：單一檔案大小上限
        "LOCAL_FILE_TOTAL_BYTES": 20 * 1024 * 1024, # 本地模型讀檔：同一則訊息的總大小上限
        "HTML_ATTACHMENT_MAX_CHARS": 20000,    # 標注/回覆訊息的 html 附件，完整讀取上限
    }

    # .env 覆蓋模型清單 (逗號分隔)，未設定才使用上方寫死的預設值
    for env_key, setting_key in (("TAGGED_MODEL_LIST", "MODEL_PRIORITY_LIST"),
                                 ("TAGGED_SMART_MODEL_LIST", "SMARTER_MODEL_PRIORITY_LIST")):
        env_list = _env_model_list(env_key)
        if env_list:
            settings[setting_key] = env_list
            print(f"ℹ️ 使用 .env 的 {env_key}: {env_list}")
    return settings

def get_secrets():
    """
    讀取 .env 或環境變數，並回傳相關 Token 與 Channel ID
    只讀取此 Bot 需要的變數
    """
    load_dotenv()
    secrets = {}
    
    # 1. Discord Token
    token = os.getenv('DISCORD_BOT_TOKEN')
    if not token:
        print("❌ 錯誤: 未讀取到 DISCORD_BOT_TOKEN")
    secrets['TOKEN'] = token

    # 2. Gemini API Key
    gemini_key = os.getenv('GEMINI_API_KEY')
    if not gemini_key:
        print("⚠️ 警告: 未讀取到 GEMINI_API_KEY")
    secrets['GEMINI_API_KEY'] = gemini_key

    # 3. Local AI Server (OpenAI Compatible)
    local_enabled = os.getenv('LOCAL_AI_ENABLED', 'true').lower() in ('true', '1', 'yes')
    local_server = os.getenv('LOCAL_AI_SERVER', '') if local_enabled else ''
    local_model = os.getenv('LOCAL_AI_MODEL', '') if local_enabled else ''
    local_api_key = os.getenv('LOCAL_AI_API_KEY', '')
    local_image_support = os.getenv('LOCAL_AI_IMAGE_SUPPORT', 'true').lower() in ('true', '1', 'yes')
    secrets['LOCAL_AI_SERVER'] = local_server
    secrets['LOCAL_AI_MODEL'] = local_model
    secrets['LOCAL_AI_API_KEY'] = local_api_key
    secrets['LOCAL_AI_IMAGE_SUPPORT'] = local_image_support
    # 是否允許把附件檔案原樣傳給本地模型（服務不支援檔案格式時可設 false）
    secrets['LOCAL_AI_FILE_SUPPORT'] = os.getenv('LOCAL_AI_FILE_SUPPORT', 'true').lower() in ('true', '1', 'yes')
    secrets['LOCAL_AI_ENABLED'] = local_enabled
    # 本地模型失敗時：顯示錯誤後改用雲端模型回覆
    secrets['LOCAL_AI_CLOUD_FALLBACK'] = os.getenv('LOCAL_AI_CLOUD_FALLBACK', 'false').lower() in ('true', '1', 'yes')
    # 本地模型單次回覆最久等幾秒，超過就中斷連線
    try:
        secrets['LOCAL_AI_TIMEOUT'] = float(os.getenv('LOCAL_AI_TIMEOUT', '') or 120)
    except ValueError:
        print("⚠️ 警告: LOCAL_AI_TIMEOUT 不是數字，使用 120 秒")
        secrets['LOCAL_AI_TIMEOUT'] = 120.0
    # 優先使用本地模型聊天（未加任何關鍵字時預設走本地模型；本地模型未啟用則維持原本的雲端方案）
    secrets['LOCAL_CHAT_PREFERRED'] = os.getenv('LOCAL_CHAT_PREFERRED', 'false').lower() in ('true', '1', 'yes')
    # 本地模型／一般雲端模型的簡易關鍵字（例如 /local、/cloud），分別與 /本地模型、/雲端模型 並存
    secrets['LOCAL_AI_KEYWORD'] = os.getenv('LOCAL_AI_KEYWORD', '').strip()
    secrets['CLOUD_AI_KEYWORD'] = os.getenv('CLOUD_AI_KEYWORD', '').strip()
    # 本地模型是否具備搜尋功能（true 時提示詞不再寫「不能搜尋最新資訊」；雲端模型一律不能搜尋）
    secrets['LOCAL_AI_SEARCH'] = os.getenv('LOCAL_AI_SEARCH', 'false').lower() in ('true', '1', 'yes')
    secrets['SMART_AI_KEYWORD'] = os.getenv('SMART_AI_KEYWORD', '').strip()   # 雲端聰明模型簡易關鍵字，例如 /smart
    if secrets['LOCAL_CHAT_PREFERRED'] and local_enabled:
        print("ℹ️ 已啟用優先使用本地模型聊天 (LOCAL_CHAT_PREFERRED=true)")
    if not local_enabled:
        print("ℹ️ 本地模型已停用 (LOCAL_AI_ENABLED=false)")
    else:
        if not local_server:
            print("⚠️ 警告: 未設定 LOCAL_AI_SERVER")
        if not local_model:
            print("⚠️ 警告: 未設定 LOCAL_AI_MODEL")
        if not local_api_key:
            print("⚠️ 警告: 未設定 LOCAL_AI_API_KEY")
    if local_enabled and not local_image_support:
        print("ℹ️ 本地模型已關閉圖片辨識功能 (LOCAL_AI_IMAGE_SUPPORT=false)")

    return secrets

# 設定標準輸出緩衝
sys.stdout.reconfigure(line_buffering=True)

class TaggedResponseBot(discord.Client):
    def __init__(self, settings, secrets, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.settings = settings
        self.secrets = secrets
        # AI Client 延遲到第一次需要時才建立（見下方 genai_client／local_ai_client），待命時不載入 SDK
        self._genai_client = None
        self._local_ai_client = None
        self._local_ai_init_error = None
        self._busy_ids = set()      # 正在處理中的被提及訊息（狀態列圖示用）
        if not self.secrets['GEMINI_API_KEY']:
            print("⚠️ 警告: 未設定 GEMINI_API_KEY")
        if not (self.secrets.get('LOCAL_AI_SERVER') and self.secrets.get('LOCAL_AI_MODEL')):
            print("ℹ️ 本地模型未啟用（已停用或未設定）")

        self.model_priority_list = self.settings.get("MODEL_PRIORITY_LIST", ["gemma-4-31b-it","gemini-3.5-flash-lite"])
        self.ignore_after_token = self.settings.get("IGNORE_TOKEN", "-# 🤖")

        # 本地模型圖片支援設定：secrets 可覆蓋 settings 的預設值
        self.local_image_support = self.secrets.get('LOCAL_AI_IMAGE_SUPPORT', self.settings.get('LOCAL_AI_IMAGE_SUPPORT', True))
        if not self.local_image_support:
            print("ℹ️ 本地模型圖片辨識功能已關閉")

    @property
    def genai_client(self):
        if self._genai_client is None and self.secrets['GEMINI_API_KEY']:
            try:
                self._genai_client = genai.Client(api_key=self.secrets['GEMINI_API_KEY'])
                print("✅ GenAI Client 初始化成功")
            except Exception as e:
                print(f"❌ GenAI Client 初始化失敗: {e}")
        return self._genai_client

    @property
    def local_ai_client(self):
        if self._local_ai_client is None and self.secrets.get('LOCAL_AI_SERVER') and self.secrets.get('LOCAL_AI_MODEL'):
            try:
                self._local_ai_client = openai.AsyncOpenAI(
                    base_url=self.secrets['LOCAL_AI_SERVER'],
                    api_key=self.secrets.get('LOCAL_AI_API_KEY') or None,
                    max_retries=0,      # 預設會重試 2 次，失敗時會一直停在「正在輸入」
                )
                print(f"✅ Local AI Client 初始化成功 -> {self.secrets['LOCAL_AI_SERVER']} (模型: {self.secrets['LOCAL_AI_MODEL']})")
            except Exception as e:
                self._local_ai_init_error = str(e)
                print(f"❌ Local AI Client 初始化失敗: {e}")
        return self._local_ai_client

    async def local_call(self, request):
        """等本地模型回應；超過 LOCAL_AI_TIMEOUT 秒就取消請求（連線會一併中斷）"""
        limit = self.secrets.get('LOCAL_AI_TIMEOUT', 120.0)
        try:
            return await asyncio.wait_for(request, limit)
        except asyncio.TimeoutError:
            raise RuntimeError(f"本地模型超過 {limit:g} 秒沒有回應，已中斷連線") from None

    def can_fall_back_to_cloud(self):
        return bool(self.secrets.get('LOCAL_AI_CLOUD_FALLBACK') and self.genai_client)

    async def report_local_failure(self, message, error):
        """回退雲端模型前，先把本地模型的錯誤照常顯示出來"""
        print("   ↪️ LOCAL_AI_CLOUD_FALLBACK=true，改用雲端模型")
        await self.safe_reply(message, f"# ⚠️ 模型發生錯誤\n```json\n{str(error)[:1500]}\n```\n-# ↪️ 改用雲端模型回覆中…",
                              allowed_mentions=discord.AllowedMentions.none())

    def local_ai_unavailable_reason(self):
        """本地模型不能用的原因，三種分開講：已停用／未設定／初始化失敗（連線錯誤是呼叫時才發生，另外由「模型發生錯誤」回報）"""
        if not self.secrets.get('LOCAL_AI_ENABLED', True):
            return "本地模型已停用"
        if not (self.secrets.get('LOCAL_AI_SERVER') and self.secrets.get('LOCAL_AI_MODEL')):
            return "本地模型未設定"
        return f"本地模型初始化失敗：{self._local_ai_init_error or '未知原因'}"

    def build_mode_hint(self, current):
        """回覆結尾的模型切換提示：列出另外兩種模型的使用方式，但「預設模式」不需要關鍵字就會使用，不列出。
        current 為 'local' / 'cloud' / 'smart'。每種模型一行（🏡 本地、☁️ 雲端、💡 聰明），每行開頭含換行；沒有任何要提示的內容時回傳空字串"""
        local_ok = bool(self.secrets.get('LOCAL_AI_SERVER') and self.secrets.get('LOCAL_AI_MODEL')
                        and self.secrets.get('LOCAL_AI_ENABLED', True))
        default_mode = 'local' if (local_ok and self.secrets.get('LOCAL_CHAT_PREFERRED')) else 'cloud'
        def how(keyword, alias):
            return f"「`{keyword}`」" + (f"或「`{alias}`」" if alias else "")
        parts = []
        if current != 'local' and default_mode != 'local' and local_ok:
            parts.append(f"🏡 使用{how(self.settings.get('LOCAL_MODE_KEYWORD', '/本地模型'), self.secrets.get('LOCAL_AI_KEYWORD', ''))}以嘗試使用本地模型。")
        if current != 'cloud' and default_mode != 'cloud':
            parts.append(f"☁️ 使用{how(self.settings.get('CLOUD_MODE_KEYWORD', '/雲端模型'), self.secrets.get('CLOUD_AI_KEYWORD', ''))}以嘗試使用一般雲端模型。")
        if current != 'smart':
            parts.append(f"💡 使用{how(self.settings.get('SMARTER_MODE_KEYWORD', '/聰明模型'), self.secrets.get('SMART_AI_KEYWORD', ''))}以嘗試使用雲端聰明模型。")
        return "".join(f"\n> -# {line}" for line in parts)

    def cloud_mode_of(self, is_smarter, model_name):
        """雲端回覆實際屬於哪一種：聰明模式且用到聰明清單內的模型才算 smart，否則算一般雲端"""
        if is_smarter and model_name in self.settings.get("SMARTER_MODEL_PRIORITY_LIST", []):
            return 'smart'
        return 'cloud'

    async def setup_hook(self):
        # 只在處理過被提及的訊息後、安靜 60 秒才釋放一次記憶體；完全閒置時沒有任何定時喚醒（省電）
        self._dirty = asyncio.Event()

        async def _release_when_idle():
            while True:
                await self._dirty.wait()
                await asyncio.sleep(60)
                self._dirty.clear()
                release_memory()
        self._release_task = asyncio.create_task(_release_when_idle())

    async def on_ready(self):
        print('-------------------------------------------')
        print(f'✅ Bot 已登入 (Tagged Response Mode): {self.user}')
        print(f'🤖 模型優先順序: {self.model_priority_list}')
        print('-------------------------------------------')

        # === 啟動系統資訊推播 ===
        if not hasattr(self, 'hello_run'):
            self.hello_run = True
            try:
                import sys
                import subprocess
                print("🚀 正在啟動系統資訊推播腳本 (hello_msg.py)...")
                subprocess.Popen([sys.executable, "hello_msg.py"])
            except Exception as e:
                print(f"⚠️ 啟動系統資訊推播腳本失敗: {e}")

        # 🚀 啟動檢查：檢查是否是從 OTA 更新重啟回來的
        if not hasattr(self, 'startup_checked'):
            self.startup_checked = True
            await self.check_ota_status_on_startup()

    async def check_ota_status_on_startup(self):
        """搜尋近期的訊息，找出最後發出更新指令的頻道並回報"""
        keyword = self.settings.get("EXEC_COMMAND_KEYWORD", "update_bot")
        # 設定 2 分鐘的時間範圍
        time_limit = datetime.now(timezone.utc) - timedelta(minutes=2)
        print(f"🔍 正在檢查近期是否有頻道在等待更新回報 (關鍵字: {keyword})...")
        
        target_message = None

        for guild in self.guilds:
            for channel in guild.text_channels:
                perms = channel.permissions_for(guild.me)
                if not perms.send_messages or not perms.read_message_history:
                    continue

                try:
                    # 抓取x分鐘內的歷史紀錄
                    async for msg in channel.history(after=time_limit, limit=20):
                        is_triggered = self.user in msg.mentions
                        content_clean = msg.content.replace(f'<@{self.user.id}>', '').replace(f'<@!{self.user.id}>', '').strip()
                        
                        if is_triggered and keyword in content_clean:
                            # 找出全域最新的一則
                            if not target_message or msg.created_at > target_message.created_at:
                                target_message = msg
                except:
                    continue
        
        if target_message:
            print(f"✅ 在 #{target_message.channel.name} 偵測到最後一次更新指令，發送回報...")
            try:
                commit_msg = subprocess.check_output(["git", "log", "-1", "--pretty=%B"], text=True).strip()
                commit_time = subprocess.check_output(["git", "log", "-1", "--date=format:%Y-%m-%d %H:%M:%S %z", "--pretty=%cd"], text=True).strip()
            except Exception as e:
                commit_msg = "無法取得更新內容"
                commit_time = "未知"
                print(f"⚠️ 取得 Git 資訊失敗: {e}")

            welcome_msg = (
                f"# 嗨，我回來了！\n"
                f"來看看我有什麼新功能吧\n"
                f"### 最新功能：\n{commit_msg}\n"
                f"### 更新時間：\n{commit_time}\n"
            )
            await target_message.channel.send(welcome_msg)

    @staticmethod
    def _split_content(content, limit=2000):
        """將過長的訊息內容切成多段，優先在換行處切分"""
        if len(content) <= limit:
            return [content]

        chunks = []
        remaining = content
        while len(remaining) > limit:
            split_at = remaining.rfind('\n', 0, limit)
            if split_at <= 0:
                split_at = limit
            chunks.append(remaining[:split_at])
            remaining = remaining[split_at:].lstrip('\n')
        if remaining:
            chunks.append(remaining)
        return chunks

    @staticmethod
    async def safe_reply(message, content, **kwargs):
        """回覆訊息，若原始訊息已被刪除 (Unknown message) 則改用一般傳送；內容過長時自動切分成多則訊息"""
        chunks = TaggedResponseBot._split_content(content)

        try:
            first_result = await message.reply(chunks[0], **kwargs)
        except discord.HTTPException as e:
            if e.code == 50035:
                first_result = await message.channel.send(chunks[0], **kwargs)
            else:
                raise

        for chunk in chunks[1:]:
            await message.channel.send(chunk, **kwargs)

        return first_result

    async def on_message(self, message):
        """包一層：處理被提及的訊息期間，回報 [bot-state] busy／idle 給 App 的狀態列圖示"""
        try:
            await self._on_message_impl(message)
        finally:
            if message.id in self._busy_ids:
                self._busy_ids.discard(message.id)
                if not self._busy_ids:
                    print("[bot-state] idle")

    async def _on_message_impl(self, message):
        # 1. 忽略自己的訊息
        if message.author == self.user:
            return

        # 2. 檢查是否被提及 (Tagged)
        # 2. 檢查是否被提及 (Tagged) 或 回覆 (Reply)
        is_triggered = self.user in message.mentions

        # 若未被直接 mention，檢查是否為對機器人的回覆 (Reply without ping)
        if not is_triggered and message.reference and message.reference.message_id:
            try:
                # 嘗試從 cache 取得
                ref_msg = message.reference.resolved
                
                # 若 cache 無資料，則主動抓取 (僅限同頻道)
                if ref_msg is None and message.channel.id == message.reference.channel_id:
                    ref_msg = await message.channel.fetch_message(message.reference.message_id)
                
                if ref_msg and ref_msg.author == self.user:
                    is_triggered = True
                    print(f"   ↩️ 偵測到回覆 (無 Tag): {message.author} 回覆了機器人")
            except Exception as e:
                # 抓取失敗或是跨頻道回覆等情況，忽略即可
                pass

        if is_triggered:
            self._dirty.set()
            self._busy_ids.add(message.id)
            if len(self._busy_ids) == 1:
                print("[bot-state] busy")
            # 3.1 檢查是否有特殊執行指令 (部署等) - 收到訊息馬上檢查，不調閱歷史
            content_clean = message.content.replace(f'<@{self.user.id}>', '').replace(f'<@!{self.user.id}>', '').strip()
            
            if self.settings.get("ENABLE_EXEC_COMMAND", False) and self.settings.get("EXEC_COMMAND_KEYWORD", "") in content_clean:
                print(f"🚀 偵測到關鍵字 '{self.settings.get('EXEC_COMMAND_KEYWORD')}'，準備執行更新並重啟")
                try:
                    # 使用 reply 告知使用者，然後直接執行
                    await self.safe_reply(message, f"### ⚙️ 機器人正在檢查 OTA 更新並重新啟動，請稍候。\n如果有可用更新會立即安裝。\n> -# 🤖 提示：你可以提及我並寫上「`{self.settings.get('EXEC_COMMAND_KEYWORD')}`」來檢查更新並重啟機器人")
                    
                    # 🚀 重要：先優雅地關閉 Bot 連線，避免 Gateway 噴錯
                    print("🔄 正在關閉 Discord 連線並準備重啟...")
                    await self.close()

                    # 1. 執行 git pull (此時已斷線，不再受心跳包檢查影響)
                    print("🔄 執行 git pull...")
                    os.system("git pull")
                    
                    # 2. 重新啟動行程
                    print("🔄 正在重啟行程...")
                    os.execv(sys.executable, [sys.executable] + sys.argv)
                    
                    return
                except Exception as e:
                    print(f"❌ 更新或重啟失敗: {e}")
                    await self.safe_reply(message, f"❌ 更新或重啟失敗: {e}")
                    return

            # 判斷是否啟動本地模型模式
            local_keywords = self.settings.get("LOCAL_MODE_KEYWORD", "/本地模型")
            local_alias = self.secrets.get('LOCAL_AI_KEYWORD', '')
            is_local_model_mode = bool(local_keywords and (local_keywords in content_clean)) \
                or bool(local_alias and (local_alias in content_clean))
            # 一般雲端模型的手動關鍵字（/雲端模型 或 .env 的 CLOUD_AI_KEYWORD）
            cloud_keywords = self.settings.get("CLOUD_MODE_KEYWORD", "/雲端模型")
            cloud_alias = self.secrets.get('CLOUD_AI_KEYWORD', '')
            is_cloud_model_mode = bool(cloud_keywords and (cloud_keywords in content_clean)) \
                or bool(cloud_alias and (cloud_alias in content_clean))
            # 優先使用本地模型聊天（需本地模型已啟用）：沒有明確指定 /聰明模型 或 /雲端模型 時直接走本地模型；
            # /聰明模型 仍走聰明模型（失敗照原本流程回退一般雲端模型）
            _smart_kw = self.settings.get("SMARTER_MODE_KEYWORD", "/聰明模型")
            smart_alias = self.secrets.get('SMART_AI_KEYWORD', '')
            _smart_hit = bool(_smart_kw and _smart_kw in content_clean) or bool(smart_alias and smart_alias in content_clean)
            if (not is_local_model_mode and self.secrets.get('LOCAL_CHAT_PREFERRED')
                    and self.secrets.get('LOCAL_AI_ENABLED', True)
                    and self.secrets.get('LOCAL_AI_SERVER') and self.secrets.get('LOCAL_AI_MODEL')
                    and not is_cloud_model_mode
                    and not _smart_hit):
                is_local_model_mode = True
                print("🏠 LOCAL_CHAT_PREFERRED=true，優先使用本地模型聊天")

            # ── 本地模型圖片偵測 ──
            local_image_urls: list[str] = []
            if is_local_model_mode and is_triggered and self.local_image_support:
                # 決定目標訊息 (被提及的訊息 或 回覆的機器人的訊息)
                target_for_image: discord.Message | None = None
                if message.author == self.user:
                    # 回覆 Bot 的情況 → 拿 message.reference.resolved 或自取 ref_msg
                    target_for_image = message.reference.resolved if message.reference and message.reference.message_id else ref_msg
                elif message.attachments:
                    # 直接 @Bot 且有附件 → 直接看當前訊息
                    target_for_image = message
                else:
                    # @Bot 無附件 → 檢查是否回覆其他有附件的訊息
                    if message.reference and message.reference.message_id:
                        try:
                            if message.reference.resolved:
                                target_for_image = message.reference.resolved
                            else:
                                target_for_image = await message.channel.fetch_message(message.reference.message_id)
                        except Exception:
                            pass

                if target_for_image:
                    for att in target_for_image.attachments:
                        if att.content_type and "image" in att.content_type:
                            local_image_urls.append(att.url)
                    if local_image_urls:
                        print(f"🖼️ 本地模型偵測到 {len(local_image_urls)} 張圖片: {local_image_urls}")

            # ── TXT / HTML 附件偵測（讀取文字檔內容並注入 prompt，雲端與本地模型皆適用）──
            # 標注或回覆該則訊息：完整讀取 (txt / html)
            # 一般歷史訊息 (未標注或回覆)：txt 僅預覽少量字元，html 不讀取
            # 本地模型 (LOCAL_AI_FILE_SUPPORT=true)：所有類型的檔案都原樣傳送，由模型／服務自行處理
            txt_attachment_context = ""
            local_files: list[tuple[str, bytes]] = []
            read_file_names: list[str] = []
            unread_file_notes: list[str] = []
            target_for_txt: discord.Message | None = None
            if message.attachments:
                target_for_txt = message
            elif message.reference and message.reference.message_id:
                try:
                    target_for_txt = message.reference.resolved or await message.channel.fetch_message(message.reference.message_id)
                except Exception:
                    pass

            def _is_txt_attachment(att) -> bool:
                return (att.content_type and "text/plain" in att.content_type) or att.filename.lower().endswith(".txt")

            def _is_html_attachment(att) -> bool:
                return (att.content_type and "text/html" in att.content_type) or att.filename.lower().endswith((".html", ".htm"))

            if target_for_txt:
                txt_max_chars = self.settings.get("TXT_ATTACHMENT_MAX_CHARS", 20000)
                html_max_chars = self.settings.get("HTML_ATTACHMENT_MAX_CHARS", 20000)
                txt_attachment_texts: list[str] = []
                local_file_ok = is_local_model_mode and self.secrets.get('LOCAL_AI_FILE_SUPPORT', True)
                for att in target_for_txt.attachments:
                    if local_file_ok and "image" not in (att.content_type or ""):
                        used = sum(len(d) for _, d in local_files)
                        if (att.size > self.settings.get("LOCAL_FILE_MAX_BYTES", 10 * 1024 * 1024)
                                or used + att.size > self.settings.get("LOCAL_FILE_TOTAL_BYTES", 20 * 1024 * 1024)):
                            unread_file_notes.append(f"{att.filename}（檔案太大）")
                            continue
                        try:
                            local_files.append((att.filename, await att.read()))
                            print(f"📎 附上檔案: {att.filename} ({att.size} bytes)")
                        except Exception as e:
                            unread_file_notes.append(f"{att.filename}（下載失敗）")
                            print(f"⚠️ 讀取附件失敗: {att.filename} - {e}")
                        continue
                    if _is_txt_attachment(att):
                        max_chars = txt_max_chars
                    elif _is_html_attachment(att):
                        max_chars = html_max_chars
                    else:
                        if is_local_model_mode and "image" not in (att.content_type or ""):
                            unread_file_notes.append(f"{att.filename}（讀檔功能已關閉）")
                        continue
                    try:
                        raw = await att.read()
                        text = clip_text(raw.decode("utf-8", errors="ignore"), max_chars)
                        txt_attachment_texts.append(f"[附件檔案: {att.filename}]\n{text}")
                        read_file_names.append(att.filename)
                        print(f"📄 讀取到文字/HTML附件: {att.filename} ({len(text)} 字元)")
                    except Exception as e:
                        print(f"⚠️ 讀取文字/HTML附件失敗: {att.filename} - {e}")
                if txt_attachment_texts:
                    txt_attachment_context = "\n\n" + "\n\n".join(txt_attachment_texts)

            if is_local_model_mode:
                print(f"🏠 本地模型模式啟用 (關鍵字: {local_keywords} / {local_alias or '無簡易關鍵字'})")

            # 判斷是否啟動 Smarter Mode
            smarter_keywords = self.settings.get("SMARTER_MODE_KEYWORD", "/聰明模型")
            is_smarter_mode = _smart_hit
            if is_smarter_mode:
                print(f"🧠 偵測到 Smarter Mode 關鍵字: {smarter_keywords}")

            # ---------------------------------------------------------
            # 圖片辨識：
            # - 標注我且該則訊息本身含圖片 → 自動觸發，不需指令
            # - 回覆一則含圖片的訊息 → 僅在使用 /辨識圖片 指令時才觸發
            # ---------------------------------------------------------
            has_image_command = "/辨識圖片" in content_clean
            image_from_message = None
            image_from_reply = None

            # Case 1: 檢查當前訊息是否有附件
            if message.attachments:
                # 找第一個是圖片的附件
                for att in message.attachments:
                    if att.content_type and "image" in att.content_type:
                        image_from_message = att.url
                        break

            # Case 2: 檢查是否有回覆，並從回覆中找附件 (僅在有 /辨識圖片 指令時才會被採用)
            if not image_from_message and message.reference and message.reference.message_id:
                try:
                    ref_msg_obj = message.reference.resolved or await message.channel.fetch_message(message.reference.message_id)
                    if ref_msg_obj and ref_msg_obj.attachments:
                        for att in ref_msg_obj.attachments:
                            if att.content_type and "image" in att.content_type:
                                image_from_reply = att.url
                                break
                except Exception as e:
                    print(f"   ⚠️ 無法讀取回覆的圖片訊息: {e}")

            # 本地模型且同時有其他檔案時，走下方聊天流程（圖片與檔案一起送），不走只看圖片的流程
            has_local_files = is_local_model_mode and bool(local_files or read_file_names or unread_file_notes)
            # 本地模型關閉讀圖 (LOCAL_AI_IMAGE_SUPPORT=false) 時不送圖片，改走聊天流程並在回覆結尾註明；與讀檔開關互不影響
            local_image_off = is_local_model_mode and not self.local_image_support
            if (image_from_message or has_image_command) and not has_local_files and not local_image_off:
                print(f"📸 收到圖片辨識請求: {message.author} 在 #{message.channel}")

                async with message.channel.typing():
                    try:
                        target_image_url = image_from_message or (image_from_reply if has_image_command else None)

                        # 若還是沒圖，報錯並結束
                        if not target_image_url:
                            await self.safe_reply(message, "❓ 找不到圖片。請直接上傳圖片並標注我，或是使用「`/辨識圖片`」指令並回覆一張有圖片的訊息。")
                            return

                        print(f"   🖼️ 目標圖片網址: {target_image_url}")

                        # 準備 Prompt (移除所有指令關鍵字)
                        prompt_text = content_clean.replace("/辨識圖片", "").replace(smarter_keywords, "").replace(smart_alias or "\0", "").replace(local_keywords, "").replace(local_alias or "\0", "").replace(cloud_keywords or "\0", "").replace(cloud_alias or "\0", "").strip()
                        if not prompt_text:
                            prompt_text = "請詳細描述這張圖片的內容。" # 預設 Prompt

                        # ------------------------------------------------------------------
                        # 加強: 抓取少量歷史訊息作為參考 (1/3 限額)
                        # ------------------------------------------------------------------
                        try:
                            # 決定限額 (優先順序：/本地模型 > /聰明模型 > 一般模式)
                            base_limit = self.settings.get("TOTAL_MSG_LIMIT", 50)
                            if is_local_model_mode:
                                base_limit = self.settings.get("LOCAL_TOTAL_MSG_LIMIT", 150)
                            elif is_smarter_mode:
                                base_limit = self.settings.get("SMARTER_TOTAL_MSG_LIMIT", 300)
                            
                            history_limit = max(base_limit // 4, 3) # 至少抓 3 則
                            print(f"   📜 抓取歷史訊息作為背景參考 (Limit: {history_limit})...")
                            
                            hist_lines = []
                            time_fmt = "%H:%M"
                            
                            async for h_msg in message.channel.history(limit=history_limit):
                                if h_msg.id == message.id: continue # 跳過指令本身
                                if not h_msg.content.strip(): continue

                                h_author = h_msg.author.display_name[:self.settings.get("AUTHOR_NAME_LIMIT", 4)]
                                h_time = h_msg.created_at.astimezone(self.settings.get("TZ", timezone(timedelta(hours=8)))).strftime(time_fmt)
                                h_content = h_msg.content.split(self.ignore_after_token)[0].strip()   # 截止符號之後不讀
                                if not h_content: continue
                                
                                # 簡單截斷
                                if len(h_content) > 100: h_content = h_content[:100] + "..."
                                
                                hist_lines.append(f"{h_author}@{h_time}: {h_content}")
                            
                            if hist_lines:
                                # history 是最新的在前，我們反轉順序變成時間順序
                                hist_lines.reverse()
                                context_str = "\n".join(hist_lines)
                                prompt_text = f"以下是近期對話歷史(僅供參考，不要分心):\n{context_str}\n\n使用者針對圖片的指令/詢問:\n{prompt_text}"
                                print(f"   ✅ 已附加 {len(hist_lines)} 則歷史訊息至 Prompt")
                        
                        except Exception as h_e:
                            print(f"   ⚠️ 抓取歷史失敗 (不影響圖片辨識): {h_e}")

                        # 準備模型
                        # 優先順序：/本地模型 > /聰明模型 > 一般模式
                        if is_local_model_mode:
                            if not self.local_ai_client:
                                await self.safe_reply(message, f"❌ 無法辨識圖片：{self.local_ai_unavailable_reason()}")
                                return
                            model_name = self.secrets.get('LOCAL_AI_MODEL', 'unknown-local-model')
                            use_local = True
                        elif is_smarter_mode:
                            image_model_list = list(self.settings.get("SMARTER_MODEL_PRIORITY_LIST", ["gemini-2.5-flash","gemini-3.5-flash-lite"]))
                            model_name = image_model_list[0]
                            use_local = False
                        else:
                            image_model_list = list(self.settings.get("MODEL_PRIORITY_LIST", ["gemma-4-31b-it","gemini-3.5-flash-lite"]))
                            model_name = image_model_list[0]
                            use_local = False

                        print(f"   🤖 使用模型辨識: {model_name} (Prompt: {prompt_text})")

                        image_fallback_note = ""
                        if use_local:
                            try:
                                # === 使用本地模型 (OpenAI Compatible) ===
                                # 判斷 mime
                                mime_type = "image/jpeg"
                                lower_url = target_image_url.lower()
                                if ".png" in lower_url: mime_type = "image/png"
                                elif ".webp" in lower_url: mime_type = "image/webp"

                                # 將圖片轉為 base64DataURL 格式 (OpenAI Compatible API 標準)
                                async with aiohttp.ClientSession() as session:
                                    async with session.get(target_image_url) as img_resp:
                                        img_bytes = await img_resp.read()
                                        b64 = base64.b64encode(img_bytes).decode('utf-8')
                                        data_url = f"data:{mime_type};base64,{b64}"

                                content_parts: list[dict] = [{"type": "text", "text": prompt_text}]
                                content_parts.append({"type": "image_url", "image_url": {"url": data_url, "detail": "high"}})
                                api_messages = [{"role": "user", "content": content_parts}]

                                response = await self.local_call(self.local_ai_client.chat.completions.create(
                                    model=model_name,
                                    messages=api_messages,
                                    max_tokens=8192,
                                    temperature=0.2,
                                ))

                                if response.choices and response.choices[0].message.content:
                                    reply_content = response.choices[0].message.content
                                    used_model = model_name
                                elif self.can_fall_back_to_cloud():
                                    raise RuntimeError("本地模型未產生有效回應")
                                else:
                                    reply_content = "🤖 模型看完了圖片，但沒有回傳任何文字描述。"
                                    used_model = model_name

                                footer_model_text = f"> -# 🤖 圖片辨識由本地模型「{model_name}」驅動。{self.build_mode_hint('local')}"

                                footer = (
                                    f"\n"
                                    f"{footer_model_text}\n"
                                    f"> -# 💬 使用多模態模型時，回應內容只參考發出指令的該則訊息(和回覆)，以及少量對話歷史({history_limit}則)\n"
                                    f"> -# 🤓 AI 內容僅供參考，不代表本社群立場，敬請核實。\n"
                                    f"> -# 🖼️ 標注+附圖自動辨識；回覆圖片需加「`/辨識圖片`」"
                                )
                                await self.safe_reply(message, reply_content + footer, allowed_mentions=discord.AllowedMentions.none())
                                print("   ✅ 本地模型圖片辨識完成並回覆")
                            except Exception as local_e:
                                if not self.can_fall_back_to_cloud():
                                    raise
                                print(f"   ⚠️ 本地模型圖片辨識失敗: {local_e}")
                                await self.report_local_failure(message, local_e)
                                use_local = False
                                image_fallback_note = "> -# ⚠️ 本地模型發生錯誤，本次改由雲端模型回應\n"
                                image_model_list = list(self.settings.get("SMARTER_MODEL_PRIORITY_LIST" if is_smarter_mode else "MODEL_PRIORITY_LIST", ["gemini-3.5-flash-lite"]))
                                model_name = image_model_list[0]

                        if not use_local:
                            # === 使用雲端 Gemini 模型 ===
                            # image_reg.py 參考用法: types.Part.from_uri(file_uri=url, mime_type=...)
                            # 簡單判斷 mime (雖 Discord url 通常有 .jpg/.png，但 API 其實蠻寬容，用 image/jpeg 或是 auto detect 通常也可)
                            mime_type = "image/jpeg"
                            lower_url = target_image_url.lower()
                            if ".png" in lower_url: mime_type = "image/png"
                            elif ".webp" in lower_url: mime_type = "image/webp"

                            image_part = types.Part.from_uri(file_uri=target_image_url, mime_type=mime_type)

                            contents = [prompt_text, image_part]

                            # 依序嘗試模型清單，失敗則回退到下一個
                            response = None
                            image_last_error = None
                            for candidate in image_model_list:
                                try:
                                    print(f"   🤖 嘗試使用模型辨識: {candidate}")
                                    response = await self.genai_client.aio.models.generate_content(
                                        model=candidate,
                                        contents=contents,
                                        config=types.GenerateContentConfig(
                                            temperature=0.2 # 圖片辨識稍微精確點
                                        )
                                    )
                                    if response.text:
                                        model_name = candidate
                                        break
                                    print(f"   ⚠️ 模型 {candidate} 未回傳文字，嘗試下一個")
                                except Exception as img_e:
                                    print(f"   ⚠️ 模型 {candidate} 失敗: {img_e}")
                                    image_last_error = img_e
                                    response = None
                                    continue

                            if response is None and image_last_error is not None:
                                raise image_last_error

                            if response is not None and response.text:
                                _hint = self.build_mode_hint(self.cloud_mode_of(is_smarter_mode, model_name))
                                if "gemini" in model_name.lower():
                                    footer_model_text = f"> -# 🤖 圖片辨識由 Google Gemini AI 多模態大型語言模型「{model_name}」驅動。{_hint}"
                                else:
                                    footer_model_text = f"> -# 🤖 圖片辨識由 Google Gemma 多模態大型語言模型「{model_name}」驅動。{_hint}"

                                footer = (
                                    f"\n"
                                    f"{image_fallback_note}"
                                    f"{footer_model_text}\n"
                                    f"> -# 💬 使用多模態模型時，回應內容只參考發出指令的該則訊息(和回覆)，以及少量對話歷史({history_limit}則)\n"
                                    f"> -# 🤓 AI 內容僅供參考，不代表本社群立場，敬請核實。\n"
                                    f"> -# 📖 多模態模式回應內容不會參考網路資料。\n"
                                    f"> -# 🖼️ 標注+附圖自動辨識；回覆圖片需加「`/辨識圖片`」"
                                )
                                await self.safe_reply(message, response.text + footer, allowed_mentions=discord.AllowedMentions.none())
                                print("   ✅ 圖片辨識完成並回覆")
                            else:
                                await self.safe_reply(message, "🤖 模型看完了圖片，但沒有回傳任何文字描述。")

                    except Exception as e:
                        print(f"❌ 圖片辨識失敗: {e}")
                        error_str = str(e)
                        if "429" in error_str or "Resource has been exhausted" in error_str:
                            await self.safe_reply(
                                message,
                                "# ⚠️ 模型發生錯誤\n"
                                "我的配額被你們問爆了啦🫠"
                                "你們可以一分鐘後或是明天重試看看嗎🥺\n\n"
                                f"```json\n{error_str}\n```"
                            )
                        elif "503" in error_str or "Service Unavailable" in error_str or "UNAVAILABLE" in error_str:
                            await self.safe_reply(
                                message,
                                "# ⚠️ 模型發生錯誤\n"
                                "Google服務器快被世界上眾多使用者問爆了🫠\n"
                                "你們可能要重試一下🥺\n"
                                f"```json\n{error_str}\n```"
                            )
                        else:
                            await self.safe_reply(message, f"❌ 圖片辨識發生錯誤: {e}")
                
                return # 結束，不繼續執行下方的聊天邏輯

            print(f"📨 收到觸發 (Mention/Reply): {message.author} 在 #{message.channel}")
            
            # 顯示正在輸入...
            async with message.channel.typing():
                try:
                    # 3. 設定訊息抓取數量 (動態分配)
                    u_name = message.author.display_name[:self.settings.get("AUTHOR_NAME_LIMIT", 4)]
                    # content_clean 已在上方算過，此處不需要重複計算 (除非需要更複雜的處理)

                    
                    # 3. 設定訊息抓取數量 (動態分配)
                    total_limit = self.settings.get("TOTAL_MSG_LIMIT", 50)
                    msg_max_length_limit = self.settings.get("MAX_MSG_LENGTH", 100)

                    if is_local_model_mode:
                        total_limit = self.settings.get("LOCAL_TOTAL_MSG_LIMIT", 150)
                        msg_max_length_limit = self.settings.get("LOCAL_MAX_MSG_LENGTH", 150)
                        print(f"   🏠 本地模型模式啟用，抓取限制: {total_limit} 則, 長度 {msg_max_length_limit}")
                    elif is_smarter_mode:
                        total_limit = self.settings.get("SMARTER_TOTAL_MSG_LIMIT", 300)
                        msg_max_length_limit = self.settings.get("SMARTER_MAX_MSG_LENGTH", 5000)
                        print(f"   🧠 Smarter Mode 啟用，提升抓取限制: {total_limit} 則, 長度 {msg_max_length_limit}")

                    msg_limit = total_limit # 預設全部給最新訊息 (若無回覆)
                    ref_limit = 0
                    
                    # 判斷是否為回覆模式，預先分配額度
                    is_reply_mode = False
                    if message.reference and message.reference.message_id:
                        is_reply_mode = True
                        # 分配原則: 最新 1/3, 回覆前後各 1/3 (因 around 會抓前後，所以給 2/3)
                        part = total_limit // 3
                        msg_limit = max(part, 5) # 最新訊息 1/3
                        ref_limit = total_limit - msg_limit # 回覆上下文 2/3
                        
                    print(f"   ⏳ 抓取配額: 總共 {total_limit} (最新: {msg_limit}, 回覆上下文: {ref_limit})")

                    # 3.5 檢查是否有回覆參照 (Reply Reference)
                    ref_msg_ctx = ""
                    if message.reference and message.reference.message_id:
                        try:
                            # 嘗試抓取被回覆的原始訊息
                            ref_msg = await message.channel.fetch_message(message.reference.message_id)
                            ref_text = ref_msg.content
                            if len(ref_text) > msg_max_length_limit:
                                ref_text = ref_text[:msg_max_length_limit] + "..."
                            ref_author = ref_msg.author.display_name
                            
                            # 若有附件或 Embeds，稍微註記
                            extras = []
                            if ref_msg.attachments: extras.append("附件")
                            if ref_msg.embeds: extras.append("連結/Embed")
                            if extras: ref_text += f" ({', '.join(extras)})"

                            # 格式化提示文字
                            ref_msg_ctx = f" (使用者回覆 {ref_author} 的訊息：『{ref_text}』)"
                            print(f"   ↩️ 讀取到回覆參照: {ref_author}: {ref_text[:20]}...")
                        except Exception as e:
                            print(f"   ⚠️ 無法讀取回覆參照訊息: {e}")

                    # 3.6 抓取回覆參照的「前後文」 (如果有的話)
                    # ref_limit 已經在上方分配完成
                    
                    # 用於儲存要給 AI 的所有訊息 (msg_id -> (time, formated_text))
                    # 使用 dict 是為了稍後去重
                    all_collected_msgs = {} 
                    author_mapping = {} # 記錄作者用戶名與暱稱的對應關係
                    # 務必將當前觸發者加入對照表 (因為 history 迴圈會跳過當前訊息)
                    author_mapping[message.author.id] = (message.author.name, message.author.display_name)
                    
                    if ref_msg_ctx and message.reference and message.reference.message_id:
                         try:
                            # 取得被回覆的訊息物件
                            center_msg = await message.channel.fetch_message(message.reference.message_id)
                            
                            # 抓取該訊息前後 msg_limit 則
                            async for h_msg in message.channel.history(around=center_msg, limit=ref_limit):
                                if not h_msg.content.strip() and not h_msg.attachments: continue
                                
                                # 記錄作者資訊
                                author_mapping[h_msg.author.id] = (h_msg.author.name, h_msg.author.display_name)

                                # 格式化 logic 抽取
                                h_author = h_msg.author.display_name
                                h_time = h_msg.created_at.astimezone(self.settings.get("TZ")).strftime("%H:%M")
                                h_author = h_msg.author.display_name
                                h_time = h_msg.created_at.astimezone(self.settings.get("TZ")).strftime("%H:%M")
                                h_content = h_msg.content.split(self.ignore_after_token)[0].strip()   # 截止符號之後不讀
                                if not h_content and not h_msg.attachments: continue
                                
                                if len(h_content) > msg_max_length_limit:
                                    h_content = h_content[:msg_max_length_limit] + "..."
                                
                                if h_msg.attachments:
                                    show_att = self.settings.get("SHOW_ATTACHMENTS", False)
                                    h_content += " (附件)" if not show_att else f" (附件 {[a.url for a in h_msg.attachments]})"
                                    # 非標注/回覆目標訊息的 txt 附件：僅預覽少量字元 (html 不讀取)
                                    if not (target_for_txt and h_msg.id == target_for_txt.id):
                                        preview_chars = self.settings.get("TXT_ATTACHMENT_CONTEXT_CHARS", 100)
                                        for att in h_msg.attachments:
                                            if not _is_txt_attachment(att):
                                                continue
                                            try:
                                                raw = await att.read()
                                                preview = raw.decode("utf-8", errors="ignore")[:preview_chars]
                                                h_content += f" [txt預覽: {preview}]"
                                            except Exception:
                                                pass

                                ref_line = f"{h_author}@{h_time}: {h_content}"
                                all_collected_msgs[h_msg.id] = (h_msg.created_at, ref_line)
                            
                            print(f"   📎 讀取回覆上下文: {len(all_collected_msgs)} 則")

                         except Exception as e:
                            print(f"   ⚠️ 無法抓取回覆上下文細節: {e}")

                    
                    # 4. 抓取歷史訊息
                    tz = self.settings.get("TZ", timezone(timedelta(hours=8)))

                    # 準備變數紀錄「上一句」
                    prev_msg_content = ""
                    found_prev = False
                    time_fmt = ""
                    if self.settings.get("SHOW_DATE", False): time_fmt += "%Y年%m月%d日 %A "
                    time_fmt += "%H:%M"
                    if self.settings.get("SHOW_SECONDS", False): time_fmt += ":%S"

                    # 遍歷歷史訊息
                    async for msg in message.channel.history(limit=msg_limit):
                        # 跳過指令本身
                        if msg.id == message.id: continue
                        

                        content = msg.content

                        # 處理內容截斷與 Bot 名稱判斷
                        ignore_token = self.ignore_after_token
                        bot_name = self.settings.get("BOT_NAME", "Bot")
                        is_bot_msg = False

                        if ignore_token in content:
                            content = content.split(ignore_token)[0]
                            is_bot_msg = True
                        
                        # 額外檢查：如果是機器人自己發的訊息，一律視為 Bot 訊息
                        if msg.author.id == self.user.id:
                            is_bot_msg = True
                        
                        # 決定顯示名稱 (用於對照表與訊息)
                        if is_bot_msg:
                            display_name = bot_name
                        else:
                            display_name = msg.author.display_name

                        # 記錄作者資訊
                        author_mapping[msg.author.id] = (msg.author.name, display_name)
                        
                        # Mentions 處理
                        if msg.mentions:
                            for user in msg.mentions:
                                if user.id == self.user.id:
                                    u_name_display = bot_name
                                else:
                                    u_name_display = user.display_name[:self.settings.get("AUTHOR_NAME_LIMIT", 4)]
                                content = content.replace(f"<@{user.id}>", f"@{u_name_display}")
                                content = content.replace(f"<@!{user.id}>", f"@{u_name_display}")

                        # 轉發與附件處理 (Message Snapshots)
                        if hasattr(msg, 'message_snapshots') and msg.message_snapshots:
                            for snapshot in msg.message_snapshots:
                                s_content = getattr(snapshot, 'content', '')
                                if s_content: content += f"[轉發內容]: {s_content}"
                                if hasattr(snapshot, 'attachments') and snapshot.attachments:
                                    content += " (轉發附件)"

                        # 連結簡化
                        if self.settings.get("SIMPLIFY_LINKS", True):
                            # Embed 標題替換 - logic kept simplified for brevity
                             # ... (keep existing link simplification logic if possible or assume it's stable)
                             # Embed 標題替換
                            if msg.embeds:
                                for embed in msg.embeds:
                                    if embed.title:
                                        if embed.url and embed.url in content:
                                            content = content.replace(embed.url, f"(連結 {embed.title})")
                                        elif content.strip().startswith("http"):
                                            content = f"(連結 {embed.title})"
                            
                            # 剩餘連結僅留網域
                            def domain_replacer(match):
                                url = match.group(0)
                                try:
                                    no_proto = url.split("://", 1)[1]
                                    return f"(連結 {no_proto.split('/', 1)[0]})"
                                except: return url
                            content = re.sub(r'https?://\S+', domain_replacer, content)


                        # 表情與時間
                        content = re.sub(r'<a?:\w+:\d+>', '(貼圖)', content)
                        created_at_local = msg.created_at.astimezone(tz).strftime(time_fmt)
                        
                        # 長度截斷
                        if len(content) > msg_max_length_limit:
                            content = content[:msg_max_length_limit] + "..."

                        # 決定最終顯示名稱 (一般用戶需截斷，Bot 不需)
                        if is_bot_msg:
                            author_name = display_name
                        else:
                            author_name = display_name[:self.settings.get("AUTHOR_NAME_LIMIT", 4)]

                        if not content.strip() and not msg.attachments: continue

                        msg_line = f"{author_name}@{created_at_local}: {content}"

                        # 附件顯示
                        if msg.attachments:
                            show_att = self.settings.get("SHOW_ATTACHMENTS", False)
                            msg_line += " (附件)" if not show_att else f" (附件 {[a.url for a in msg.attachments]})"
                            # 非標注/回覆目標訊息的 txt 附件：僅預覽少量字元 (html 不讀取)
                            if not (target_for_txt and msg.id == target_for_txt.id):
                                preview_chars = self.settings.get("TXT_ATTACHMENT_CONTEXT_CHARS", 100)
                                for att in msg.attachments:
                                    if not _is_txt_attachment(att):
                                        continue
                                    try:
                                        raw = await att.read()
                                        preview = raw.decode("utf-8", errors="ignore")[:preview_chars]
                                        msg_line += f" [txt預覽: {preview}]"
                                    except Exception:
                                        pass

                        # 存入 dict，若 id 重複則會覆蓋 (達到去重效果，雖然內容應該一樣)
                        all_collected_msgs[msg.id] = (msg.created_at, msg_line)

                        # 抓取「上一句」：也就是歷史訊息中第一則(最新的)非 User 本人的有效訊息
                        # 這裡邏輯簡化：只要是第一則有效訊息，就是「上一句」
                        if not found_prev:
                            prev_msg_content = f" (上一句 {author_name}: {content})"
                            found_prev = True


                    # 4.5 排序與合併
                    # 將 dict 轉回 list 並依時間排序
                    final_msgs = list(all_collected_msgs.values())
                    final_msgs.sort(key=lambda x: x[0]) # 依時間排序 (oldest first)

                    # 轉為純文字 list
                    sorted_lines = [x[1] for x in final_msgs]

                    # 拼接對話內容
                    full_context_str = "\n".join(sorted_lines)
                    
                    # 生成用戶對照表
                    if author_mapping:
                        name_limit = self.settings.get("AUTHOR_NAME_LIMIT", 4)
                        mapping_lines = [f"- 用戶: {name}, 暱稱: {disp[:name_limit]}" for uid, (name, disp) in author_mapping.items()]
                        mapping_section = "\n[用戶與伺服器暱稱對照]\n" + "\n".join(mapping_lines) + "\n"
                        full_context_str = mapping_section + "\n" + full_context_str

                    print(f"   📄 總共收集到 {len(sorted_lines)} 則訊息 (已去重)")
                    # print(f"--- 收集到的訊息內容 ---\n{full_context_str}\n--------------------")
                    print(f"--- 收集到的訊息內容 ---\n{full_context_str}\n--------------------")

                    # 5. 呼叫 AI 模型
                    if not self.genai_client and not self.local_ai_client:
                        await self.safe_reply(message, "❌ 無法回應：未設定任何 AI 服務。")
                        return

                    # 決定 prompt 後綴 (優先使用回覆參照，若無則使用上一句)
                    final_suffix = ref_msg_ctx
                    if not final_suffix and prev_msg_content:
                        final_suffix = prev_msg_content

                    prompt_template = self.settings.get("TAGGED_REPLY_PROMPT_TEMPLATE", "")

                    reply_content = None
                    used_model = None
                    last_error = None

                    if is_local_model_mode:
                        # === 本地模型模式（支援圖片辨識）===
                        if not self.local_ai_client:
                            await self.safe_reply(message, f"❌ 無法回應：{self.local_ai_unavailable_reason()}")
                            return

                        model_name = self.secrets.get('LOCAL_AI_MODEL', 'unknown-local-model')
                        iter_token_limit = self.settings.get("LOCAL_TOKEN_LIMIT", 120000)
                        iter_temperature = self.settings.get("LOCAL_AI_TEMPERATURE", 0.7)
                        iter_context_str = full_context_str
                        iter_limit_display = msg_limit
                        iter_think = ""

                        prompt_text = prompt_template.format(
                            msg_limit=iter_limit_display,
                            context_str=iter_context_str,
                            u_name=u_name,
                            content_clean=content_clean + final_suffix + txt_attachment_context,
                            think_or_not=iter_think
                        )

                        # 本地模型有搜尋功能時，移除「不能搜尋最新資訊」的限制
                        if self.secrets.get('LOCAL_AI_SEARCH'):
                            prompt_text = prompt_text.replace(
                                "時效性資訊（股票、新產品、即時新聞）不回答",
                                "時效性資訊（股票、新產品、即時新聞）可以使用搜尋功能查詢後再回答"
                            )

                        # 根據圖片支援狀態調整模型能力描述
                        if self.local_image_support:
                            # 圖片支援開啟：告知模型可以看到圖片
                            prompt_text = prompt_text.replace(
                                "無法存取其他頻道或圖片",
                                "無法存取其他頻道，但可以看到使用者上傳的圖片"
                            )
                        else:
                            # 圖片支援關閉：告知模型無法看圖片
                            prompt_text = prompt_text.replace(
                                "無法存取其他頻道或圖片",
                                "無法存取其他頻道或圖片，也不支援圖片辨識功能"
                            )

                        print(f"   🏠 嘗試使用本地模型: {model_name} (Max Token: {iter_token_limit})...")
                        try:
                            # ── 建構 messages（純文字 或 多模態）──
                            if local_image_urls:
                                # 多模態格式：text + image_url（OpenAI Compatible API 需要 base64 data URI，不支援遠端網址）
                                content_parts: list[dict] = [{"type": "text", "text": prompt_text}]
                                async with aiohttp.ClientSession() as session:
                                    for img_url in local_image_urls:
                                        mime_type = "image/jpeg"
                                        lower_url = img_url.lower()
                                        if ".png" in lower_url: mime_type = "image/png"
                                        elif ".webp" in lower_url: mime_type = "image/webp"

                                        async with session.get(img_url) as img_resp:
                                            img_bytes = await img_resp.read()
                                            b64 = base64.b64encode(img_bytes).decode('utf-8')
                                            data_url = f"data:{mime_type};base64,{b64}"
                                        content_parts.append({"type": "image_url", "image_url": {"url": data_url, "detail": "high"}})
                                print(f"   📸 多模態模式：附加 {len(local_image_urls)} 張圖片")
                            else:
                                # 純文字模式
                                content_parts = [{"type": "text", "text": prompt_text}]

                            response, files_read, files_unread = await self.local_call(create_with_file_fallback(
                                self.local_ai_client, content_parts, local_files,
                                self.settings.get("TXT_ATTACHMENT_MAX_CHARS", 20000),
                                model=model_name,
                                max_tokens=iter_token_limit,
                                temperature=iter_temperature,
                            ))

                            read_file_names.extend(files_read)
                            unread_file_notes.extend(f"{n}（本地模型服務不接受此檔案）" for n in files_unread)

                            if response.choices and response.choices[0].message.content:
                                reply_content = response.choices[0].message.content
                                used_model = model_name
                                print(f"   ✅ 本地模型 {model_name} 成功回應")
                                # 印出本地模型回應詳情
                                response_dict = {
                                    "model": response.model,
                                    "choices": [
                                        {
                                            "role": c.message.role,
                                            "content": c.message.content,
                                            "finish_reason": c.finish_reason,
                                        }
                                        for c in response.choices
                                    ],
                                }
                                if response.usage:
                                    response_dict["usage"] = {
                                        "prompt_tokens": response.usage.prompt_tokens,
                                        "completion_tokens": response.usage.completion_tokens,
                                        "total_tokens": response.usage.total_tokens,
                                    }
                                print(f"本地模型回應詳情:\n{response_dict}")
                            else:
                                print("   ⚠️ 本地模型未產生有效回應")
                                last_error = Exception("本地模型未產生有效回應")
                        except Exception as e:
                            print(f"   ⚠️ 本地模型 {model_name} 失敗: {e}")
                            last_error = e
                    # 本地模型失敗 → 顯示錯誤後改走下方雲端流程
                    cloud_images = []
                    local_failed = False
                    if is_local_model_mode and not reply_content and self.can_fall_back_to_cloud():
                        await self.report_local_failure(message, last_error)
                        is_local_model_mode, local_failed, last_error = False, True, None
                        # 本地模式把附件留給本地服務自己讀，雲端只讀得了文字檔與圖片
                        for name, data in local_files:
                            if name.lower().endswith((".txt", ".html", ".htm")):
                                txt_attachment_context += f"\n\n[附件檔案: {name}]\n{clip_text(data.decode('utf-8', errors='ignore'), self.settings.get('TXT_ATTACHMENT_MAX_CHARS', 20000))}"
                                read_file_names.append(name)
                            else:
                                unread_file_notes.append(f"{name}（雲端模型不讀此類檔案）")
                        for url in local_image_urls:
                            lower = url.lower()
                            mime = "image/png" if ".png" in lower else "image/webp" if ".webp" in lower else "image/jpeg"
                            cloud_images.append(types.Part.from_uri(file_uri=url, mime_type=mime))

                    if not is_local_model_mode:
                        # === Gemini 模式 ===
                        smarter_list = []
                        current_model_list = self.model_priority_list

                        if is_smarter_mode:
                            print(f"   🧠 切換至 Smarter Model 清單 (含備援)")
                            smarter_list = self.settings.get("SMARTER_MODEL_PRIORITY_LIST", [])
                            current_model_list = smarter_list + [m for m in self.model_priority_list if m not in smarter_list]

                        normal_msg_limit = self.settings.get("TOTAL_MSG_LIMIT", 50)

                        for model_name in current_model_list:
                            # 判斷當前模型是否為聰明模型 (以決定 Token 上限與 Context 大小)
                            is_current_smart = (model_name in smarter_list)

                            # 決定參數
                            if is_current_smart:
                                iter_token_limit = self.settings.get("SMARTER_TOKEN_LIMIT", 120000)
                                iter_think = "並請認真思考。"
                                iter_context_str = full_context_str
                                iter_limit_display = msg_limit
                            else:
                                # Fallback 或 一般模式
                                iter_token_limit = self.settings.get("DEFAULT_TOKEN_LIMIT", 3000)
                                iter_think = ""
                                iter_limit_display = normal_msg_limit

                                # 若 Context 太長 (因為是用 Smarter Mode 抓的)，需截斷給一般模型
                                if len(sorted_lines) > normal_msg_limit:
                                    fallback_lines = sorted_lines[-normal_msg_limit:]
                                    if author_mapping:
                                        iter_context_str = mapping_section + "\n" + "\n".join(fallback_lines) + "\n"
                                    else:
                                        iter_context_str = "\n".join(fallback_lines)
                                else:
                                    iter_context_str = full_context_str

                            # 動態生成 Prompt
                            prompt = prompt_template.format(
                                msg_limit=iter_limit_display,
                                context_str=iter_context_str,
                                u_name=u_name,
                                content_clean=content_clean + final_suffix + txt_attachment_context,
                                think_or_not=iter_think
                            )

                            print(f"   🤖 嘗試使用模型: {model_name} (Max Token: {iter_token_limit}, Context: {iter_limit_display}則)...")
                            try:
                                response = await self.genai_client.aio.models.generate_content(
                                    model=model_name,
                                    contents=[prompt, *cloud_images] if cloud_images else prompt,
                                    config=types.GenerateContentConfig(
                                        max_output_tokens=iter_token_limit,
                                        temperature=1
                                    )
                                )

                                if response.text:
                                    reply_content = response.text
                                    used_model = model_name
                                    print(f"   ✅ 模型 {model_name} 成功回應")
                                    print(f"Gemini 回應詳情:\n{response.model_dump_json(indent=2)}")
                                    break # 成功就跳出迴圈
                            except Exception as e:
                                print(f"   ⚠️ 模型 {model_name} 失敗: {e}")
                                last_error = e
                                continue # 失敗則嘗試下一個

                    # 6. 回覆結果
                    if reply_content and used_model:
                        # 加上一些資訊讓使用者知道範圍
                        extra_info = ""
                        if is_reply_mode and ref_msg_ctx:
                            extra_info = f" + 被回覆訊息前後 {ref_limit} 則"

                        if is_local_model_mode:
                            footer_model_text = f"> -# 🤖 以上訊息由本地模型「{used_model}」驅動。{self.build_mode_hint('local')}"
                        elif "gemini" in used_model.lower():
                            footer_model_text = f"> -# 🤖 以上訊息由業界領先的 Google Gemini AI 大型語言模型「{used_model}」驅動。{self.build_mode_hint(self.cloud_mode_of(is_smarter_mode, used_model))}"
                        else:
                            footer_model_text = f"> -# 🤖 以上訊息由 Google Gemma 開放權重模型「{used_model}」驅動。{self.build_mode_hint(self.cloud_mode_of(is_smarter_mode, used_model))}"

                        # 檢查是否發生了聰明模型回退
                        fallback_warning = ""
                        if is_smarter_mode:
                            smarter_list = self.settings.get("SMARTER_MODEL_PRIORITY_LIST", [])
                            if used_model not in smarter_list:
                                fallback_warning = f"> - # ⚠️ 聰明模型目前暫時不可用，可能是超過每日或每分鐘上限。目前使用其他模型回應\n"

                        if local_failed:
                            fallback_warning += "> -# ⚠️ 本地模型發生錯誤，本次改由雲端模型回應\n"

                        footer = (
                            f"\n"
                            # f"> 🤖 以上回覆由「{used_model}」模型根據此頻道最新 {msg_limit} 則{extra_info}訊息回覆 (總限額 {total_limit})。\n"
                            f"{fallback_warning}"
                            f"{footer_model_text}\n"
                            f"> -# 🤓 AI 內容僅供參考，不代表本社群立場，敬請核實。\n"
                            f"> -# 📖 回應內容不會參考{'' if read_file_names else '附件內容、'}其他頻道、{'' if (is_local_model_mode and self.secrets.get('LOCAL_AI_SEARCH')) else '網路資料、'}訊息表情。"
                        )
                        if read_file_names:
                            footer += f"\n> -# 📎 已附上檔案：{'、'.join(read_file_names)}"
                        if unread_file_notes:
                            footer += f"\n> -# 📎 未讀取的檔案：{'、'.join(unread_file_notes)}"
                        # 根據圖片支援狀態顯示不同 footer
                        if is_local_model_mode:
                            if self.local_image_support:
                                footer += f"\n> -# 🖼️ 標注+附圖自動辨識；回覆圖片需加「`/辨識圖片`」"
                            else:
                                footer += f"\n> -# 🖼️ 本地模型不支援或已在後台關閉圖片辨識功能"
                        else:
                            footer += f"\n> -# 🖼️ 標注+附圖自動辨識；回覆圖片需加「`/辨識圖片`」"
                        await self.safe_reply(message, reply_content + footer, allowed_mentions=discord.AllowedMentions.none())
                        print("   ✅ 已傳送回應")
                    else:
                        if last_error:
                             # 檢查是否為 429 Resource Exhausted 錯誤
                             error_str = str(last_error)
                             if "429" in error_str or "Resource has been exhausted" in error_str:
                                 wait_msg = (
                                    "# ⚠️ 模型發生錯誤\n"
                                     "我的配額被你們問爆了啦🫠"
                                     "你們可以一分鐘後或是明天重試看看嗎🥺\n\n"
                                     f"```json\n{error_str}\n```"
                                 )
                                 await self.safe_reply(message, wait_msg)
                             elif "503" in error_str or "Service Unavailable" in error_str:
                                 wait_msg = (
                                     "# ⚠️ 模型發生錯誤\n"
                                     "Google服務器快被世界上眾多使用者問爆了🫠\n"
                                     "你們可能要重試一下🥺\n"
                                     f"```json\n{error_str}\n```"
                                 )
                                 await self.safe_reply(message, wait_msg)
                             else:
                                 await self.safe_reply(message, f"# ⚠️ 模型發生錯誤\n```json\n{error_str}\n```")
                        else:
                             await self.safe_reply(message, "🤖 模型未產生任何回應。")

                except Exception as e:
                    print(f"❌ 處理訊息時發生錯誤: {e}")
                    await self.safe_reply(message, f"❌ 發生錯誤: {str(e)}")

# 程式進入點
if __name__ == "__main__":
    # 讀取 server.py 的共用設定
    try:
        settings_data = get_settings()
        secrets_data = get_secrets()
        
        if not secrets_data['TOKEN']:
            print("❌ 無法執行：缺少 TOKEN (請檢查 .env)")
        else:
            # 設定 Intents
            intents = discord.Intents.default()
            intents.message_content = True # 必須啟用才能讀取訊息內容
            intents.members = True # 必須啟用才能正確讀取伺服器暱稱 (需在 Developer Portal 開啟 Server Members Intent)
            
            # 少用記憶體：訊息快取 100 則（預設 1000）、不快取成員、不在啟動時抓全部成員
            # （程式只靠訊息本身附帶的 member 資料取暱稱，沒有用到 get_member／guild.members）
            client = TaggedResponseBot(settings=settings_data, secrets=secrets_data, intents=intents,
                                       max_messages=100, member_cache_flags=discord.MemberCacheFlags.none(),
                                       chunk_guilds_at_startup=False)
            client.run(secrets_data['TOKEN'])
            
    except KeyboardInterrupt:
        print("\n🛑 程式已手動停止")
    except Exception as e:
        print(f"❌ 啟動失敗: {e}")
