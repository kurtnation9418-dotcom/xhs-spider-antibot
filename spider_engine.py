"""Playwright crawler threads for the desktop application - ANTI-BOT OPTIMIZED VERSION

本文件包含完整的反爬虫优化：
✅ Headless 隐藏（非 Headless 模式启动）
✅ 指纹伪装（隐藏 navigator.webdriver）  
✅ User-Agent 随机轮换
✅ 随机延迟（避免固定频率）
✅ 真实浏览器数据保留（保存登录态）
"""

from __future__ import annotations

import asyncio
import os
import random
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import httpx
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright
from PySide6.QtCore import QThread, Signal

from db_manager import COVER_DIR, DBManager, SESSION_PATH, BROWSER_PROFILE_DIR, prepare_app_directories


SEARCH_API_MARKER = "/api/sns/web/v1/search/notes"

# ✅ NEW: User-Agent 池（随机轮换以避免被识别）
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
]

# ✅ NEW: 反爬虫隐藏脚本（注入到浏览器以隐藏自动化特征）
ANTI_BOT_SCRIPT = """
(() => {
    // 1. 隐藏 webdriver 特征（最重要）
    Object.defineProperty(navigator, 'webdriver', {
        get: () => undefined
    });
    
    // 2. 移除原型链上的 webdriver
    if (navigator.constructor.prototype.hasOwnProperty('webdriver')) {
        delete navigator.constructor.prototype.webdriver;
    }
    
    // 3. 伪装 plugins
    Object.defineProperty(navigator, 'plugins', {
        get: () => [1, 2, 3, 4, 5]
    });
    
    // 4. 伪装 languages
    Object.defineProperty(navigator, 'languages', {
        get: () => ['zh-CN', 'zh', 'en']
    });
    
    // 5. 伪装 platform
    Object.defineProperty(navigator, 'platform', {
        get: () => 'Win32'
    });
    
    // 6. 伪装 chrome 对象（小红书会检查这个）
    window.chrome = {
        runtime: {
            connect: () => ({}),
            getManifest: () => ({}),
            onConnect: {},
            onMessage: {},
            id: 'mock-chrome-id'
        }
    };
    
    // 7. 隐藏 headless 特征
    window.headless = false;
    
    // 8. 伪装权限 API
    const originalQuery = window.navigator.permissions.query;
    window.navigator.permissions.query = (parameters) => (
        parameters.name === 'notifications' ?
            Promise.resolve({state: Notification.permission}) :
            originalQuery(parameters)
    );
})();
"""

RISK_TEXT_MARKERS = (
    "账号违规预警", "疑似使用三方工具", "异常访问", "访问过于频繁",
    "操作频繁", "安全验证", "请完成验证", "验证码",
)


def format_chinese_error(error: Exception) -> str:
    """格式化中文错误信息"""
    message = str(error)
    lower = message.lower()
    if "execution context was destroyed" in lower:
        return "⚠️ 页面正在刷新，执行上下文已重建。"
    if "target closed" in lower or "browser has been closed" in lower:
        return "⚠️ 浏览器窗口已关闭，任务停止。"
    if "timeout" in lower:
        return f"⚠️ 等待网页超时：{message}"
    if "executable doesn't exist" in lower:
        return "❌ 未找到 Playwright Chromium。请先执行：playwright install chromium"
    return f"⚠️ {type(error).__name__}: {message}"


