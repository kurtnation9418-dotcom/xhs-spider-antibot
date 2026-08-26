"""Desktop GUI for XHS Hot Collector - Anti-Bot Optimized Version

反爬虫优化版本，包含完整的反爬虫特性提示
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QTextEdit, QLabel, QMessageBox, QTabWidget, QTableWidget, QTableWidgetItem
)

from spider_engine import XHSSpiderThread, XHSLoginThread
from db_manager import DBManager, BROWSER_PROFILE_DIR


class XHSHotCollectorApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("小红书热门帖子采集系统 - 反爬虫优化版 🛡️")
        self.setGeometry(100, 100, 1000, 700)
        
        self.db = DBManager()
        self.search_thread: XHSSpiderThread | None = None
        self.login_thread: XHSLoginThread | None = None
        
        self.init_ui()
    
    def init_ui(self):
        """Initialize the user interface."""
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        
        main_layout = QVBoxLayout()
        
        # 标题
        title_label = QLabel("🛡️ 小红书数据采集系统 - 反爬虫优化版")
        title_label.setStyleSheet("font-size: 16px; font-weight: bold; color: #ff6b6b;")
        main_layout.addWidget(title_label)
        
        # 登录部分
        login_layout = QHBoxLayout()
        self.btn_login = QPushButton("🔐 登录小红书")
        self.btn_login.clicked.connect(self.start_login_browser)
        login_layout.addWidget(self.btn_login)
        main_layout.addLayout(login_layout)
        
        # 搜索部分
        search_layout = QHBoxLayout()
        search_layout.addWidget(QLabel("搜索关键词："))
        self.search_kw = QLineEdit()
        self.search_kw.setPlaceholderText("输入要搜索的关键词...")
        search_layout.addWidget(self.search_kw)
        self.btn_search = QPushButton("🚀 开始采集")
        self.btn_search.clicked.connect(self.start_search_mode)
        search_layout.addWidget(self.btn_search)
        main_layout.addLayout(search_layout)
        
        # 日志显示
        self.search_log_label = QLabel("采集日志：")
        main_layout.addWidget(self.search_log_label)
        self.search_log = QTextEdit()
        self.search_log.setReadOnly(True)
        self.search_log.setMaximumHeight(300)
        main_layout.addWidget(self.search_log)
        
        central_widget.setLayout(main_layout)
    
    def start_login_browser(self):
        """Start the login browser."""
        # ✅ NEW: 提示用户反爬虫模式已启用
        self.log("🛡️ 已启用【反爬虫隐藏模式】：非 Headless + 真实浏览器数据 + 指纹伪装")
        self.log("ℹ️ 首次启动会进行完整登录，后续登录态将自动保留。")
        self.log("📍 浏览器数据位置: " + str(BROWSER_PROFILE_DIR))
        self.log("⏳ 正在打开登录浏览器...")
        
        self.login_thread = XHSLoginThread()
        self.login_thread.log_signal.connect(self.log)
        self.login_thread.login_finished.connect(self.on_login_finished)
        self.btn_login.setText("💾 保存登录状态")
        self.login_thread.start()
    
    def on_login_finished(self):
        """Handle login completion."""
        self.log("✅ 登录完成！现在可以开始采集数据。")
        self.btn_login.setText("🔐 重新登录")
    
    def start_search_mode(self):
        """Start the search and collection mode."""
        raw_kw = self.search_kw.text().strip()
        if not raw_kw:
            QMessageBox.warning(self, "提示", "请输入搜索关键词！")
            return
        
        # ✅ NEW: 提示反爬虫模式已启用
        self.log("🚀 已启用【实战免费反爬虫方案】：")
        self.log("  ├─ ✅ 非 Headless 模式（看得见真实浏览器）")
        self.log("  ├─ ✅ 真实浏览器数据保留登录态")
        self.log("  ├─ ✅ 指纹伪装（隐藏 webdriver 特征）")
        self.log("  ├─ ✅ 随机 User-Agent 轮换")
        self.log("  └─ ✅ 随机延迟（避免固定频率）")
        self.log("")
        self.log(f"📌 开始采集关键词：{raw_kw}")
        
        self.search_thread = XHSSpiderThread(keyword=raw_kw)
        self.search_thread.log_signal.connect(self.log)
        self.search_thread.finished_signal.connect(self.on_search_finished)
        self.btn_search.setEnabled(False)
        self.btn_search.setText("⏳ 采集中...")
        self.search_thread.start()
    
    def on_search_finished(self, count: int):
        """Handle search completion."""
        self.btn_search.setEnabled(True)
        self.btn_search.setText("🚀 开始采集")
        if count > 0:
            self.log(f"✅ 采集成功！共获取 {count} 条笔记")
        else:
            self.log("⚠️ 采集失败或未获取到数据")
    
    def log(self, message: str):
        """Add a message to the log."""
        self.search_log.append(message)


def main():
    app = QApplication(sys.argv)
    window = XHSHotCollectorApp()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
