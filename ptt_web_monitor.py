import logging
import threading
import time
import datetime
import requests
import json
import traceback
import random
from flask import Flask, render_template_string, request, jsonify

# ==========================================
# Flask 設定與全域變數
# ==========================================
app = Flask(__name__)

# 全域狀態 (Global Status)
bot_status = {
    "is_running": False,
    "last_check": "尚未執行",
    "logs": []
}

# 監控執行緒事件
stop_event = threading.Event()
bot_thread = None

# 預設設定 (由前端修改後，startBot 會更新此變數)
current_config = {
    "telegram_token": "",
    "telegram_chat_id": "",
    "check_interval": 300,
    "watch_list": [
        {"board": "Gossiping", "keywords": "地震, 颱風", "authors": ""}
    ]
}

# ==========================================
# 核心監控邏輯 (PTTMonitor Class)
# ==========================================
class PTTMonitor:
    def __init__(self, config):
        self.tg_token = config.get('telegram_token', '')
        self.tg_chat_id = config.get('telegram_chat_id', '')
        self.watch_list = self._parse_watch_list(config.get('watch_list', []))
        self.interval = max(int(config.get('check_interval', 300)), 60)
        self.api_base = "https://www.pttweb.cc/api/v1/posts"
        
        # 修正 4: 初始化時間調整 - 設定為當前時間減去 60 秒，避免啟動時漏掉剛發佈的文章
        self.last_check_time = int(time.time()) - 60 

    def _parse_watch_list(self, raw_list):
        parsed = []
        if not isinstance(raw_list, list):
            return []

        for item in raw_list:
            board = item.get('board', '')

            kws_field = item.get('keywords', '')
            auths_field = item.get('authors', '')

            # 支援 keywords/authors 為 list 或 str
            if isinstance(kws_field, list):
                kws = [str(k).strip() for k in kws_field if str(k).strip()]
            elif isinstance(kws_field, str):
                kws = [k.strip() for k in kws_field.split(',') if k.strip()]
            else:
                kws = []

            if isinstance(auths_field, list):
                auths = [str(a).strip() for a in auths_field if str(a).strip()]
            elif isinstance(auths_field, str):
                auths = [a.strip() for a in auths_field.split(',') if a.strip()]
            else:
                auths = []

            parsed.append({
                "board": board,
                "keywords": kws,
                "authors": auths
            })
        return parsed

    def log(self, message):
        timestamp = datetime.datetime.now().strftime('%H:%M:%S')
        log_entry = f"[{timestamp}] {message}"
        print(log_entry)
        bot_status['logs'].insert(0, log_entry)
        if len(bot_status['logs']) > 100:
            bot_status['logs'].pop()

    def send_telegram(self, message):
        if not self.tg_token or not self.tg_chat_id:
            self.log("[錯誤] 未設定 Telegram Token 或 Chat ID")
            return

        url = f"https://api.telegram.org/bot{self.tg_token}/sendMessage"
        payload = {
            "chat_id": self.tg_chat_id,
            "text": message,
            "disable_web_page_preview": True
        }
        try:
            res = requests.post(url, json=payload, timeout=10)
            if res.status_code != 200:
                self.log(f"[連線錯誤] Telegram 發送失敗: {res.text}")
        except Exception as e:
            self.log(f"[連線錯誤] Telegram 發送失敗: {e}")

    def fetch_post_list(self, board):
        try:
            url = f"{self.api_base}/{board}?limit=40"
            headers = {"User-Agent": "Mozilla/5.0"}
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                return res.json().get('list', [])
            return []
        except Exception:
            return []

    def fetch_post_details(self, board, aid):
        try:
            url = f"{self.api_base}/{board}/{aid}"
            headers = {"User-Agent": "Mozilla/5.0"}
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                return res.json()
            return None
        except Exception:
            return None

    def check_post(self, post_summary, rules, board):
        title = post_summary.get('title', '')
        author = post_summary.get('author', '')
        aid = post_summary.get('aid', '')
        post_time = post_summary.get('createdAt', 0)

        if post_time <= self.last_check_time:
            return None

        match_reasons = []
        target_authors = rules.get('authors', [])
        target_keywords = rules.get('keywords', [])

        if target_authors and author in target_authors:
            match_reasons.append(f"作者命中: {author}")

        keywords_found_in_title = False
        if target_keywords:
            for kw in target_keywords:
                if kw in title:
                    match_reasons.append(f"標題關鍵字: {kw}")
                    keywords_found_in_title = True
                    break
            
            if not keywords_found_in_title:
                self.log(f"  -> 深入檢查: [{board}] {title} ...")
                detail = self.fetch_post_details(board, aid)
                time.sleep(1)
                
                if detail:
                    full_text = detail.get('content', '')
                    for c in detail.get('comments', []):
                        full_text += c.get('content', '')

                    for kw in target_keywords:
                        if kw in full_text:
                            match_reasons.append(f"推文/內文命中: {kw}")
                            break

        if match_reasons:
            return " & ".join(match_reasons)
        return None

    def run_loop(self):
        self.log("監控服務已啟動")
        self.send_telegram("PTT 監控機器人已啟動 (Web版)")
        
        while not stop_event.is_set():
            loop_start_time = int(time.time())
            bot_status['last_check'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            
            try:
                for task in self.watch_list:
                    if stop_event.is_set(): break
                    
                    board = task['board']
                    if not board: continue
                    
                    posts = self.fetch_post_list(board)
                    posts.sort(key=lambda x: x.get('createdAt', 0))

                    for post in posts:
                        if stop_event.is_set(): break
                        reason = self.check_post(post, task, board)
                        if reason:
                            title = post.get('title')
                            link = f"https://www.pttweb.cc/bbs/{board}/{post.get('aid')}"
                            msg = f"【新訊】{board}\n原因: {reason}\n標題: {title}\n連結: {link}"
                            self.send_telegram(msg)
                            self.log(f"發現目標: {title}")
                    time.sleep(2)

                self.last_check_time = loop_start_time
                
            except Exception as e:
                # 修正 2: 將 traceback 記錄到 Web UI 日誌
                self.log(f"發生嚴重錯誤: {e}")
                self.log(traceback.format_exc())

            for _ in range(self.interval):
                if stop_event.is_set(): break
                time.sleep(1)

        self.log("監控服務已停止")
        bot_status['is_running'] = False

# ==========================================
# Flask 路由設定 (Route Setup)
# ==========================================

@app.route('/')
def index():
    """主頁面，渲染 Web UI"""
    return render_template_string(HTML_TEMPLATE)

@app.route('/api/status', methods=['GET'])
def get_status():
    """獲取機器人運行狀態與日誌"""
    return jsonify(bot_status)

@app.route('/api/config', methods=['GET'])
def get_config():
    frontend_config = current_config.copy()
    wl = []
    for item in current_config.get('watch_list', []):
        kws = item.get('keywords', '')
        auths = item.get('authors', '')
        # 支援 list 或 str
        if isinstance(kws, list):
            kws_str = ', '.join([str(k) for k in kws])
        else:
            kws_str = str(kws)
        if isinstance(auths, list):
            auths_str = ', '.join([str(a) for a in auths])
        else:
            auths_str = str(auths)
        wl.append({
            "board": item.get('board', ''),
            "keywords": kws_str,
            "authors": auths_str
        })
    frontend_config['watch_list'] = wl
    return jsonify(frontend_config)

@app.route('/api/start', methods=['POST'])
def start_bot():
    global bot_thread, current_config

    if bot_status['is_running']:
        return jsonify({"success": False, "message": "機器人已在運行中"})

    try:
        new_config = request.get_json() or {}
        updated_watch_list = []
        for item in new_config.get('watch_list', []):
            # keywords 可能是字串或清單，兼容兩者
            kws_field = item.get('keywords', '')
            if isinstance(kws_field, list):
                kws = [str(k).strip() for k in kws_field if str(k).strip()]
            elif isinstance(kws_field, str):
                kws = [k.strip() for k in kws_field.split(',') if k.strip()]
            else:
                kws = []

            auths_field = item.get('authors', '')
            if isinstance(auths_field, list):
                auths = [str(a).strip() for a in auths_field if str(a).strip()]
            elif isinstance(auths_field, str):
                auths = [a.strip() for a in auths_field.split(',') if a.strip()]
            else:
                auths = []

            updated_watch_list.append({
                "board": item.get("board", ""),
                "keywords": kws,
                "authors": auths
            })

        current_config = {
            "telegram_token": new_config.get('telegram_token', current_config.get('telegram_token', '')),
            "telegram_chat_id": new_config.get('telegram_chat_id', current_config.get('telegram_chat_id', '')),
            "check_interval": new_config.get('check_interval', current_config.get('check_interval', 300)),
            "watch_list": updated_watch_list
        }

        stop_event.clear()
        monitor = PTTMonitor(current_config)
        bot_thread = threading.Thread(target=monitor.run_loop, daemon=True)
        bot_thread.start()

        bot_status['is_running'] = True
        return jsonify({"success": True, "message": "監控已啟動"})

    except Exception as e:
        bot_status['is_running'] = False
        traceback.print_exc()
        return jsonify({"success": False, "message": f"啟動失敗: {e}"})

@app.route('/api/stop', methods=['POST'])
def stop_bot():
    """停止機器人"""
    global bot_thread
    if bot_status['is_running']:
        stop_event.set()
        # 等待執行緒結束 (非必要，但較安全)
        if bot_thread and bot_thread.is_alive():
            bot_thread.join(timeout=5) 
            
        bot_status['is_running'] = False
        return jsonify({"success": True, "message": "監控已停止"})
    
    return jsonify({"success": False, "message": "機器人未運行"})


# ==========================================
# 前端介面 (HTML/JS)
# ==========================================
HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="zh-TW">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>PTT 監控機器人控制台</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <!-- 延遲載入 Alpine.js，確保 appData() 在 Alpine 初始化前已定義 -->
    <script defer src="https://cdn.jsdelivr.net/npm/alpinejs@3.x.x/dist/cdn.min.js"></script>
    <style>
        body { background-color: #f3f4f6; font-family: 'Segoe UI', sans-serif; }
        .log-box { height: 300px; overflow-y: auto; font-family: monospace; background-color: #222; }
        .log-box div { white-space: pre-wrap; word-break: break-all; }
        [x-cloak] { display: none !important; }
    </style>
</head>
<body class="p-6">

<!-- 修正 1: 在 body 標籤中加入 x-init="init()" 確保自動初始化 -->
<div x-data="appData()" x-init="init()" class="max-w-4xl mx-auto space-y-6" x-cloak>
    
    <!-- 標題區 -->
    <div class="flex justify-between items-center bg-white p-6 rounded-lg shadow">
        <div>
            <h1 class="text-2xl font-bold text-gray-800">PTT 監控機器人</h1>
            <p class="text-sm text-gray-500">狀態: <span x-text="status.is_running ? '🟢 運行中' : '🔴 已停止'" class="font-bold"></span></p>
            <p class="text-xs text-gray-400">最後掃描: <span x-text="status.last_check"></span></p>
        </div>
        <div>
            <button type="button" x-show="!status.is_running" @click="startBot" class="bg-green-600 hover:bg-green-700 text-white font-bold py-2 px-6 rounded transition">
                啟動監控
            </button>
            <button type="button" x-show="status.is_running" @click="stopBot" class="bg-red-600 hover:bg-red-700 text-white font-bold py-2 px-6 rounded transition">
                停止運行
            </button>
        </div>
    </div>

    <!-- 設定區 -->
    <div class="bg-white p-6 rounded-lg shadow">
        <h2 class="text-xl font-semibold mb-4 border-b pb-2">⚙️ 基本設定</h2>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
                <label class="block text-sm font-medium text-gray-700">Telegram Bot Token</label>
                <input type="text" x-model="config.telegram_token" class="mt-1 block w-full rounded-md border-gray-300 shadow-sm border p-2" placeholder="123456:ABC-Def...">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700">Telegram Chat ID</label>
                <input type="text" x-model="config.telegram_chat_id" class="mt-1 block w-full rounded-md border-gray-300 shadow-sm border p-2" placeholder="987654321">
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700">掃描頻率 (秒)</label>
                <input type="number" x-model.number="config.check_interval" class="mt-1 block w-full rounded-md border-gray-300 shadow-sm border p-2" min="60">
            </div>
        </div>
    </div>

    <!-- 監控清單 -->
    <div class="bg-white p-6 rounded-lg shadow">
        <div class="flex justify-between items-center mb-4 border-b pb-2">
            <h2 class="text-xl font-semibold">📋 監控看板規則</h2>
            <button type="button" @click="addRule" class="text-sm bg-blue-100 text-blue-700 py-1 px-3 rounded hover:bg-blue-200 shadow-sm border border-blue-200">
                + 新增規則
            </button>
        </div>
        
        <div class="space-y-4">
            <!-- 使用唯一 ID 作為 key，避免操作異常 -->
            <template x-for="(rule, index) in watchList" :key="rule.id">
                <div class="flex flex-col md:flex-row gap-3 items-start md:items-center bg-gray-50 p-3 rounded border">
                    <div class="w-full md:w-1/4">
                        <label class="text-xs text-gray-500 block">看板名稱 (英文)</label>
                        <input type="text" x-model="rule.board" class="w-full border rounded p-1" placeholder="例如: Gossiping">
                    </div>
                    <div class="w-full md:w-1/3">
                        <label class="text-xs text-gray-500 block">關鍵字 (逗號分隔)</label>
                        <input type="text" x-model="rule.keywords" class="w-full border rounded p-1" placeholder="地震, 停電">
                    </div>
                    <div class="w-full md:w-1/4">
                        <label class="text-xs text-gray-500 block">作者ID (逗號分隔)</label>
                        <input type="text" x-model="rule.authors" class="w-full border rounded p-1" placeholder="obov, test5566">
                    </div>
                    <div class="w-full md:w-auto mt-4 md:mt-0">
                        <button type="button" @click="removeRule(rule.id)" class="text-red-500 hover:text-red-700 font-bold p-1">🗑️</button>
                    </div>
                </div>
            </template>
            
            <div x-show="watchList.length === 0" class="text-center text-gray-400 py-4">
                目前沒有規則，請點擊上方按鈕新增。
            </div>
        </div>
    </div>

    <!-- 日誌區 -->
    <div class="bg-gray-900 text-green-400 p-4 rounded-lg shadow log-box">
        <div class="font-bold mb-2 text-white border-b border-gray-700 pb-1">📺 系統日誌 (Real-time Logs)</div>
        <template x-for="log in status.logs">
            <div class="text-sm" x-text="log"></div>
        </template>
    </div>
    
    <!-- 客製化錯誤提示 Modal (取代 alert()) -->
    <div x-show="errorMessage" x-cloak class="fixed inset-0 z-50 overflow-y-auto bg-gray-600 bg-opacity-50">
        <div @click.away="errorMessage = ''" class="relative top-20 mx-auto p-5 border w-96 shadow-lg rounded-xl bg-white transition duration-300 transform scale-100">
            <div class="mt-3 text-center">
                <div class="mx-auto flex items-center justify-center h-12 w-12 rounded-full bg-red-100">
                    <svg class="h-6 w-6 text-red-600" fill="none" stroke="currentColor" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.3 16c-.77 1.333.192 3 1.732 3z"></path></svg>
                </div>
                <h3 class="text-lg leading-6 font-medium text-red-600 mt-2">設定錯誤</h3>
                <div class="mt-2 px-7 py-3">
                    <p class="text-sm text-gray-500" x-text="errorMessage"></p>
                </div>
                <div class="items-center px-4 py-3">
                    <button @click="errorMessage = ''" class="px-4 py-2 bg-red-500 text-white text-base font-medium rounded-lg w-full shadow-sm hover:bg-red-700 focus:outline-none focus:ring-2 focus:ring-red-500 transition duration-150">
                        確認
                    </button>
                </div>
            </div>
        </div>
    </div>
</div>

<script>
    function appData() {
        return {
            status: { is_running: false, last_check: '-', logs: [] },
            // 基本設定
            config: {
                telegram_token: '',
                telegram_chat_id: '',
                check_interval: 300
            },
            // 獨立的監控清單
            watchList: [],
            // 錯誤訊息狀態
            errorMessage: '', 

            init() {
                // 修正 1: 確保 init() 邏輯被自動呼叫
                console.log("Alpine.js App 初始化：開始載入配置與狀態輪詢...");
                this.loadConfig().then(() => {
                    this.pollStatus();
                });
            },

            async loadConfig() {
                try {
                    const res = await fetch('/api/config');
                    const data = await res.json();
                    
                    // 分離設定與清單
                    this.config.telegram_token = data.telegram_token || '';
                    this.config.telegram_chat_id = data.telegram_chat_id || '';
                    this.config.check_interval = data.check_interval || 300;
                    
                    // 處理清單並加上唯一 ID
                    if (Array.isArray(data.watch_list)) {
                        this.watchList = data.watch_list.map(item => ({
                            ...item,
                            // 確保 ID 是唯一的且不會重複
                            id: Date.now() + Math.random() 
                        }));
                    } else {
                        this.watchList = [];
                    }
                } catch(e) {
                    console.error("載入配置失敗: 請檢查 Flask /api/config 路由是否已啟動。", e);
                }
            },

            addRule() {
                const newRule = {
                    id: Date.now() + Math.random(), // 確保唯一 ID
                    board: '',
                    keywords: '',
                    authors: ''
                };
                
                console.log("嘗試新增規則。WatchList 數量 (前):", this.watchList.length);
                
                // 使用解構賦值替換整個陣列參考，強制 Alpine.js 觸發更新
                this.watchList = [...this.watchList, newRule];

                console.log("新增規則成功。WatchList 數量 (後):", this.watchList.length);
            },

            removeRule(id) {
                // 根據 ID 刪除，並替換陣列參考
                this.watchList = this.watchList.filter(item => item.id !== id);
            },

            async startBot() {
                // 檢查 Telegram 設定
                if(!this.config.telegram_token || !this.config.telegram_chat_id) {
                    this.errorMessage = '請先填寫 Telegram Token 和 Chat ID 才能啟動監控服務！';
                    return;
                }
                
                // 組合資料回傳給後端
                const payload = {
                    ...this.config,
                    // 移除前端用的 ID
                    watch_list: this.watchList.map(({id, ...rest}) => rest) 
                };

                const res = await fetch('/api/start', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(payload)
                });
                const data = await res.json();
                if(data.success) {
                    this.status.is_running = true;
                } else {
                    this.errorMessage = data.message || '啟動監控失敗，請查看後端日誌。';
                }
            },

            async stopBot() {
                const res = await fetch('/api/stop', { method: 'POST' });
                const data = await res.json();
                if(data.success) {
                    this.status.is_running = false;
                } else {
                    this.errorMessage = data.message || '停止監控失敗，請查看後端日誌。';
                }
            },

            async pollStatus() {
                setInterval(async () => {
                    try {
                        const res = await fetch('/api/status');
                        const data = await res.json();
                        this.status = data;
                    } catch(e) {
                        console.error("狀態輪詢失敗: 請檢查 Flask /api/status 路由是否已啟動。", e);
                        // 如果連線失敗，假設服務已停止
                        this.status.is_running = false; 
                    }
                }, 2000);
            }
        }
    }
</script>
</body>
</html>
"""
# ...existing code...
if __name__ == '__main__':
    print("PTT 監控 Web 控制台啟動中：請在瀏覽器開啟 http://127.0.0.1:5000")
    # 若需要公開網路可改 host='0.0.0.0'
    app.run(host='127.0.0.1', port=5000, debug=False)