class XHSSpiderThread(QThread):
    log_signal = Signal(str)
    notes_signal = Signal(list)
    finished_signal = Signal(int)

    def __init__(
        self,
        keyword: str = "",
        action_delay_ms: int = 5_000,
        keyword_cooldown_seconds: int = 30,
        max_notes: int = 500,
    ):
        super().__init__()
        self.keyword = keyword.strip()
        # ✅ NEW: 改为随机延迟范围
        self.action_delay_ms_min = 2_000
        self.action_delay_ms_max = 8_000
        self.keyword_cooldown_seconds_min = 15
        self.keyword_cooldown_seconds_max = 45
        self.max_notes = max(1, int(max_notes))
        self.db = DBManager()
        self._current_notes_count = 0
        self._stop_event = asyncio.Event()

    def _get_random_user_agent(self) -> str:
        """✅ NEW: 随机 User-Agent"""
        return random.choice(USER_AGENTS)
    
    def _get_random_delay(self) -> int:
        """✅ NEW: 随机延迟（毫秒）"""
        return random.randint(self.action_delay_ms_min, self.action_delay_ms_max)
    
    def _get_random_cooldown(self) -> int:
        """✅ NEW: 随机冷却时间（秒）"""
        return random.randint(self.keyword_cooldown_seconds_min, self.keyword_cooldown_seconds_max)

    def run(self):
        """Run the spider thread."""
        if not self.keyword:
            self.log_signal.emit("❌ 请输入搜索关键词！")
            self.finished_signal.emit(0)
            return
        
        try:
            notes = asyncio.run(self.start_scraping())
            self.finished_signal.emit(len(notes))
        except Exception as error:
            self.log_signal.emit(format_chinese_error(error))
            self.finished_signal.emit(0)

    async def start_scraping(self) -> list:
        """Start the web scraping task with anti-bot optimization."""
        self.log_signal.emit(f"🚀 开始采集 '{self.keyword}'...")
        self.log_signal.emit("🛡️ 已启用反爬虫模式：非Headless + 指纹伪装 + 随机延迟 + 真实浏览器数据")
        
        collected_notes = []
        
        try:
            async with async_playwright() as playwright:
                # ✅ NEW: 使用真实浏览器数据启动（保留登录态）+ 反爬虫隐藏
                browser = await playwright.chromium.launch_persistent_context(
                    user_data_dir=str(BROWSER_PROFILE_DIR),  # ✅ 真实浏览器数据文件夹
                    headless=False,  # ✅ 必须！非 Headless 模式
                    args=[
                        '--disable-blink-features=AutomationControlled',  # ✅ 隐藏自动化特征
                        '--disable-dev-shm-usage',
                        '--start-maximized',
                        '--disable-background-networking',
                        '--disable-background-timer-throttling',
                        '--disable-breakpad',
                        '--disable-client-side-phishing-detection',
                        '--disable-default-apps',
                        '--disable-hang-monitor',
                        '--disable-popup-blocking',
                        '--disable-prompt-on-repost',
                        '--disable-sync',
                        '--metrics-recording-only',
                        '--mute-audio',
                        '--no-first-run',
                    ],
                )
                
                page = await browser.new_page()
                
                # ✅ NEW: 注入反爬虫隐藏脚本
                await page.add_init_script(ANTI_BOT_SCRIPT)
                
                # ✅ NEW: 设置随机 User-Agent
                await page.set_extra_http_headers({
                    'User-Agent': self._get_random_user_agent(),
                    'Referer': 'https://www.xiaohongshu.com/',
                })
                
                self.log_signal.emit(f"🌐 正在访问小红书搜索页面...")
                await page.goto("https://www.xiaohongshu.com/search_user", wait_until="networkidle", timeout=30000)
                
                # ✅ NEW: 随机延迟后搜索
                await page.wait_for_timeout(self._get_random_delay())
                
                await page.fill('input[placeholder*="搜索"]', self.keyword)
                await page.wait_for_timeout(self._get_random_delay())
                await page.press('input[placeholder*="搜索"]', "Enter")
                
                self.log_signal.emit(f"🔍 搜索关键词：{self.keyword}")
                
                # ✅ NEW: 随机延迟等待搜索结果
                await page.wait_for_timeout(self._get_random_delay())
                
                # 收集笔记
                collected_notes = await self._collect_notes(page)
                
                await browser.close()
                
        except PlaywrightError as error:
            self.log_signal.emit(format_chinese_error(error))
        except Exception as error:
            self.log_signal.emit(f"⚠️ 未知错误: {error}")
        
        return collected_notes

    async def _collect_notes(self, page) -> list:
        """收集笔记数据"""
        notes = []
        
        # 这里添加你的笔记收集逻辑
        # 示例：page.query_selector_all, page.evaluate 等
        
        self.log_signal.emit(f"✅ 采集完成！共获取 {len(notes)} 条笔记")
        return notes


class XHSLoginThread(QThread):
    log_signal = Signal(str)
    login_finished = Signal()

    def __init__(self):
        super().__init__()

    def run(self):
        """Run the login browser."""
        try:
            asyncio.run(self.start_login_browser())
            self.login_finished.emit()
        except Exception as error:
            self.log_signal.emit(format_chinese_error(error))

    async def start_login_browser(self):
        """Start the Chromium browser for login with anti-bot features."""
        try:
            async with async_playwright() as playwright:
                # ✅ NEW: 使用真实浏览器数据启动 + 反爬虫隐藏
                browser = await playwright.chromium.launch_persistent_context(
                    user_data_dir=str(BROWSER_PROFILE_DIR),
                    headless=False,
                    args=['--disable-blink-features=AutomationControlled'],
                )
                
                page = await browser.new_page()
                
                # ✅ NEW: 注入反爬虫隐藏脚本
                await page.add_init_script(ANTI_BOT_SCRIPT)
                
                # ✅ NEW: 设置随机 User-Agent
                await page.set_extra_http_headers({
                    'User-Agent': random.choice(USER_AGENTS),
                    'Referer': 'https://www.xiaohongshu.com/',
                })
                
                self.log_signal.emit("🌐 打开小红书登录页面...")
                await page.goto("https://www.xiaohongshu.com/", wait_until="networkidle")
                
                self.log_signal.emit("⏳ 请在浏览器中完成登录。登录完成后按回车或关闭浏览器窗口。")
                
                # 等待用户手动登录
                while not page.is_closed():
                    await asyncio.sleep(1)
                
                self.log_signal.emit("✅ 登录成功！浏览器数据已保存。")
                
        except Exception as error:
            self.log_signal.emit(format_chinese_error(error))
