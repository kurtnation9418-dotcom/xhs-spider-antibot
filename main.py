"""PySide6 UI for the anti-bot Xiaohongshu spider."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from db_manager import BROWSER_PROFILE_DIR, DATA_DIR, DB_PATH
from spider_engine import LoginBrowserThread, XHSSpiderThread, split_keywords


ANTI_BOT_FEATURES = "非Headless、真实浏览器数据、指纹伪装、随机UA、随机延迟"


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.login_thread: LoginBrowserThread | None = None
        self.spider_thread: XHSSpiderThread | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        self.setWindowTitle("小红书热门帖子采集系统 - 反爬虫优化版")
        self.resize(980, 720)

        central_widget = QWidget(self)
        root_layout = QVBoxLayout(central_widget)
        root_layout.setSpacing(16)

        banner = QLabel(
            "当前版本已启用完整反爬虫优化：非 Headless 真实浏览器、浏览器指纹伪装、随机 User-Agent、随机延迟与浏览器数据持久化。"
        )
        banner.setWordWrap(True)
        banner.setStyleSheet("padding: 12px; background: #edf7ed; border: 1px solid #c8e6c9; border-radius: 6px;")
        root_layout.addWidget(banner)

        root_layout.addWidget(self._build_config_group())
        root_layout.addWidget(self._build_log_group(), stretch=1)

        self.setCentralWidget(central_widget)
        self.statusBar().showMessage("就绪")

    def _build_config_group(self) -> QGroupBox:
        group = QGroupBox("采集配置")
        layout = QGridLayout(group)

        feature_label = QLabel(f"已启用的反爬虫特性：{ANTI_BOT_FEATURES}")
        feature_label.setWordWrap(True)

        data_label = QLabel(
            f"浏览器数据目录：{BROWSER_PROFILE_DIR}\n数据库文件：{DB_PATH}\n应用数据目录：{DATA_DIR}"
        )
        data_label.setWordWrap(True)
        data_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        keyword_label = QLabel("关键词（每行一个，或用逗号分隔）")
        self.keyword_edit = QPlainTextEdit()
        self.keyword_edit.setPlaceholderText("示例：\n护肤\n穿搭\n露营")

        limit_label = QLabel("每个关键词最多采集笔记数")
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 100)
        self.limit_spin.setValue(10)

        button_row = QHBoxLayout()
        self.login_button = QPushButton("🔐 登录小红书")
        self.search_button = QPushButton("🚀 开始采集")
        self.stop_button = QPushButton("⏹ 停止任务")
        self.stop_button.setEnabled(False)
        button_row.addWidget(self.login_button)
        button_row.addWidget(self.search_button)
        button_row.addWidget(self.stop_button)
        button_row.addStretch(1)

        self.login_button.clicked.connect(self.start_login_browser)
        self.search_button.clicked.connect(self.start_search_mode)
        self.stop_button.clicked.connect(self.stop_current_task)

        layout.addWidget(feature_label, 0, 0, 1, 2)
        layout.addWidget(data_label, 1, 0, 1, 2)
        layout.addWidget(keyword_label, 2, 0, 1, 2)
        layout.addWidget(self.keyword_edit, 3, 0, 1, 2)
        layout.addWidget(limit_label, 4, 0)
        layout.addWidget(self.limit_spin, 4, 1)
        layout.addLayout(button_row, 5, 0, 1, 2)
        return group

    def _build_log_group(self) -> QGroupBox:
        group = QGroupBox("运行日志")
        layout = QVBoxLayout(group)
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        layout.addWidget(self.log_edit)
        return group

    def append_log(self, message: str) -> None:
        self.log_edit.appendPlainText(message)
        self.statusBar().showMessage(message, 5_000)

    def start_login_browser(self) -> None:
        if self._has_running_thread():
            QMessageBox.information(self, "任务进行中", "请先停止当前任务，再启动登录浏览器。")
            return

        self.append_log("启动登录浏览器：已启用反爬虫特性 -> 非Headless、真实浏览器数据、指纹伪装、随机UA、随机延迟。")
        self.append_log(f"登录完成后浏览器数据会保存在：{BROWSER_PROFILE_DIR}")

        self.login_thread = LoginBrowserThread()
        self.login_thread.log_message.connect(self.append_log)
        self.login_thread.status_message.connect(self.statusBar().showMessage)
        self.login_thread.error_message.connect(self._handle_error)
        self.login_thread.completed.connect(self._login_finished)
        self.login_thread.finished.connect(self._thread_finished)
        self._set_busy(True)
        self.login_thread.start()

    def start_search_mode(self) -> None:
        if self._has_running_thread():
            QMessageBox.information(self, "任务进行中", "请先等待当前任务完成，或先停止当前任务。")
            return

        keywords = split_keywords(self.keyword_edit.toPlainText())
        if not keywords:
            QMessageBox.warning(self, "缺少关键词", "请输入至少一个搜索关键词。")
            return

        self.append_log("启动搜索采集：已启用反爬虫特性 -> 非Headless、真实浏览器数据、指纹伪装、随机UA、随机延迟。")
        self.append_log("搜索过程中会自动使用真实浏览器环境并保存登录态。")

        self.spider_thread = XHSSpiderThread(
            keywords=keywords,
            max_notes_per_keyword=self.limit_spin.value(),
        )
        self.spider_thread.log_message.connect(self.append_log)
        self.spider_thread.status_message.connect(self.statusBar().showMessage)
        self.spider_thread.error_message.connect(self._handle_error)
        self.spider_thread.note_saved.connect(self._note_saved)
        self.spider_thread.completed.connect(self._scrape_finished)
        self.spider_thread.finished.connect(self._thread_finished)
        self._set_busy(True)
        self.spider_thread.start()

    def stop_current_task(self) -> None:
        if self.login_thread and self.login_thread.isRunning():
            self.login_thread.stop()
            self.append_log("已请求停止登录浏览器，请关闭已打开的浏览器窗口。")
        if self.spider_thread and self.spider_thread.isRunning():
            self.spider_thread.stop()
            self.append_log("已请求停止采集任务，当前步骤完成后会退出。")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.stop_current_task()
        event.accept()

    def _set_busy(self, busy: bool) -> None:
        self.login_button.setEnabled(not busy)
        self.search_button.setEnabled(not busy)
        self.stop_button.setEnabled(busy)

    def _has_running_thread(self) -> bool:
        return bool(
            (self.login_thread and self.login_thread.isRunning())
            or (self.spider_thread and self.spider_thread.isRunning())
        )

    def _login_finished(self, message: str) -> None:
        self.append_log(message)
        QMessageBox.information(self, "登录完成", message)

    def _note_saved(self, note: dict) -> None:
        self.append_log(
            f"已保存：{note.get('title') or note.get('note_id', '未知笔记')} | 作者：{note.get('author', '未知作者')}"
        )

    def _scrape_finished(self, summary: dict) -> None:
        message = (
            f"采集完成：关键词 {summary.get('keywords', 0)} 个，"
            f"保存笔记 {summary.get('saved_notes', 0)} 条。"
        )
        if summary.get("stopped"):
            message = f"{message}（任务已手动停止）"
        self.append_log(message)
        QMessageBox.information(self, "采集完成", message)

    def _thread_finished(self) -> None:
        if not self._has_running_thread():
            self._set_busy(False)
            self.statusBar().showMessage("就绪")

    def _handle_error(self, message: str) -> None:
        self.append_log(f"错误：{message}")
        QMessageBox.critical(self, "运行失败", message)


def main() -> int:
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
