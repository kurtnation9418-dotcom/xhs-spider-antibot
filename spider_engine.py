"""Playwright spider engine with anti-bot hardening."""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urlparse

import httpx
from playwright.async_api import BrowserContext, Error as PlaywrightError
from playwright.async_api import Locator, Page, TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright
from PySide6.QtCore import QThread, Signal

from db_manager import BROWSER_PROFILE_DIR, COVER_DIR, DBManager, SESSION_PATH, prepare_app_directories


prepare_app_directories()


USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Edg/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
]

ANTI_BOT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {
  get: () => undefined,
});

Object.defineProperty(navigator, 'plugins', {
  get: () => [
    { name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer' },
    { name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai' },
    { name: 'Native Client', filename: 'internal-nacl-plugin' },
  ],
});

Object.defineProperty(navigator, 'languages', {
  get: () => ['zh-CN', 'zh', 'en-US', 'en'],
});

window.chrome = window.chrome || {
  runtime: {},
  app: {
    isInstalled: false,
    InstallState: { DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed' },
    RunningState: { CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running' },
  },
};

const originalQuery = window.navigator.permissions && window.navigator.permissions.query;
if (originalQuery) {
  window.navigator.permissions.query = (parameters) => (
    parameters && parameters.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : originalQuery(parameters)
  );
}

Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
Object.defineProperty(navigator, 'platform', { get: () => '__PLATFORM__' });
Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });
"""

SEARCH_INPUT_SELECTORS = (
    'input[placeholder*="搜索"]',
    'input[placeholder*="search"]',
    'input[type="search"]',
    'input.search-input',
)

NOTE_LINK_SELECTORS = (
    'a[href*="/explore/"]',
    'a[href*="/discovery/item/"]',
)


def split_keywords(raw: str | Iterable[str]) -> list[str]:
    if isinstance(raw, str):
        parts = re.split(r"[\n,，;；]+", raw)
    else:
        parts = list(raw)
    return [str(part).strip() for part in parts if str(part).strip()]


def note_id_from_url(url: str) -> str:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    return parts[-1] if parts else ""


def xsec_token_from_url(url: str) -> str:
    return parse_qs(urlparse(url).query).get("xsec_token", [""])[0]


def text_to_int(text: str) -> int:
    value = str(text or "").strip().replace(",", "")
    if not value:
        return 0
    match = re.search(r"(\d+(?:\.\d+)?)", value)
    if not match:
        return 0
    number = float(match.group(1))
    if "亿" in value:
        number *= 100_000_000
    elif "万" in value:
        number *= 10_000
    return int(number)


class BaseBrowserThread(QThread):
    log_message = Signal(str)
    status_message = Signal(str)
    error_message = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._stop_requested = False
        self._current_user_agent = ""
        self._anti_bot_script = ""
        self._playwright = None
        self.action_delay_ms_min = 2_000
        self.action_delay_ms_max = 8_000
        self.keyword_cooldown_ms_min = 15_000
        self.keyword_cooldown_ms_max = 45_000

    def stop(self) -> None:
        self._stop_requested = True

    def _log(self, message: str) -> None:
        self.log_message.emit(message)

    def _status(self, message: str) -> None:
        self.status_message.emit(message)

    def _get_random_user_agent(self) -> str:
        self._current_user_agent = random.choice(USER_AGENTS)
        return self._current_user_agent

    def _platform_for_user_agent(self, user_agent: str) -> str:
        if "Mac OS X" in user_agent:
            return "MacIntel"
        if "Linux" in user_agent:
            return "Linux x86_64"
        return "Win32"

    def _build_anti_bot_script(self, user_agent: str) -> str:
        return ANTI_BOT_SCRIPT.replace("__PLATFORM__", self._platform_for_user_agent(user_agent))

    def _get_random_delay(self) -> int:
        return random.randint(self.action_delay_ms_min, self.action_delay_ms_max)

    def _get_random_cooldown(self) -> int:
        return random.randint(self.keyword_cooldown_ms_min, self.keyword_cooldown_ms_max)

    async def _launch_context(self) -> BrowserContext:
        playwright = await async_playwright().start()
        self._playwright = playwright
        user_agent = self._get_random_user_agent()
        self._anti_bot_script = self._build_anti_bot_script(user_agent)
        try:
            context = await playwright.chromium.launch_persistent_context(
                user_data_dir=str(BROWSER_PROFILE_DIR),
                headless=False,
                accept_downloads=True,
                user_agent=user_agent,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                viewport={"width": 1440, "height": 900},
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--start-maximized",
                ],
            )
        except Exception:
            await playwright.stop()
            self._playwright = None
            raise
        await context.add_init_script(self._anti_bot_script)
        context.set_default_timeout(30_000)
        return context

    async def _open_prepared_page(self, context: BrowserContext) -> Page:
        page = context.pages[0] if context.pages else await context.new_page()
        await page.add_init_script(self._anti_bot_script or self._build_anti_bot_script(self._current_user_agent or USER_AGENTS[0]))
        await page.set_extra_http_headers(
            {
                "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
                "Upgrade-Insecure-Requests": "1",
            }
        )
        page.set_default_timeout(30_000)
        return page

    async def _shutdown_context(self, context: BrowserContext | None) -> None:
        with contextlib.suppress(Exception):
            if context:
                await context.storage_state(path=str(SESSION_PATH))
        with contextlib.suppress(Exception):
            if context:
                await context.close()
        with contextlib.suppress(Exception):
            playwright = self._playwright
            if playwright:
                await playwright.stop()
                self._playwright = None


class LoginBrowserThread(BaseBrowserThread):
    completed = Signal(str)

    def __init__(self, start_url: str = "https://www.xiaohongshu.com/explore") -> None:
        super().__init__()
        self.start_url = start_url

    def run(self) -> None:
        try:
            asyncio.run(self._run_async())
        except Exception as exc:  # pragma: no cover - thread boundary
            self.error_message.emit(str(exc))

    async def _run_async(self) -> None:
        context: BrowserContext | None = None
        try:
            context = await self._launch_context()
            page = await self._open_prepared_page(context)
            self._status("登录浏览器已启动")
            self._log(f"当前随机 User-Agent: {self._current_user_agent}")
            await page.goto(self.start_url, wait_until="domcontentloaded")
            await page.wait_for_timeout(self._get_random_delay())
            self._log("请在打开的真实浏览器窗口中手动完成小红书登录，关闭窗口后会自动保存登录态。")
            while not self._stop_requested and context.pages:
                await asyncio.sleep(1)
            self.completed.emit("登录浏览器已关闭，浏览器数据已保存。")
        finally:
            await self._shutdown_context(context)


class XHSSpiderThread(BaseBrowserThread):
    note_saved = Signal(dict)
    completed = Signal(dict)

    def __init__(
        self,
        keywords: Iterable[str],
        max_notes_per_keyword: int = 10,
        action_delay_ms_min: int = 2_000,
        action_delay_ms_max: int = 8_000,
    ) -> None:
        super().__init__()
        self.keywords = split_keywords(keywords)
        self.max_notes_per_keyword = max(1, int(max_notes_per_keyword))
        self.db_manager = DBManager()
        self.action_delay_ms_min = max(500, int(action_delay_ms_min))
        self.action_delay_ms_max = max(self.action_delay_ms_min, int(action_delay_ms_max))

    def run(self) -> None:
        try:
            asyncio.run(self.start_scraping())
        except Exception as exc:  # pragma: no cover - thread boundary
            self.error_message.emit(str(exc))

    async def start_scraping(self) -> None:
        if not self.keywords:
            self.error_message.emit("请至少输入一个关键词。")
            return

        context: BrowserContext | None = None
        total_saved = 0
        try:
            self._status("正在启动反爬虫浏览器上下文")
            context = await self._launch_context()
            page = await self._open_prepared_page(context)
            self._log(f"当前随机 User-Agent: {self._current_user_agent}")
            await self._ensure_search_ready(page)
            for index, keyword in enumerate(self.keywords, start=1):
                if self._stop_requested:
                    break
                self._status(f"正在采集关键词：{keyword}")
                note_links = await self._search_keyword(page, keyword)
                if not note_links:
                    self._log(f"关键词“{keyword}”未获取到结果。")
                for note_link in note_links[: self.max_notes_per_keyword]:
                    if self._stop_requested:
                        break
                    note_data = await self._scrape_note_detail(context, keyword, note_link)
                    if not note_data:
                        continue
                    self.db_manager.save_note(note_data)
                    total_saved += 1
                    self.note_saved.emit(note_data)
                    self._log(f"已保存笔记：{note_data.get('title') or note_data['note_id']}")
                if index < len(self.keywords) and not self._stop_requested:
                    cooldown_ms = self._get_random_cooldown()
                    self._log(f"关键词“{keyword}”采集完成，随机冷却 {cooldown_ms / 1000:.1f} 秒。")
                    await page.wait_for_timeout(cooldown_ms)

            self.completed.emit(
                {
                    "keywords": len(self.keywords),
                    "saved_notes": total_saved,
                    "stopped": self._stop_requested,
                }
            )
        finally:
            await self._shutdown_context(context)

    async def _ensure_search_ready(self, page: Page) -> None:
        await page.goto("https://www.xiaohongshu.com/explore", wait_until="domcontentloaded")
        await page.wait_for_timeout(self._get_random_delay())
        locator = await self._find_search_input(page, timeout_ms=20_000)
        if locator is not None:
            return
        self._log("未立即检测到搜索框，如页面要求登录，请先完成登录。")
        await page.wait_for_timeout(self._get_random_delay())
        locator = await self._find_search_input(page, timeout_ms=45_000)
        if locator is None:
            raise RuntimeError("无法找到小红书搜索框，请先点击“登录小红书”完成手动登录。")

    async def _find_search_input(self, page: Page, timeout_ms: int) -> Locator | None:
        deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
        while asyncio.get_running_loop().time() < deadline and not self._stop_requested:
            for selector in SEARCH_INPUT_SELECTORS:
                locator = page.locator(selector).first
                try:
                    await locator.wait_for(state="visible", timeout=1_200)
                    return locator
                except PlaywrightTimeoutError:
                    continue
            await page.wait_for_timeout(500)
        return None

    async def _search_keyword(self, page: Page, keyword: str) -> list[str]:
        await page.goto("https://www.xiaohongshu.com/explore", wait_until="domcontentloaded")
        await page.wait_for_timeout(self._get_random_delay())
        search_input = await self._find_search_input(page, timeout_ms=20_000)
        if search_input is None:
            raise RuntimeError(f"关键词“{keyword}”搜索前无法找到输入框。")
        await search_input.click()
        await search_input.fill("")
        await page.wait_for_timeout(random.randint(300, 900))
        await search_input.fill(keyword)
        await page.wait_for_timeout(self._get_random_delay())
        await search_input.press("Enter")
        await page.wait_for_load_state("domcontentloaded")
        await page.wait_for_timeout(self._get_random_delay())
        await self._scroll_results(page)
        for selector in NOTE_LINK_SELECTORS:
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.wait_for_selector(selector, timeout=8_000)
                break
        note_links: list[str] = await page.evaluate(
            """
            ([selectors, limit]) => {
              const urls = [];
              const seen = new Set();
              for (const selector of selectors) {
                for (const anchor of document.querySelectorAll(selector)) {
                  const href = anchor.getAttribute('href') || '';
                  if (!href) continue;
                  const fullUrl = href.startsWith('http') ? href : new URL(href, location.origin).href;
                  if (seen.has(fullUrl)) continue;
                  seen.add(fullUrl);
                  urls.push(fullUrl);
                  if (urls.length >= limit) return urls;
                }
              }
              return urls;
            }
            """,
            [list(NOTE_LINK_SELECTORS), self.max_notes_per_keyword * 2],
        )
        self._log(f"关键词“{keyword}”提取到 {len(note_links)} 个候选笔记链接。")
        return note_links

    async def _scroll_results(self, page: Page) -> None:
        for _ in range(3):
            if self._stop_requested:
                return
            await page.evaluate("window.scrollBy({ top: window.innerHeight * 0.8, behavior: 'smooth' })")
            await page.wait_for_timeout(self._get_random_delay())

    async def _scrape_note_detail(self, context: BrowserContext, keyword: str, note_url: str) -> dict | None:
        page = await context.new_page()
        try:
            await page.add_init_script(self._anti_bot_script or self._build_anti_bot_script(self._current_user_agent or USER_AGENTS[0]))
            await page.goto(note_url, wait_until="domcontentloaded")
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.wait_for_load_state("networkidle", timeout=15_000)
            await page.wait_for_timeout(self._get_random_delay())
            note = await page.evaluate(
                """
                () => {
                  const pickText = (selectors) => {
                    for (const selector of selectors) {
                      const node = document.querySelector(selector);
                      const text = node && node.textContent ? node.textContent.trim() : '';
                      if (text) return text;
                    }
                    return '';
                  };
                  const pickMeta = (propertyName) => {
                    const node = document.querySelector(`meta[property="${propertyName}"], meta[name="${propertyName}"]`);
                    return node ? (node.getAttribute('content') || '').trim() : '';
                  };
                  const metricText = Array.from(document.querySelectorAll('button, span'))
                    .map((node) => (node.textContent || '').replace(/\\s+/g, ' ').trim())
                    .filter(Boolean);
                  const avatar = document.querySelector('img[src*="avatar"], img[class*="avatar"], img[alt*="头像"]');
                  return {
                    title: pickText(['h1', '[data-e2e="note-title"]']) || pickMeta('og:title'),
                    content: pickText(['#detail-desc', '.note-content', '[data-e2e="note-desc"]']) || pickMeta('description'),
                    author: pickText(['[class*="author"]', '.user-name', '[data-e2e="author-name"]']),
                    author_avatar: avatar ? (avatar.getAttribute('src') || '') : '',
                    cover_url: pickMeta('og:image'),
                    metrics: metricText,
                  };
                }
                """
            )
            note_id = note_id_from_url(note_url)
            if not note_id:
                return None
            local_cover_path = await self._download_cover(note.get("cover_url", ""), note_id)
            metrics = note.get("metrics", [])
            return {
                "note_id": note_id,
                "keyword": keyword,
                "title": note.get("title", ""),
                "content": note.get("content", ""),
                "author": note.get("author", ""),
                "author_avatar": note.get("author_avatar", ""),
                "cover_url": note.get("cover_url", ""),
                "local_cover_path": local_cover_path,
                "liked_count": self._metric_value(metrics, ("赞", "喜欢")),
                "collected_count": self._metric_value(metrics, ("收藏",)),
                "comment_count": self._metric_value(metrics, ("评论",)),
                "share_count": self._metric_value(metrics, ("分享",)),
                "xsec_token": xsec_token_from_url(note_url),
                "note_url": note_url,
                "interaction_complete": True,
            }
        except PlaywrightError as exc:
            self._log(f"抓取笔记失败：{note_url} ({exc})")
            return None
        finally:
            with contextlib.suppress(Exception):
                await page.close()

    def _metric_value(self, metric_lines: list[str], labels: tuple[str, ...]) -> int:
        for line in metric_lines:
            if any(label in line for label in labels):
                return text_to_int(line)
        return 0

    async def _download_cover(self, cover_url: str, note_id: str) -> str:
        if not cover_url:
            return ""
        parsed = urlparse(cover_url)
        suffix = Path(parsed.path).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            suffix = ".jpg"
        target_path = COVER_DIR / f"{note_id}{suffix}"
        headers = {"User-Agent": self._current_user_agent or self._get_random_user_agent()}
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=20) as client:
                response = await client.get(cover_url, headers=headers)
                response.raise_for_status()
                target_path.write_bytes(response.content)
            return str(target_path)
        except (httpx.HTTPError, OSError) as exc:
            self._log(f"封面下载失败：{note_id} ({exc})")
            return ""
