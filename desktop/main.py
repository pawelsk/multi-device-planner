"""PySide6 frameless always-on-top desktop widget — Task Organizer v3.0."""

from __future__ import annotations

import copy
import ctypes
import os
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QPainter, QPalette, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyledItemDelegate,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .models import (
    DEFAULT_REMIND_HOURS,
    DEFAULT_TIMEZONE,
    WISH_FLAGS,
    empty_state,
    ensure_recurring_series,
    extract_wish_flags_from_text,
    format_month_label,
    format_recurrence_label,
    format_wish_share_text,
    handle_recurring_toggle_done,
    iso_to_local_date,
    make_dev_note,
    make_task,
    make_wish_item,
    matches_wish_filter,
    merge_states,
    normalize_deadline,
    normalize_recurrence,
    normalize_remind_hours,
    normalize_wish_flags,
    partition_wishes,
    today_in_tz,
    utc_now_iso,
)
from .parser import (
    capitalize_first,
    format_deadline_badge,
    insert_task_respecting_order,
    is_task_visible_active,
    move_task_relative,
    parse_command,
    parse_deadline_token,
    partition_tasks,
    swap_tasks,
)
from .sync import (
    DEFAULT_REPO,
    AppConfig,
    ReleaseUpdater,
    build_clean_subprocess_env,
    get_app_dir,
    load_config,
    save_config,
)
from .sync_worker import GistSyncWorker
from .version import __version__

BADGE_WIDTH = 52
MUTEX_NAME = "Local\\TaskOrganizerPySide6Mutex"
STARTUP_LINK_NAME = "TaskOrganizer.lnk"
ISSUE_RECONCILE_INTERVAL_SEC = 600

# Keep colors synchronized with handoff v2.2 & web PWA.
BG_MAIN = "#16191e"
BG_PANEL = "#1b2028"
BORDER_SUBTLE = "#2d333b"
TEXT_PRIMARY = "#e6edf3"
TEXT_MUTED = "#8b949e"
EPAM_ACCENT = "#58a6ff"
EPAM_TEXT = "#79c0ff"
PRIV_ACCENT = "#a371f7"
PRIV_TEXT = "#c4b5fd"
DEV_ACCENT = "#3fb950"
WISH_ACCENT = "#e3b341"
WISH_FLAG_COLORS = {
    "P": "#58a6ff",
    "M": "#f472b6",
    "S": "#3fb950",
    "G": "#e3b341",
}
FIRST_EPAM_BORDER = "#f59e0b"
FIRST_EPAM_BG = "#231d15"
FIRST_PRIV_BORDER = "#d97706"
FIRST_PRIV_BG = "#201c16"
BADGE_OVERDUE = "#f85149"
BADGE_TODAY = "#fb923c"
BADGE_TOMORROW = "#e3b341"
DONE_COLOR = "#466d53"

_SINGLE_INSTANCE_HANDLE = None


def _acquire_single_instance_mutex() -> bool:
    global _SINGLE_INSTANCE_HANDLE
    if os.name != "nt":
        return True
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return True
    _SINGLE_INSTANCE_HANDLE = handle
    ERROR_ALREADY_EXISTS = 183
    return kernel32.GetLastError() != ERROR_ALREADY_EXISTS


def _set_win_topmost(hwnd: int, topmost: bool) -> None:
    if os.name != "nt" or not hwnd:
        return
    HWND_TOPMOST = ctypes.c_void_p(-1 if topmost else -2)
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_NOACTIVATE = 0x0010
    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = ctypes.c_bool
    user32.SetWindowPos(
        ctypes.c_void_p(hwnd),
        HWND_TOPMOST,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )


def _enforce_win_topmost(hwnd: int) -> None:
    _set_win_topmost(hwnd, True)


def _compute_beside_pos(
    main_rect: QRect,
    dlg_size: QSize,
    avail: QRect,
    gap: int = 12,
) -> QPoint:
    """Place a dialog beside the main window (prefer left, then right, then below/above) without overlap."""
    dw = max(1, dlg_size.width())
    dh = max(1, dlg_size.height())
    # Left of main window (ideal when widget docks to right edge)
    left_x = main_rect.left() - gap - dw
    if left_x >= avail.left():
        y = max(avail.top(), min(main_rect.top(), avail.bottom() - dh + 1))
        return QPoint(left_x, y)
    # Right of main window
    right_x = main_rect.right() + 1 + gap
    if right_x + dw - 1 <= avail.right():
        y = max(avail.top(), min(main_rect.top(), avail.bottom() - dh + 1))
        return QPoint(right_x, y)
    # Below main window
    below_y = main_rect.bottom() + 1 + gap
    if below_y + dh - 1 <= avail.bottom():
        x = max(avail.left(), min(main_rect.left(), avail.right() - dw + 1))
        return QPoint(x, below_y)
    # Above main window
    above_y = main_rect.top() - gap - dh
    if above_y >= avail.top():
        x = max(avail.left(), min(main_rect.left(), avail.right() - dw + 1))
        return QPoint(x, above_y)
    # Fallback: clamped inside available area
    x = max(avail.left(), min(main_rect.left(), avail.right() - dw + 1))
    y = max(avail.top(), min(main_rect.top(), avail.bottom() - dh + 1))
    return QPoint(x, y)


def _startup_link_path() -> Path | None:
    if os.name != "nt":
        return None
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_LINK_NAME


def _is_autostart_enabled() -> bool:
    lnk = _startup_link_path()
    return bool(lnk and lnk.exists())


def _set_autostart(enabled: bool) -> tuple[bool, str]:
    lnk = _startup_link_path()
    if lnk is None:
        return False, "Autostart jest dostępny wyłącznie na Windows."
    if not enabled:
        try:
            if lnk.exists():
                lnk.unlink()
            return True, "Wyłączono autostart."
        except OSError as exc:
            return False, str(exc)

    target = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent / "run_desktop.py"
    workdir = get_app_dir()
    args = "" if getattr(sys, "frozen", False) else f'"{target}"'
    exe = str(target) if getattr(sys, "frozen", False) else sys.executable

    ps_lnk = str(lnk).replace("'", "''")
    ps_exe = exe.replace("'", "''")
    ps_args = args.replace("'", "''")
    ps_wd = str(workdir).replace("'", "''")
    ps_script = (
        "$WshShell = New-Object -ComObject WScript.Shell; "
        f"$Shortcut = $WshShell.CreateShortcut('{ps_lnk}'); "
        f"$Shortcut.TargetPath = '{ps_exe}'; "
        f"$Shortcut.Arguments = '{ps_args}'; "
        f"$Shortcut.WorkingDirectory = '{ps_wd}'; "
        "$Shortcut.Save()"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            check=True,
            capture_output=True,
        )
        return True, "Dodano skrót w shell:startup."
    except Exception as exc:
        return False, str(exc)


def _make_tray_icon() -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(BG_MAIN))
    painter.setPen(QPen(QColor(EPAM_ACCENT), 2))
    painter.drawRoundedRect(2, 2, 28, 28, 7, 7)
    painter.setPen(QPen(QColor(PRIV_ACCENT), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(9, 12, 23, 12)
    painter.setPen(QPen(QColor(EPAM_ACCENT), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(9, 19, 18, 19)
    painter.end()
    return QIcon(pixmap)


def _make_bell_icon(active: bool) -> QIcon:
    """Render crisp outline/accent bell icon so inactive reminders still look like a bell."""
    pixmap = QPixmap(28, 28)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    stroke = QColor(BADGE_TODAY if active else "#66707d")
    pen = QPen(stroke, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if active:
        painter.setBrush(QColor(251, 146, 60, 72))
    else:
        painter.setBrush(Qt.BrushStyle.NoBrush)

    from PySide6.QtGui import QPainterPath

    bell = QPainterPath()
    bell.moveTo(14, 4.5)
    bell.cubicTo(9.5, 4.5, 7.2, 8.0, 7.2, 12.2)
    bell.lineTo(7.2, 16.0)
    bell.lineTo(4.8, 19.2)
    bell.lineTo(23.2, 19.2)
    bell.lineTo(20.8, 16.0)
    bell.lineTo(20.8, 12.2)
    bell.cubicTo(20.8, 8.0, 18.5, 4.5, 14, 4.5)
    bell.closeSubpath()
    painter.drawPath(bell)
    # Clapper dot at bottom
    painter.drawArc(11, 19, 6, 4.5, 180 * 16, 180 * 16)
    painter.end()
    return QIcon(pixmap)


def _clear_layout(layout: QVBoxLayout | QHBoxLayout) -> None:
    """Safely clear Qt layout without ghost overlapping widgets on view switches."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


class TitleBar(QWidget):
    drag_finished = Signal()

    def __init__(self, parent_window: "TaskOrganizerWindow"):
        super().__init__(parent_window)
        self._win = parent_window
        self._drag_offset: QPoint | None = None
        self.setFixedHeight(34)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 5, 2)
        layout.setSpacing(1)

        self.title_lbl = QLabel("Zadania")
        self.title_lbl.setToolTip(f"Task Organizer v{__version__}")
        self.title_lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; font-weight: 600; font-size: 13px;")
        layout.addWidget(self.title_lbl)

        self.version_lbl = QLabel(f"v{__version__}")
        self.version_lbl.setToolTip(f"Zainstalowana wersja: Task Organizer v{__version__}")
        self.version_lbl.setStyleSheet(
            f"color: {TEXT_MUTED}; background: {BG_PANEL}; border: 1px solid {BORDER_SUBTLE}; "
            "border-radius: 5px; padding: 0px 4px; font-size: 9px; font-weight: 600;"
        )
        layout.addWidget(self.version_lbl)
        layout.addStretch(1)

        self.btn_list = self._icon_btn("TASKS", "Zakładka TASKS (EPAM / PRIV)", self._win.show_list_view, wide=True)
        self.btn_dev = self._icon_btn("DEV", "Notatki rozwojowe DEV", self._win.show_dev_view, wide=True)
        self.btn_wish = self._icon_btn("WISH", "Lista marzeń WISH", self._win.show_wish_view, wide=True)
        self.btn_hist = self._icon_btn("◷", "Historia ukończonych", self._win.show_history_view)
        self.btn_help = self._icon_btn("?", "Pomoc i skróty", self._win.show_help_view)
        self.btn_refresh = self._icon_btn("↻", "Odśwież teraz", self._win.manual_refresh)
        self.btn_settings = self._icon_btn("⚙", "Ustawienia", self._win.open_settings_dialog)
        self.btn_min = self._icon_btn("–", "Minimalizuj do traya", self._win.hide_to_tray)
        self.btn_close = self._icon_btn("×", "Zamknij aplikację", self._win.force_quit, danger=True)

        self._tab_buttons: list[tuple[str, QPushButton, str, bool]] = [
            ("list", self.btn_list, EPAM_ACCENT, True),
            ("dev", self.btn_dev, DEV_ACCENT, True),
            ("wish", self.btn_wish, WISH_ACCENT, True),
            ("history", self.btn_hist, TEXT_PRIMARY, False),
            ("help", self.btn_help, EPAM_ACCENT, False),
        ]

        for btn in (
            self.btn_list,
            self.btn_dev,
            self.btn_wish,
            self.btn_hist,
            self.btn_help,
            self.btn_refresh,
            self.btn_settings,
            self.btn_min,
            self.btn_close,
        ):
            layout.addWidget(btn)

    def _btn_style(self, wide: bool, danger: bool = False, active_color: str | None = None) -> str:
        hover_bg = "#6e2c2c" if danger else "#2d333b"
        font_sz = "9px" if wide else "13px"
        fg = active_color if active_color else TEXT_MUTED
        bg = BG_PANEL if active_color else "transparent"
        border = f"1px solid {BORDER_SUBTLE}" if active_color else "none"
        return f"""
            QPushButton {{
                background: {bg};
                color: {fg};
                border: {border};
                border-radius: 5px;
                font-size: {font_sz};
                font-weight: 700;
                padding: 0px 2px;
            }}
            QPushButton:hover {{
                background: {hover_bg};
                color: {TEXT_PRIMARY};
            }}
        """

    def set_active_view(self, view_name: str) -> None:
        for name, btn, accent, wide in self._tab_buttons:
            btn.setStyleSheet(self._btn_style(wide=wide, active_color=accent if name == view_name else None))

    def _icon_btn(self, text: str, tip: str, slot: Any, danger: bool = False, wide: bool = False) -> QPushButton:
        btn = QPushButton(text)
        btn.setToolTip(tip)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if wide:
            width = 40 if len(text) >= 5 else (33 if len(text) == 4 else 27)
        else:
            width = 21
        btn.setFixedSize(width, 24)
        btn.setStyleSheet(self._btn_style(wide=wide, danger=danger))
        btn.clicked.connect(slot)
        return btn

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: Any) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._win.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: Any) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            self.drag_finished.emit()
            event.accept()


class DoubleClickLabel(QLabel):
    """QLabel emitting double_clicked so users can edit tasks/DEV/WISH via double-click."""

    double_clicked = Signal()

    def mouseDoubleClickEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _make_checkbox_x_icon(color_hex: str = "#7cc593") -> QIcon:
    """Render crisp centered X icon for completed square checkboxes (Issue #10)."""
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color_hex), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawLine(6, 6, 18, 18)
    painter.drawLine(18, 6, 6, 18)
    painter.end()
    return QIcon(pixmap)


def _style_combobox(cb: QComboBox) -> None:
    """Force dark popup palette + styled item delegate so Windows never draws black-on-dark items (Issue #9)."""
    cb.setItemDelegate(QStyledItemDelegate(cb))
    pal = cb.palette()
    bg = QColor(BG_PANEL)
    fg = QColor(TEXT_PRIMARY)
    hi_bg = QColor("#2f81f7")
    hi_fg = QColor("#ffffff")
    for role, col in (
        (QPalette.ColorRole.Window, bg),
        (QPalette.ColorRole.Base, bg),
        (QPalette.ColorRole.Button, bg),
        (QPalette.ColorRole.Text, fg),
        (QPalette.ColorRole.WindowText, fg),
        (QPalette.ColorRole.ButtonText, fg),
        (QPalette.ColorRole.Highlight, hi_bg),
        (QPalette.ColorRole.HighlightedText, hi_fg),
    ):
        pal.setColor(role, col)
    cb.setPalette(pal)
    view = cb.view()
    if view is not None:
        view.setPalette(pal)


def _dialog_stylesheet() -> str:
    return f"""
        QDialog, QMessageBox {{ background: {BG_MAIN}; color: {TEXT_PRIMARY}; }}
        QLabel {{ color: {TEXT_PRIMARY}; font-size: 12px; }}
        QLineEdit, QComboBox, QTextEdit, QSpinBox {{
            background-color: {BG_PANEL};
            color: {TEXT_PRIMARY};
            border: 1px solid {BORDER_SUBTLE};
            border-radius: 6px;
            padding: 5px 8px;
            font-size: 12px;
        }}
        QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QSpinBox:focus {{
            border-color: {EPAM_ACCENT};
        }}
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 22px;
            border-left: 1px solid {BORDER_SUBTLE};
            background: {BG_PANEL};
            border-top-right-radius: 6px;
            border-bottom-right-radius: 6px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {BG_PANEL};
            color: {TEXT_PRIMARY};
            border: 1px solid #3b4450;
            selection-background-color: #2f81f7;
            selection-color: #ffffff;
            outline: none;
        }}
        QComboBox QAbstractItemView::item {{
            background-color: {BG_PANEL};
            color: {TEXT_PRIMARY};
            padding: 6px 10px;
            min-height: 22px;
        }}
        QComboBox QAbstractItemView::item:hover,
        QComboBox QAbstractItemView::item:selected {{
            background-color: #2f81f7;
            color: #ffffff;
        }}
        QCheckBox {{ color: {TEXT_PRIMARY}; font-size: 12px; spacing: 6px; }}
        QPushButton {{
            background: #2d333b;
            color: {TEXT_PRIMARY};
            border: 1px solid #444c56;
            border-radius: 6px;
            padding: 5px 12px;
        }}
        QPushButton:hover {{ background: #3b4450; }}
    """


def _wish_flag_btn_style(flag: str, active: bool, compact: bool = False) -> str:
    color = WISH_FLAG_COLORS.get(flag, WISH_ACCENT)
    pad = "1px 4px" if compact else "2px 7px"
    font_sz = "9.5px" if compact else "11px"
    min_w = "18px" if compact else "24px"
    if active:
        return (
            f"QPushButton {{ background: rgba(255, 255, 255, 0.08); color: {color}; "
            f"border: 1px solid {color}; border-radius: 4px; padding: {pad}; "
            f"font-size: {font_sz}; font-weight: 700; min-width: {min_w}; }}"
            f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.14); }}"
        )
    return (
        f"QPushButton {{ background: transparent; color: #5c6673; "
        f"border: 1px solid {BORDER_SUBTLE}; border-radius: 4px; padding: {pad}; "
        f"font-size: {font_sz}; font-weight: 600; min-width: {min_w}; }}"
        f"QPushButton:hover {{ color: {color}; border-color: {color}; }}"
    )


class TextItemEditDialog(QDialog):
    """Simple edit dialog for DEV notes and WISH items (with optional P/M/S/G flags)."""

    def __init__(
        self,
        title: str,
        text: str,
        parent: QWidget | None = None,
        wish_flags: list[str] | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(380)
        self.setStyleSheet(_dialog_stylesheet())
        self.delete_requested = False
        self._has_flags = wish_flags is not None
        self._selected_flags: set[str] = set(normalize_wish_flags(wish_flags or []))
        self._flag_buttons: dict[str, QPushButton] = {}

        layout = QVBoxLayout(self)
        self.text_edit = QTextEdit(text)
        self.text_edit.setMinimumHeight(90)
        layout.addWidget(self.text_edit)

        if self._has_flags:
            flags_row = QHBoxLayout()
            flags_row.setSpacing(6)
            lbl = QLabel("Osoby:")
            lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")
            flags_row.addWidget(lbl)
            for flag in WISH_FLAGS:
                btn = QPushButton(flag)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setAutoDefault(False)
                btn.setStyleSheet(_wish_flag_btn_style(flag, flag in self._selected_flags))
                btn.clicked.connect(lambda _=False, f=flag: self._toggle_flag(f))
                self._flag_buttons[flag] = btn
                flags_row.addWidget(btn)
            flags_row.addStretch(1)
            layout.addLayout(flags_row)

        self.err_lbl = QLabel("")
        self.err_lbl.setStyleSheet(f"color: {BADGE_OVERDUE}; font-size: 11px;")
        self.err_lbl.hide()
        layout.addWidget(self.err_lbl)

        btn_row = QHBoxLayout()
        del_btn = QPushButton("Usuń")
        del_btn.setAutoDefault(False)
        del_btn.setStyleSheet(f"color: {BADGE_OVERDUE}; border-color: rgba(248, 81, 73, 0.45); background: rgba(248, 81, 73, 0.12);")
        del_btn.clicked.connect(self._on_delete)
        btn_row.addWidget(del_btn)
        btn_row.addStretch(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Zapisz")
            save_btn.setDefault(True)
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("Anuluj")
            cancel_btn.setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        btn_row.addWidget(buttons)
        layout.addLayout(btn_row)

        QShortcut(QKeySequence("Ctrl+Return"), self, self.accept)
        QShortcut(QKeySequence("Ctrl+Enter"), self, self.accept)
        QShortcut(QKeySequence("Ctrl+S"), self, self.accept)

    def _toggle_flag(self, flag: str) -> None:
        if flag in self._selected_flags:
            self._selected_flags.discard(flag)
        else:
            self._selected_flags.add(flag)
        btn = self._flag_buttons.get(flag)
        if btn is not None:
            btn.setStyleSheet(_wish_flag_btn_style(flag, flag in self._selected_flags))

    def accept(self) -> None:
        if not self.delete_requested and not self.text_value():
            self.err_lbl.setText("Treść nie może być pusta.")
            self.err_lbl.show()
            return
        super().accept()

    def _on_delete(self) -> None:
        self.delete_requested = True
        self.accept()

    def text_value(self) -> str:
        return capitalize_first(self.text_edit.toPlainText())

    def flags_value(self) -> list[str]:
        return normalize_wish_flags(list(self._selected_flags))


class TaskEditDialog(QDialog):
    """Full desktop editor for tasks (double-click edit, Issue #8, + recurrence, Issue #7/#18)."""

    def __init__(self, task: dict[str, Any], tz_name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Edytuj zadanie — Task Organizer")
        self.setMinimumWidth(420)
        self.setStyleSheet(_dialog_stylesheet())
        self._task = task
        self._tz_name = tz_name
        self.result_action = "save"  # save | delete | move_dev

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.text_edit = QTextEdit(task.get("text", ""))
        self.text_edit.setFixedHeight(68)
        form.addRow("Treść:", self.text_edit)

        self.list_combo = QComboBox()
        self.list_combo.addItems(["EPAM", "PRIV"])
        self.list_combo.setCurrentText(task.get("list", "PRIV"))
        _style_combobox(self.list_combo)
        form.addRow("Lista:", self.list_combo)

        dl_row = QHBoxLayout()
        self.deadline_edit = QLineEdit(task.get("deadline") or "")
        self.deadline_edit.setPlaceholderText("RRRR-MM-DD, DD.MM lub @jutro (puste = brak)")
        dl_row.addWidget(self.deadline_edit, 1)
        b_today = QPushButton("Dziś")
        b_today.clicked.connect(lambda: self.deadline_edit.setText(today_in_tz(self._tz_name).isoformat()))
        b_tmr = QPushButton("Jutro")
        b_tmr.clicked.connect(lambda: self.deadline_edit.setText((today_in_tz(self._tz_name) + timedelta(days=1)).isoformat()))
        b_clr = QPushButton("Brak")
        b_clr.clicked.connect(lambda: self.deadline_edit.setText(""))
        for b in (b_today, b_tmr, b_clr):
            b.setAutoDefault(False)
            b.setStyleSheet("padding: 4px 8px; font-size: 11px;")
            dl_row.addWidget(b)
        form.addRow("Termin:", dl_row)

        self.remind_cb = QCheckBox("Przypomnienie push (ntfy) na ten dzień / zaległe")
        self.remind_cb.setChecked(bool(task.get("remind")))
        form.addRow("", self.remind_cb)

        self.rec_combo = QComboBox()
        self.rec_combo.addItem("Brak", "none")
        self.rec_combo.addItem("Co miesiąc — konkretny dzień", "monthly_day")
        self.rec_combo.addItem("Co miesiąc — ostatni dzień", "monthly_last_day")
        self.rec_combo.addItem("Co tydzień", "weekly")
        self.rec_combo.addItem("Co 2 tygodnie", "biweekly")
        self.rec_combo.addItem("Co N tygodni", "every_n_weeks")
        self.rec_combo.addItem("Co N dni", "every_n_days")
        self._loading_rec = True
        self.rec_combo.currentIndexChanged.connect(self._update_rec_controls)
        _style_combobox(self.rec_combo)
        form.addRow("Powtarzanie:", self.rec_combo)

        self.rec_param_lbl = QLabel("Dzień (1–31):")
        self.rec_spin = QSpinBox()
        self.rec_spin.setRange(1, 365)
        self.rec_spin.setValue(14)
        form.addRow(self.rec_param_lbl, self.rec_spin)

        existing_rec = normalize_recurrence(task.get("recurrence"))
        if existing_rec:
            kind = existing_rec["kind"]
            if kind == "monthly_day":
                self.rec_combo.setCurrentIndex(self.rec_combo.findData("monthly_day"))
                self.rec_spin.setValue(int(existing_rec["day"]))
            elif kind == "monthly_last_day":
                self.rec_combo.setCurrentIndex(self.rec_combo.findData("monthly_last_day"))
            elif kind == "every_n_weeks" and int(existing_rec["interval"]) == 1:
                self.rec_combo.setCurrentIndex(self.rec_combo.findData("weekly"))
            elif kind == "every_n_weeks" and int(existing_rec["interval"]) == 2:
                self.rec_combo.setCurrentIndex(self.rec_combo.findData("biweekly"))
            elif kind == "every_n_weeks":
                self.rec_combo.setCurrentIndex(self.rec_combo.findData("every_n_weeks"))
                self.rec_spin.setValue(int(existing_rec["interval"]))
            elif kind == "every_n_days":
                self.rec_combo.setCurrentIndex(self.rec_combo.findData("every_n_days"))
                self.rec_spin.setValue(int(existing_rec["interval"]))
        self._loading_rec = False
        self._update_rec_controls(keep_value=True)

        layout.addLayout(form)

        self.err_lbl = QLabel("")
        self.err_lbl.setStyleSheet(f"color: {BADGE_OVERDUE}; font-size: 11px;")
        self.err_lbl.hide()
        layout.addWidget(self.err_lbl)

        actions = QHBoxLayout()
        del_btn = QPushButton("Usuń")
        del_btn.setAutoDefault(False)
        del_btn.setStyleSheet(f"color: {BADGE_OVERDUE}; border-color: rgba(248, 81, 73, 0.45); background: rgba(248, 81, 73, 0.12);")
        del_btn.clicked.connect(self._on_delete)
        actions.addWidget(del_btn)

        dev_btn = QPushButton("→ DEV")
        dev_btn.setAutoDefault(False)
        dev_btn.clicked.connect(self._on_move_dev)
        actions.addWidget(dev_btn)
        actions.addStretch(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Zapisz")
            save_btn.setDefault(True)
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("Anuluj")
            cancel_btn.setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        actions.addWidget(buttons)
        layout.addLayout(actions)

        QShortcut(QKeySequence("Ctrl+Return"), self, self.accept)
        QShortcut(QKeySequence("Ctrl+Enter"), self, self.accept)
        QShortcut(QKeySequence("Ctrl+S"), self, self.accept)

    def _update_rec_controls(self, _index: int = 0, keep_value: bool = False) -> None:
        mode = self.rec_combo.currentData()
        show_spin = mode in ("monthly_day", "every_n_weeks", "every_n_days")
        self.rec_param_lbl.setVisible(show_spin)
        self.rec_spin.setVisible(show_spin)
        preserve = keep_value or getattr(self, "_loading_rec", False)
        if mode == "monthly_day":
            self.rec_param_lbl.setText("Dzień (1–31):")
            self.rec_spin.setRange(1, 31)
            if not preserve and self.rec_spin.value() > 31:
                self.rec_spin.setValue(14)
        elif mode == "every_n_weeks":
            self.rec_param_lbl.setText("Co ile tygodni:")
            self.rec_spin.setRange(1, 52)
            if not preserve:
                self.rec_spin.setValue(2)
        elif mode == "every_n_days":
            self.rec_param_lbl.setText("Co ile dni:")
            self.rec_spin.setRange(1, 365)
            if not preserve:
                self.rec_spin.setValue(3)

    def _parse_deadline_field(self) -> tuple[bool, str | None]:
        raw = self.deadline_edit.text().strip()
        if not raw:
            return True, None
        dl = normalize_deadline(raw)
        if dl is not None:
            return True, dl
        parsed = parse_deadline_token(raw, today=today_in_tz(self._tz_name))
        if parsed is not None:
            return True, parsed
        return False, None

    def accept(self) -> None:
        if self.result_action == "save":
            if not capitalize_first(self.text_edit.toPlainText()):
                self.err_lbl.setText("Treść zadania nie może być pusta.")
                self.err_lbl.show()
                return
            ok_dl, parsed_dl = self._parse_deadline_field()
            if not ok_dl:
                self.err_lbl.setText("Nieprawidłowy termin (użyj np. RRRR-MM-DD, DD.MM lub @jutro).")
                self.err_lbl.show()
                return
            self.deadline_edit.setText(parsed_dl or "")
        super().accept()

    def _on_delete(self) -> None:
        self.result_action = "delete"
        self.accept()

    def _on_move_dev(self) -> None:
        self.result_action = "move_dev"
        self.accept()

    def build_recurrence(self) -> dict[str, Any] | None:
        mode = self.rec_combo.currentData()
        if mode == "none":
            return None
        old_rec = normalize_recurrence(self._task.get("recurrence"))
        series_key = old_rec["series_key"] if old_rec else f"custom-{str(self._task.get('id', 'task'))[:8]}"
        end_date = old_rec.get("end_date") if old_rec else None
        if mode == "monthly_day":
            return {"series_key": series_key, "kind": "monthly_day", "day": int(self.rec_spin.value()), "end_date": end_date}
        if mode == "monthly_last_day":
            return {"series_key": series_key, "kind": "monthly_last_day", "end_date": end_date}
        if mode == "weekly":
            return {"series_key": series_key, "kind": "every_n_weeks", "interval": 1, "end_date": end_date}
        if mode == "biweekly":
            return {"series_key": series_key, "kind": "every_n_weeks", "interval": 2, "end_date": end_date}
        if mode == "every_n_weeks":
            return {"series_key": series_key, "kind": "every_n_weeks", "interval": int(self.rec_spin.value()), "end_date": end_date}
        if mode == "every_n_days":
            return {"series_key": series_key, "kind": "every_n_days", "interval": int(self.rec_spin.value()), "end_date": end_date}
        return None

    def values(self) -> dict[str, Any]:
        _, parsed_dl = self._parse_deadline_field()
        return {
            "text": capitalize_first(self.text_edit.toPlainText()),
            "list": self.list_combo.currentText(),
            "deadline": parsed_dl,
            "remind": self.remind_cb.isChecked(),
            "recurrence": self.build_recurrence(),
        }


class SettingsDialog(QDialog):
    def __init__(self, cfg: AppConfig, state_settings: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Ustawienia — Task Organizer")
        self.setMinimumWidth(410)
        self.setStyleSheet(_dialog_stylesheet())

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.token_edit = QLineEdit(cfg.github_token)
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("ghp_... (gist + repo issues)")
        form.addRow("GitHub PAT:", self.token_edit)

        self.gist_edit = QLineEdit(cfg.gist_id)
        self.gist_edit.setPlaceholderText("ID prywatnego Gista")
        form.addRow("Gist ID:", self.gist_edit)

        self.repo_edit = QLineEdit(cfg.github_repo or DEFAULT_REPO)
        self.repo_edit.setPlaceholderText("owner/repo (dla Issues i aktualizacji)")
        form.addRow("GitHub Repo:", self.repo_edit)

        self.screen_combo = QComboBox()
        self.screen_combo.setEditable(True)
        self.screen_combo.addItem("")
        for s in QApplication.screens():
            self.screen_combo.addItem(s.name())
            model = s.model()
            if model and model != s.name():
                self.screen_combo.addItem(model)
        self.screen_combo.setCurrentText(cfg.screen_name)
        _style_combobox(self.screen_combo)
        form.addRow("Monitor (KVM):", self.screen_combo)

        remind_str = ", ".join(state_settings.get("remind_hours") or DEFAULT_REMIND_HOURS)
        self.remind_edit = QLineEdit(remind_str)
        self.remind_edit.setPlaceholderText("09:05, 21:05")
        form.addRow("Godziny push (ntfy):", self.remind_edit)

        self.tz_edit = QLineEdit(state_settings.get("timezone") or DEFAULT_TIMEZONE)
        form.addRow("Strefa czasowa:", self.tz_edit)

        layout.addLayout(form)

        note = QLabel(
            "Zmiana godzin push zapisuje się w Giście i działa dla workflow notify.yml.\n"
            "Harmonogram sprawdza powiadomienia co 30 minut (:11 i :41 UTC)."
        )
        note.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Zapisz")
            save_btn.setDefault(True)
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("Anuluj")
            cancel_btn.setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        QShortcut(QKeySequence("Ctrl+Return"), self, self.accept)
        QShortcut(QKeySequence("Ctrl+S"), self, self.accept)

    def values(self) -> tuple[str, str, str, str, list[str], str]:
        return (
            self.token_edit.text().strip(),
            self.gist_edit.text().strip(),
            self.repo_edit.text().strip() or DEFAULT_REPO,
            self.screen_combo.currentText().strip(),
            normalize_remind_hours(self.remind_edit.text()),
            self.tz_edit.text().strip() or DEFAULT_TIMEZONE,
        )


class TaskOrganizerWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.config: AppConfig = load_config()
        self.state: dict[str, Any] = empty_state()
        self._mutation_seq = 0
        self._current_view = "list"  # list | dev | wish | history | help
        self._history_filter = ""
        self._visible_tasks: list[dict[str, Any]] = []
        self._history_tasks: list[dict[str, Any]] = []
        self._last_sync_label = "—"
        self._last_sync_status = "lokalnie" if not self.config.is_configured else "łączenie..."
        self._last_day = today_in_tz(self._tz())
        self._hidden_to_tray = False
        self._available_update: dict[str, Any] | None = None
        self._quitting = False
        self._modal_depth = 0
        self._rendered_view: str | None = None
        self._pending_issue_note_ids: set[str] = set()
        self._dirty_save = False
        self._last_sync_error = ""
        self._last_issue_reconcile_ts = 0.0
        self._wish_filter_flags: set[str] = set()
        self._wish_filter_mode = "or"  # or | and
        self._draft_wish_flags: set[str] = set()
        self._wish_tab = "active"  # active | history | share
        self._wish_history_month = "ALL"
        self._wish_share_include_done = False

        self._setup_window()
        self._build_ui()
        self._setup_tray()
        self._setup_worker_and_timers()
        self.restore_position(initial=True)
        self.render_current_view()

        if self.config.is_configured:
            self._queue_fetch()
        self.worker.request_update_check(manual=False)

    def _tz(self) -> str:
        return str((self.state.get("settings") or {}).get("timezone") or DEFAULT_TIMEZONE)

    def _setup_window(self) -> None:
        self.setWindowTitle(f"Task Organizer v{__version__}")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(396, 468)
        self.setMinimumSize(348, 260)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.frame = QFrame(self)
        self.frame.setObjectName("MainFrame")
        self.frame.setStyleSheet(
            f"""
            QFrame#MainFrame {{
                background-color: {BG_MAIN};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 10px;
            }}
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollBar:vertical {{
                width: 6px;
                background: transparent;
            }}
            QScrollBar::handle:vertical {{
                background: #30363d;
                border-radius: 3px;
                min-height: 20px;
            }}
            """
        )
        outer.addWidget(self.frame)

        root = QVBoxLayout(self.frame)
        root.setContentsMargins(2, 2, 2, 4)
        root.setSpacing(4)

        self.title_bar = TitleBar(self)
        self.title_bar.drag_finished.connect(self._save_dragged_position)
        root.addWidget(self.title_bar)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # Page 0: Independent EPAM & PRIV scroll areas (never one shared scroll!)
        list_page = QWidget()
        list_layout = QVBoxLayout(list_page)
        list_layout.setContentsMargins(8, 0, 8, 2)
        list_layout.setSpacing(6)

        epam_hdr = QLabel("EPAM")
        epam_hdr.setStyleSheet(f"color: {EPAM_ACCENT}; font-size: 10px; font-weight: 700; letter-spacing: 1px;")
        list_layout.addWidget(epam_hdr)

        self.epam_scroll = QScrollArea()
        self.epam_scroll.setWidgetResizable(True)
        self.epam_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.epam_scroll.setMinimumHeight(60)
        self.epam_container = QWidget()
        self.epam_container.setStyleSheet("background: transparent;")
        self.epam_layout = QVBoxLayout(self.epam_container)
        self.epam_layout.setContentsMargins(0, 0, 2, 0)
        self.epam_layout.setSpacing(4)
        self.epam_scroll.setWidget(self.epam_container)
        list_layout.addWidget(self.epam_scroll, 1)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"background: {BORDER_SUBTLE}; max-height: 1px; border: none;")
        list_layout.addWidget(sep)

        priv_hdr = QLabel("PRIV")
        priv_hdr.setStyleSheet(f"color: {PRIV_ACCENT}; font-size: 10px; font-weight: 700; letter-spacing: 1px;")
        list_layout.addWidget(priv_hdr)

        self.priv_scroll = QScrollArea()
        self.priv_scroll.setWidgetResizable(True)
        self.priv_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.priv_scroll.setMinimumHeight(60)
        self.priv_container = QWidget()
        self.priv_container.setStyleSheet("background: transparent;")
        self.priv_layout = QVBoxLayout(self.priv_container)
        self.priv_layout.setContentsMargins(0, 0, 2, 0)
        self.priv_layout.setSpacing(4)
        self.priv_scroll.setWidget(self.priv_container)
        list_layout.addWidget(self.priv_scroll, 1)

        self.stack.addWidget(list_page)

        # Page 1: Auxiliary view (DEV / History / Help)
        aux_page = QWidget()
        aux_outer = QVBoxLayout(aux_page)
        aux_outer.setContentsMargins(8, 0, 8, 2)
        aux_outer.setSpacing(4)
        self.aux_scroll = QScrollArea()
        self.aux_scroll.setWidgetResizable(True)
        self.aux_container = QWidget()
        self.aux_container.setStyleSheet("background: transparent;")
        self.aux_layout = QVBoxLayout(self.aux_container)
        self.aux_layout.setContentsMargins(0, 0, 2, 0)
        self.aux_layout.setSpacing(5)
        self.aux_scroll.setWidget(self.aux_container)
        aux_outer.addWidget(self.aux_scroll, 1)
        self.stack.addWidget(aux_page)

        # Command bar
        cmd_wrap = QHBoxLayout()
        cmd_wrap.setContentsMargins(8, 2, 8, 2)
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("+e/@jutro/! | +p | +d | ok 1 | przyp 1 | pomoc")
        self.cmd_input.setStyleSheet(
            f"""
            QLineEdit {{
                background: {BG_PANEL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 7px;
                padding: 6px 9px;
                font-size: 12px;
            }}
            QLineEdit:focus {{ border-color: {EPAM_ACCENT}; }}
            """
        )
        self.cmd_input.returnPressed.connect(self._on_command_submit)
        cmd_wrap.addWidget(self.cmd_input)
        root.addLayout(cmd_wrap)

        # Feedback line
        self.feedback_lbl = QLabel("")
        self.feedback_lbl.setContentsMargins(10, 0, 10, 0)
        self.feedback_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px;")
        self.feedback_lbl.hide()
        root.addWidget(self.feedback_lbl)

        # Footer
        footer = QHBoxLayout()
        footer.setContentsMargins(10, 0, 4, 0)
        footer.setSpacing(6)
        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px;")
        footer.addWidget(self.status_lbl, 1)

        self.update_btn = QPushButton("")
        self.update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_btn.setStyleSheet(
            f"background: transparent; border: none; color: {BADGE_TODAY}; font-size: 10px; font-weight: 600;"
        )
        self.update_btn.clicked.connect(self._install_or_open_update)
        self.update_btn.hide()
        footer.addWidget(self.update_btn)

        self.log_btn = QPushButton("log (0)")
        self.log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.log_btn.setStyleSheet(
            f"background: transparent; border: none; color: {TEXT_MUTED}; font-size: 10px;"
        )
        self.log_btn.clicked.connect(self.show_history_view)
        footer.addWidget(self.log_btn)

        interval_lbl = QLabel(f"co {self.config.sync_interval_sec}s")
        interval_lbl.setStyleSheet(f"color: #5c6673; font-size: 10px;")
        footer.addWidget(interval_lbl)

        grip = QSizeGrip(self.frame)
        grip.setFixedSize(12, 12)
        footer.addWidget(grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        root.addLayout(footer)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_tray_icon(), self)
        self.tray.setToolTip(f"Task Organizer v{__version__}")
        menu = QMenu()

        act_show = QAction("Pokaż / Ukryj", self)
        act_show.triggered.connect(self._toggle_tray_visibility)
        menu.addAction(act_show)

        act_sync = QAction("Odśwież teraz", self)
        act_sync.triggered.connect(self.manual_refresh)
        menu.addAction(act_sync)

        act_settings = QAction("Ustawienia...", self)
        act_settings.triggered.connect(self.open_settings_dialog)
        menu.addAction(act_settings)

        self.act_update = QAction("Sprawdź aktualizacje", self)
        self.act_update.triggered.connect(lambda: self.worker.request_update_check(manual=True))
        menu.addAction(self.act_update)

        if os.name == "nt":
            self.act_autostart = QAction("Uruchamiaj z Windows", self)
            self.act_autostart.setCheckable(True)
            self.act_autostart.setChecked(_is_autostart_enabled())
            self.act_autostart.triggered.connect(self._toggle_autostart)
            menu.addAction(self.act_autostart)

        menu.addSeparator()
        act_quit = QAction("Zamknij", self)
        act_quit.triggered.connect(self.force_quit)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _setup_worker_and_timers(self) -> None:
        self.worker = GistSyncWorker(self.config, self)
        self.worker.fetched.connect(self._on_fetched)
        self.worker.saved.connect(self._on_saved)
        self.worker.sync_error.connect(self._on_sync_error)
        self.worker.issue_created.connect(self._on_issue_created)
        self.worker.issue_error.connect(self._on_issue_error)
        self.worker.issue_state_updated.connect(self._on_issue_state_updated)
        self.worker.update_available.connect(self._on_update_available)
        self.worker.update_checked_none.connect(lambda: self._show_feedback("Masz najnowszą wersję."))
        self.worker.start()

        self._sync_timer = QTimer(self)
        self._sync_timer.timeout.connect(self._queue_fetch)
        self._sync_timer.start(self.config.sync_interval_sec * 1000)

        self._topmost_timer = QTimer(self)
        self._topmost_timer.timeout.connect(self.ensure_topmost)
        self._topmost_timer.start(3000)

        self._screen_timer = QTimer(self)
        self._screen_timer.timeout.connect(lambda: self.restore_position(initial=False))
        self._screen_timer.start(5000)

        self._midnight_timer = QTimer(self)
        self._midnight_timer.timeout.connect(self._check_midnight_rollover)
        self._midnight_timer.start(60000)

        app = QApplication.instance()
        if app is not None:
            app.screenAdded.connect(lambda _: self.restore_position(initial=False))
            app.screenRemoved.connect(lambda _: self.restore_position(initial=False))

    def _screen_by_name(self, target_name: str) -> Any:
        screens = QApplication.screens()
        if not screens:
            return None
        needle = target_name.strip().lower()
        if needle:
            for scr in screens:
                if scr.name().lower() == needle or (scr.model() and scr.model().lower() == needle):
                    return scr
            for scr in screens:
                if needle in scr.name().lower() or (scr.model() and needle in scr.model().lower()):
                    return scr
        primary = QApplication.primaryScreen()
        for scr in screens:
            if scr != primary:
                return scr
        return primary or screens[0]

    def restore_position(self, initial: bool = False) -> None:
        if self._hidden_to_tray or self._quitting:
            return
        scr = self._screen_by_name(self.config.screen_name)
        if scr is None:
            return
        avail: QRect = scr.availableGeometry()
        if initial and self.config.x is not None and self.config.y is not None:
            target = QPoint(self.config.x, self.config.y)
            if any(s.availableGeometry().contains(target) for s in QApplication.screens()):
                self.move(target)
                return
        if not initial:
            if any(s.availableGeometry().intersects(self.frameGeometry()) for s in QApplication.screens()):
                return
        self.move(avail.right() - self.width() - 16, avail.top() + 16)

    def _save_dragged_position(self) -> None:
        pos = self.frameGeometry().topLeft()
        self.config.x = pos.x()
        self.config.y = pos.y()
        try:
            save_config(self.config)
        except OSError:
            pass

    def ensure_topmost(self) -> None:
        if self._hidden_to_tray or self._quitting or self._modal_depth > 0 or not self.isVisible():
            return
        _enforce_win_topmost(int(self.winId()))

    def _position_dialog_beside_window(self, dlg: QDialog | QMessageBox) -> None:
        scr = QApplication.screenAt(self.frameGeometry().center()) or self._screen_by_name(self.config.screen_name)
        if scr is None:
            return
        avail: QRect = scr.availableGeometry()
        dlg.adjustSize()
        size = dlg.frameGeometry().size()
        if size.width() <= 1 or size.height() <= 1:
            size = dlg.sizeHint().expandedTo(dlg.minimumSize())
        else:
            hint = dlg.sizeHint().expandedTo(dlg.minimumSize())
            size = QSize(max(size.width(), hint.width()), max(size.height(), hint.height()))
        pos = _compute_beside_pos(self.frameGeometry(), size, avail)
        dlg.move(pos)

    def _exec_modal_dialog(self, dlg: QDialog | QMessageBox) -> int:
        """Open a modal dialog cleanly in front of and beside the always-on-top widget (Issues #11/#12)."""
        self._modal_depth += 1
        _set_win_topmost(int(self.winId()), False)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._position_dialog_beside_window(dlg)

        def _raise_beside() -> None:
            if self._modal_depth <= 0 or not dlg.isVisible():
                return
            self._position_dialog_beside_window(dlg)
            dlg.raise_()
            dlg.activateWindow()
            _set_win_topmost(int(dlg.winId()), True)

        QTimer.singleShot(0, _raise_beside)
        try:
            return int(dlg.exec())
        finally:
            self._modal_depth = max(0, self._modal_depth - 1)
            if self._modal_depth == 0:
                self.ensure_topmost()

    def _check_midnight_rollover(self) -> None:
        now_day = today_in_tz(self._tz())
        if now_day != self._last_day:
            self._last_day = now_day
            self.render_current_view()

    def _show_feedback(self, msg: str, error: bool = False) -> None:
        color = BADGE_OVERDUE if error else TEXT_MUTED
        self.feedback_lbl.setStyleSheet(f"color: {color}; font-size: 10px;")
        self.feedback_lbl.setText(msg)
        self.feedback_lbl.show()
        QTimer.singleShot(5000, lambda: self.feedback_lbl.hide() if self.feedback_lbl.text() == msg else None)

    def _update_footer(self) -> None:
        parts = partition_tasks(self.state["tasks"], tz_name=self._tz())
        self.log_btn.setText(f"log ({len(parts['HISTORY'])})")
        self.status_lbl.setText(f"{self._last_sync_label} · {self._last_sync_status}")
        self.status_lbl.setToolTip(self._last_sync_error or "Synchronizacja GitHub Gist")

    def _queue_fetch(self) -> None:
        if not self.config.is_configured:
            return
        if self._dirty_save:
            self._last_sync_status = "zapis..."
            self._update_footer()
            self.worker.request_save(self.state, self._mutation_seq)
            return
        self.worker.request_fetch(self._mutation_seq)

    def _commit_mutation(self) -> None:
        self._mutation_seq += 1
        self.state["updated_at"] = utc_now_iso()
        self.render_current_view()
        if self.config.is_configured:
            self._dirty_save = True
            self._last_sync_status = "zapis..."
            self._update_footer()
            self.worker.request_save(self.state, self._mutation_seq)
        else:
            self._dirty_save = False
            self._last_sync_status = "lokalnie (brak Gist)"
            self._update_footer()

    def _maybe_reconcile_issues(self) -> None:
        if not self.config.github_token:
            return
        has_candidates = any(
            not n.get("deleted_at")
            and n.get("done_at")
            and n.get("issue_number")
            and n.get("issue_state") != "closed"
            for n in (self.state.get("dev_notes") or [])
        )
        if not has_candidates:
            return
        now_ts = time.monotonic()
        if now_ts - self._last_issue_reconcile_ts < ISSUE_RECONCILE_INTERVAL_SEC:
            return
        self._last_issue_reconcile_ts = now_ts
        self.worker.request_reconcile_issues(self.state)

    def manual_refresh(self) -> None:
        if self._dirty_save and self.config.is_configured:
            self._last_sync_status = "zapis..."
        else:
            self._last_sync_status = "odświeżam..."
        self._update_footer()
        self._queue_fetch()

    def _on_fetched(self, remote_state: dict[str, Any], seq: int) -> None:
        if seq != self._mutation_seq:
            return
        self.state = merge_states(self.state, remote_state) if (self._mutation_seq > 0 or self._dirty_save) else remote_state
        if ensure_recurring_series(self.state) or self._dirty_save:
            self._commit_mutation()
            return
        self._last_sync_error = ""
        self._last_sync_label = datetime.now().strftime("%H:%M:%S")
        self._last_sync_status = "OK"
        self.render_current_view()
        self._maybe_reconcile_issues()

    def _on_saved(self, merged_state: dict[str, Any], seq: int) -> None:
        if seq != self._mutation_seq:
            return
        self.state = merged_state
        self._dirty_save = False
        self._last_sync_error = ""
        self._last_sync_label = datetime.now().strftime("%H:%M:%S")
        self._last_sync_status = "OK"
        self.render_current_view()
        self._maybe_reconcile_issues()

    def _on_sync_error(self, msg: str) -> None:
        self._last_sync_error = msg
        self._last_sync_status = "błąd zapisu" if self._dirty_save else "błąd"
        self._update_footer()
        self._show_feedback(msg[:120], error=True)

    def _on_issue_created(self, note_id: str, issue_num: int, issue_url: str) -> None:
        self._pending_issue_note_ids.discard(note_id)
        for note in self.state["dev_notes"]:
            if note["id"] == note_id:
                note["issue_number"] = issue_num
                note["issue_url"] = issue_url
                note["issue_state"] = "open"
                note["updated_at"] = utc_now_iso()
                break
        self._show_feedback(f"Utworzono Issue #{issue_num}")
        self._commit_mutation()

    def _on_issue_state_updated(self, note_id: str, new_state: str) -> None:
        changed = False
        for note in self.state["dev_notes"]:
            if note["id"] == note_id and note.get("issue_state") != new_state:
                note["issue_state"] = new_state
                note["updated_at"] = utc_now_iso()
                changed = True
                break
        if changed:
            if new_state == "closed":
                self._show_feedback("Zamknięto GitHub Issue")
            self._commit_mutation()
        elif self._current_view == "dev":
            self.render_current_view()

    def _on_issue_error(self, note_id: str, msg: str) -> None:
        self._pending_issue_note_ids.discard(note_id)
        self._show_feedback(f"Issue błąd: {msg[:100]}", error=True)
        if self._current_view == "dev":
            self.render_current_view()

    def _on_update_available(self, info: dict[str, Any]) -> None:
        self._available_update = info
        self.update_btn.setText(f"Nowa wersja {info['tag']}")
        self.update_btn.show()
        self.act_update.setText(f"Pobierz aktualizację {info['tag']}")

    def _install_or_open_update(self) -> None:
        if not self._available_update:
            self.worker.request_update_check(manual=True)
            return
        info = self._available_update
        dl_url = info.get("download_url") or ""
        if not dl_url or not getattr(sys, "frozen", False):
            if info.get("html_url"):
                webbrowser.open(info["html_url"])
            return
        msg = QMessageBox(None)
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setWindowTitle("Aktualizacja Task Organizer")
        msg.setText(
            f"Pobrać i uruchomić wersję {info['tag']}?\n"
            "Aplikacja zamknie się na kilka sekund i uruchomi ponownie."
        )
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.Yes)
        msg.setStyleSheet(_dialog_stylesheet())
        reply = self._exec_modal_dialog(msg)
        if int(reply) != int(QMessageBox.StandardButton.Yes):
            return
        try:
            exe_path = Path(sys.executable).resolve()
            new_exe = exe_path.parent / "TaskOrganizer.new.exe"
            updater = ReleaseUpdater(self.config.update_repo, self.config.github_token)
            updater.download_asset(dl_url, new_exe, asset_api_url=str(info.get("asset_api_url") or ""))
            bat_path = exe_path.parent / "_apply_update.bat"
            bat_content = (
                "@echo off\n"
                "setlocal\n"
                "set \"PYINSTALLER_RESET_ENVIRONMENT=1\"\n"
                "set \"_MEIPASS2=\"\n"
                "set \"_PYI_ARCHIVE_FILE=\"\n"
                "set \"_PYI_APPLICATION_HOME_DIR=\"\n"
                "set \"_PYI_PARENT_PROCESS_LEVEL=\"\n"
                "set \"_PYI_SPLASH_IPC=\"\n"
                "set /a TRIES=0\n"
                ":wait_move\n"
                "timeout /t 1 /nobreak >nul\n"
                f'move /Y "{new_exe}" "{exe_path}" >nul 2>&1\n'
                "if errorlevel 1 (\n"
                "  set /a TRIES+=1\n"
                "  if %TRIES% LSS 12 goto wait_move\n"
                ")\n"
                f'start "" "{exe_path}"\n'
                'del "%~f0"\n'
            )
            bat_path.write_text(bat_content, encoding="utf-8")
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
            subprocess.Popen(
                ["cmd", "/c", str(bat_path)],
                cwd=str(exe_path.parent),
                env=build_clean_subprocess_env(),
                creationflags=creationflags,
                close_fds=True,
            )
            self.force_quit()
        except Exception as exc:
            self._show_feedback(f"Błąd aktualizacji: {exc}", error=True)

    # Views
    def show_list_view(self) -> None:
        self._current_view = "list"
        self.stack.setCurrentIndex(0)
        self.render_current_view()

    def show_dev_view(self) -> None:
        self._current_view = "dev"
        self.stack.setCurrentIndex(1)
        self.render_current_view()

    def show_wish_view(self) -> None:
        self._current_view = "wish"
        self.stack.setCurrentIndex(1)
        self.render_current_view()

    def show_history_view(self) -> None:
        self._current_view = "history"
        self.stack.setCurrentIndex(1)
        self.render_current_view()

    def show_help_view(self) -> None:
        self._current_view = "help"
        self.stack.setCurrentIndex(1)
        self.render_current_view()

    def _restore_scroll_later(self, scroll_area: QScrollArea, value: int) -> None:
        def _apply() -> None:
            bar = scroll_area.verticalScrollBar()
            bar.setValue(max(0, min(value, bar.maximum())))

        QTimer.singleShot(0, _apply)

    def render_current_view(self) -> None:
        self.state.setdefault("wish_items", [])
        parts = partition_tasks(self.state["tasks"], tz_name=self._tz())
        self._visible_tasks = parts["EPAM"] + parts["PRIV"]
        self._history_tasks = parts["HISTORY"]
        same_view = self._rendered_view == self._current_view

        epam_scroll_val = self.epam_scroll.verticalScrollBar().value() if same_view else 0
        priv_scroll_val = self.priv_scroll.verticalScrollBar().value() if same_view else 0
        aux_scroll_val = self.aux_scroll.verticalScrollBar().value() if same_view else 0

        if self._current_view == "list":
            self.stack.setCurrentIndex(0)
            self.cmd_input.setPlaceholderText("+e/@jutro/! | +p | +d | +w | ok 1 | przyp 1 | pomoc")
            self._render_task_section(self.epam_layout, parts["EPAM"], "EPAM", 1)
            self._render_task_section(self.priv_layout, parts["PRIV"], "PRIV", len(parts["EPAM"]) + 1)
            self._restore_scroll_later(self.epam_scroll, epam_scroll_val)
            self._restore_scroll_later(self.priv_scroll, priv_scroll_val)
        elif self._current_view == "dev":
            self.stack.setCurrentIndex(1)
            self.cmd_input.setPlaceholderText("Notatka DEV (lub + / +d / lista / pomoc)")
            self._render_dev_view()
            self._restore_scroll_later(self.aux_scroll, aux_scroll_val)
        elif self._current_view == "wish":
            self.stack.setCurrentIndex(1)
            self.cmd_input.setPlaceholderText("Marzenie WISH (lub + / +w / lista / pomoc)")
            self._render_wish_view()
            self._restore_scroll_later(self.aux_scroll, aux_scroll_val)
        elif self._current_view == "history":
            self.stack.setCurrentIndex(1)
            self.cmd_input.setPlaceholderText("szukaj <tekst> | przywroc <nr> | lista")
            self._render_history_view()
            self._restore_scroll_later(self.aux_scroll, aux_scroll_val)
        else:
            self.stack.setCurrentIndex(1)
            self.cmd_input.setPlaceholderText("lista | dev | wish | log | ustawienia")
            self._render_help_view()
            self._restore_scroll_later(self.aux_scroll, 0)
        self._rendered_view = self._current_view
        self.title_bar.set_active_view(self._current_view)
        self._update_footer()

    def _render_task_section(
        self,
        layout: QVBoxLayout,
        items: list[dict[str, Any]],
        list_name: str,
        start_idx: int,
    ) -> None:
        _clear_layout(layout)
        if not items:
            empty = QLabel("Brak zadań")
            empty.setStyleSheet(f"color: #5c6673; font-size: 11px; padding: 6px 2px;")
            layout.addWidget(empty)
            layout.addStretch(1)
            return

        first_active_marked = False
        for offset, task in enumerate(items):
            num = start_idx + offset
            is_done = bool(task.get("done_at"))
            is_first = (not is_done) and (not first_active_marked)
            if is_first:
                first_active_marked = True
            layout.addWidget(self._build_task_row(task, num, list_name, is_first, is_done))
        layout.addStretch(1)

    def _build_task_row(
        self,
        task: dict[str, Any],
        num: int,
        list_name: str,
        is_first: bool,
        is_done: bool,
    ) -> QFrame:
        row = QFrame()
        if is_first:
            border = FIRST_EPAM_BORDER if list_name == "EPAM" else FIRST_PRIV_BORDER
            bg = FIRST_EPAM_BG if list_name == "EPAM" else FIRST_PRIV_BG
            row.setStyleSheet(
                f"QFrame {{ background: {bg}; border-left: 2px solid {border}; border-radius: 5px; }}"
            )
        else:
            row.setStyleSheet("QFrame { background: transparent; border-radius: 5px; }")

        hl = QHBoxLayout(row)
        hl.setContentsMargins(5, 4, 4, 4)
        hl.setSpacing(5)

        if not hasattr(self, "_checkbox_x_icon"):
            self._checkbox_x_icon = _make_checkbox_x_icon("#7cc593")

        # Square checkbox with centered X when done (Issue #10)
        chk_btn = QPushButton()
        chk_btn.setFixedSize(16, 16)
        chk_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        chk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        chk_btn.setToolTip("Cofnij ukończenie" if is_done else "Oznacz jako zrobione")
        if is_done:
            chk_btn.setIcon(self._checkbox_x_icon)
            chk_btn.setIconSize(QSize(10, 10))
            chk_btn.setStyleSheet(
                f"QPushButton {{ background: rgba(70, 109, 83, 0.30); border: 1.5px solid {DONE_COLOR}; "
                "border-radius: 3px; padding: 0px; }}"
                "QPushButton:hover { background: rgba(70, 109, 83, 0.45); }"
            )
        else:
            chk_btn.setStyleSheet(
                "QPushButton { background: transparent; border: 1.5px solid #4d5661; "
                "border-radius: 3px; padding: 0px; }"
                f"QPushButton:hover {{ border-color: {EPAM_ACCENT}; background: rgba(88, 166, 255, 0.12); }}"
            )
        chk_btn.clicked.connect(lambda _=False, tid=task["id"]: self._toggle_task_done_by_id(tid))
        hl.addWidget(chk_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        idx_lbl = QLabel(f"{num}")
        idx_lbl.setFixedWidth(16)
        idx_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        idx_lbl.setStyleSheet(f"color: {DONE_COLOR if is_done else TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
        hl.addWidget(idx_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        txt_lbl = DoubleClickLabel(task["text"])
        txt_lbl.setWordWrap(True)
        txt_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        txt_lbl.setCursor(Qt.CursorShape.IBeamCursor)
        rec_label = format_recurrence_label(task.get("recurrence"))
        txt_lbl.setToolTip(
            f"Kliknij dwukrotnie, aby edytować ({rec_label})"
            if rec_label
            else "Kliknij dwukrotnie, aby edytować"
        )
        txt_lbl.setStyleSheet(
            f"""
            color: {DONE_COLOR if is_done else TEXT_PRIMARY};
            font-size: 12px;
            {'text-decoration: line-through;' if is_done else ''}
            border: none;
            background: transparent;
            """
        )
        txt_lbl.double_clicked.connect(lambda tid=task["id"]: self._open_task_edit_dialog(tid))
        hl.addWidget(txt_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

        if rec_label and not is_done:
            rec_lbl = QLabel("↻")
            rec_lbl.setFixedWidth(12)
            rec_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            rec_lbl.setToolTip(f"Powtarzane: {rec_label}")
            rec_lbl.setStyleSheet(f"color: {EPAM_TEXT}; font-size: 11px; font-weight: 700; border: none; background: transparent;")
            hl.addWidget(rec_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        if not hasattr(self, "_bell_icon_on"):
            self._bell_icon_on = _make_bell_icon(True)
            self._bell_icon_off = _make_bell_icon(False)
        bell_active = bool(task.get("remind"))
        bell_btn = QPushButton()
        bell_btn.setIcon(self._bell_icon_on if bell_active else self._bell_icon_off)
        bell_btn.setIconSize(QSize(13, 13))
        bell_btn.setFixedSize(20, 20)
        bell_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        bell_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bell_btn.setToolTip(
            "Przypomnienie push na Androidzie: WŁ. (kliknij, aby wyłączyć)"
            if bell_active
            else "Przypomnienie push na Androidzie: WYŁ. (kliknij, aby włączyć)"
        )
        bell_hover = "rgba(251, 146, 60, 0.22)" if bell_active else "#2d333b"
        bell_bg = "rgba(251, 146, 60, 0.12)" if bell_active else "transparent"
        bell_btn.setStyleSheet(
            f"QPushButton {{ background: {bell_bg}; border: none; border-radius: 5px; padding: 0px; }}"
            f"QPushButton:hover {{ background: {bell_hover}; }}"
        )
        bell_btn.clicked.connect(lambda _=False, tid=task["id"]: self._toggle_remind_by_id(tid))
        hl.addWidget(bell_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        if is_done:
            badge_text, badge_color = "×", DONE_COLOR
        else:
            label, kind = format_deadline_badge(task.get("deadline"), today=today_in_tz(self._tz()))
            badge_text = label
            badge_color = {
                "overdue": BADGE_OVERDUE,
                "today": BADGE_TODAY,
                "tomorrow": BADGE_TOMORROW,
                "future": TEXT_MUTED,
            }.get(kind, "transparent")

        badge = QLabel(badge_text)
        badge.setFixedWidth(BADGE_WIDTH)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(f"color: {badge_color}; font-size: 10px; font-weight: 700; border: none; background: transparent;")
        hl.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _render_dev_view(self) -> None:
        _clear_layout(self.aux_layout)
        hdr = QLabel("NOTATKI ROZWOJOWE (DEV)")
        hdr.setStyleSheet(f"color: {DEV_ACCENT}; font-size: 10px; font-weight: 700; letter-spacing: 1px;")
        self.aux_layout.addWidget(hdr)

        notes = [n for n in self.state["dev_notes"] if not n.get("deleted_at")]
        notes.sort(key=lambda n: (bool(n.get("done_at")), n.get("created_at") or ""), reverse=False)
        if not notes:
            empty = QLabel("Brak notatek DEV. Dodaj tutaj albo komendą: +d <treść>")
            empty.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; padding: 8px 0;")
            empty.setWordWrap(True)
            self.aux_layout.addWidget(empty)
        for note in notes:
            card = QFrame()
            card.setStyleSheet(f"QFrame {{ background: {BG_PANEL}; border: 1px solid {BORDER_SUBTLE}; border-radius: 6px; }}")
            vl = QVBoxLayout(card)
            vl.setContentsMargins(7, 5, 7, 5)
            vl.setSpacing(4)
            is_done = bool(note.get("done_at"))
            lbl = DoubleClickLabel(note["text"])
            lbl.setWordWrap(True)
            lbl.setCursor(Qt.CursorShape.IBeamCursor)
            lbl.setToolTip("Kliknij dwukrotnie, aby edytować")
            lbl.setStyleSheet(
                f"color: {DONE_COLOR if is_done else TEXT_PRIMARY}; font-size: 12px; border: none;"
                + (" text-decoration: line-through;" if is_done else "")
            )
            lbl.double_clicked.connect(lambda nid=note["id"]: self._edit_dev_note(nid))
            vl.addWidget(lbl)

            actions = QHBoxLayout()
            actions.setSpacing(6)
            done_btn = self._small_btn("✓" if not is_done else "↩", lambda _=False, nid=note["id"]: self._toggle_dev_done(nid))
            actions.addWidget(done_btn)

            edit_btn = self._small_btn("✎", lambda _=False, nid=note["id"]: self._edit_dev_note(nid))
            edit_btn.setToolTip("Edytuj notatkę DEV")
            actions.addWidget(edit_btn)

            if note.get("issue_number"):
                is_closed = note.get("issue_state") == "closed"
                issue_lbl = QPushButton(f"Issue #{note['issue_number']}" + (" ✓" if is_closed else ""))
                issue_lbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                issue_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
                issue_lbl.setToolTip("Zamknięte na GitHub" if is_closed else "Otwarte na GitHub")
                issue_color = "#7cc593" if is_closed else EPAM_TEXT
                issue_lbl.setStyleSheet(f"background: transparent; border: none; color: {issue_color}; font-size: 10px;")
                url = note.get("issue_url") or ""
                issue_lbl.clicked.connect(lambda _=False, u=url: webbrowser.open(u) if u else None)
                actions.addWidget(issue_lbl)
            elif note["id"] in self._pending_issue_note_ids:
                pending_btn = self._small_btn("Wysyłam...", lambda: None)
                pending_btn.setEnabled(False)
                actions.addWidget(pending_btn)
            else:
                push_btn = self._small_btn("→ Issue", lambda _=False, n=note: self._push_note_to_issue(n))
                actions.addWidget(push_btn)

            actions.addStretch(1)
            del_btn = self._small_btn("✕", lambda _=False, nid=note["id"]: self._delete_dev_note(nid))
            actions.addWidget(del_btn)
            vl.addLayout(actions)
            self.aux_layout.addWidget(card)
        self.aux_layout.addStretch(1)

    def _toggle_wish_filter_flag(self, flag: str) -> None:
        if flag == "ALL":
            self._wish_filter_flags.clear()
        elif flag in self._wish_filter_flags:
            self._wish_filter_flags.discard(flag)
        else:
            self._wish_filter_flags.add(flag)
        self.render_current_view()

    def _toggle_wish_filter_mode(self) -> None:
        self._wish_filter_mode = "and" if self._wish_filter_mode == "or" else "or"
        self.render_current_view()

    def _toggle_wish_flag(self, wid: str, flag: str) -> None:
        for item in self.state.setdefault("wish_items", []):
            if item["id"] == wid:
                cur = set(normalize_wish_flags(item.get("flags")))
                if flag in cur:
                    cur.discard(flag)
                else:
                    cur.add(flag)
                item["flags"] = normalize_wish_flags(list(cur))
                item["updated_at"] = utc_now_iso()
                self._commit_mutation()
                return

    def _toggle_wish_done(self, wid: str) -> None:
        for item in self.state.setdefault("wish_items", []):
            if item["id"] == wid:
                now = utc_now_iso()
                item["done_at"] = None if item.get("done_at") else now
                item["updated_at"] = now
                self._commit_mutation()
                return

    def _set_wish_tab(self, tab: str) -> None:
        self._wish_tab = tab
        self.render_current_view()

    def _set_wish_history_month(self, ym: str) -> None:
        self._wish_history_month = ym
        self.render_current_view()

    def _toggle_wish_share_include_done(self, checked: bool) -> None:
        self._wish_share_include_done = bool(checked)
        self.render_current_view()

    def _filtered_share_wishes(self) -> list[dict[str, Any]]:
        w_parts = partition_wishes(self.state.setdefault("wish_items", []), tz_name=self._tz())
        base = w_parts["active_only"] + w_parts["history"] if self._wish_share_include_done else w_parts["active_only"]
        return [w for w in base if matches_wish_filter(w, self._wish_filter_flags, self._wish_filter_mode)]

    def _wish_scope_label(self) -> str:
        filt = normalize_wish_flags(list(self._wish_filter_flags))
        if not filt:
            return "Wszystkie"
        return (" + " if self._wish_filter_mode == "and" else ", ").join(filt)

    def _build_wish_share_card(
        self,
        items: list[dict[str, Any]],
        page_idx: int = 1,
        total_pages: int = 1,
        fixed_width: int | None = None,
        total_count: int | None = None,
    ) -> QFrame:
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background: #14171c; border: 1px solid #3b4450; border-radius: 7px; }}"
        )
        if fixed_width is not None:
            card.setFixedWidth(fixed_width)
        vl = QVBoxLayout(card)
        vl.setContentsMargins(9, 7, 9, 7)
        vl.setSpacing(2)

        today_lbl = today_in_tz(self._tz()).strftime("%d.%m.%Y")
        shown_total = len(items) if total_count is None else total_count
        page_suffix = f" · str. {page_idx}/{total_pages}" if total_pages > 1 else ""
        hdr_row = QHBoxLayout()
        hdr_lbl = QLabel(f"WISH · {self._wish_scope_label()} ({shown_total}){page_suffix}")
        hdr_lbl.setStyleSheet(f"color: {WISH_ACCENT}; font-size: 10px; font-weight: 700; border: none; background: transparent;")
        date_lbl = QLabel(today_lbl)
        date_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 9.5px; border: none; background: transparent;")
        hdr_row.addWidget(hdr_lbl, 1)
        hdr_row.addWidget(date_lbl, 0)
        vl.addLayout(hdr_row)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"background: {BORDER_SUBTLE}; max-height: 1px; border: none;")
        vl.addWidget(sep)

        for item in items:
            is_done = bool(item.get("done_at"))
            row_hl = QHBoxLayout()
            row_hl.setContentsMargins(0, 1, 0, 1)
            row_hl.setSpacing(5)

            box_lbl = QLabel("☑" if is_done else "☐")
            box_lbl.setFixedWidth(13)
            box_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            box_lbl.setStyleSheet(
                f"color: {DONE_COLOR if is_done else TEXT_MUTED}; font-size: 10.5px; border: none; background: transparent;"
            )
            row_hl.addWidget(box_lbl, 0)

            txt_lbl = QLabel(item["text"])
            txt_lbl.setTextFormat(Qt.TextFormat.PlainText)
            txt_lbl.setWordWrap(True)
            txt_lbl.setStyleSheet(
                f"color: {DONE_COLOR if is_done else TEXT_PRIMARY}; font-size: 10.5px; border: none; background: transparent;"
                + (" text-decoration: line-through;" if is_done else "")
            )
            row_hl.addWidget(txt_lbl, 1)

            fl = normalize_wish_flags(item.get("flags"))
            if fl:
                parts_html = " ".join(
                    f"<span style='color:{WISH_FLAG_COLORS.get(f, WISH_ACCENT)};font-weight:700'>{f}</span>"
                    for f in fl
                )
                fl_lbl = QLabel(parts_html)
                fl_lbl.setTextFormat(Qt.TextFormat.RichText)
                fl_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
                fl_lbl.setStyleSheet("font-size: 9.5px; border: none; background: transparent;")
                row_hl.addWidget(fl_lbl, 0)

            vl.addLayout(row_hl)

        if not items:
            empty = QLabel("Brak marzeń pasujących do filtra.")
            empty.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px; border: none; background: transparent; padding: 4px 0;")
            vl.addWidget(empty)
        return card

    def _copy_wish_share_text(self) -> None:
        text = format_wish_share_text(
            self.state.setdefault("wish_items", []),
            selected_flags=self._wish_filter_flags,
            mode=self._wish_filter_mode,
            include_done=self._wish_share_include_done,
            today=today_in_tz(self._tz()),
            tz_name=self._tz(),
        )
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
            self._show_feedback("Skopiowano listę WISH jako tekst")

    def _copy_wish_share_image(self) -> None:
        items = self._filtered_share_wishes()
        if not items:
            self._show_feedback("Brak marzeń do skopiowania", error=True)
            return
        card = self._build_wish_share_card(items, fixed_width=360, total_count=len(items))
        card.ensurePolished()
        if card.layout() is not None:
            card.layout().activate()
        card.resize(360, max(card.sizeHint().height(), card.minimumSizeHint().height()))
        pix = card.grab()
        cb = QApplication.clipboard()
        if cb is not None and not pix.isNull():
            cb.setPixmap(pix)
            self._show_feedback("Skopiowano obraz WISH do schowka (Ctrl+V)")

    def _save_wish_share_pngs(self) -> None:
        items = self._filtered_share_wishes()
        if not items:
            self._show_feedback("Brak marzeń do zapisania", error=True)
            return
        slug = "-".join(normalize_wish_flags(list(self._wish_filter_flags))) or "all"
        default_name = f"wish-{slug}-{today_in_tz(self._tz()).isoformat()}.png"
        path_str, _ = QFileDialog.getSaveFileName(None, "Zapisz kompaktową listę WISH (PNG)", default_name, "PNG (*.png)")
        if not path_str:
            return
        out_path = Path(path_str)
        if out_path.suffix.lower() != ".png":
            out_path = out_path.with_suffix(".png")
        page_size = 24
        pages = [items[i : i + page_size] for i in range(0, len(items), page_size)]
        saved_count = 0
        for idx, chunk in enumerate(pages, start=1):
            card = self._build_wish_share_card(
                chunk,
                page_idx=idx,
                total_pages=len(pages),
                fixed_width=400,
                total_count=len(items),
            )
            card.ensurePolished()
            if card.layout() is not None:
                card.layout().activate()
            card.resize(400, max(card.sizeHint().height(), card.minimumSizeHint().height()))
            pix = card.grab()
            target = out_path if len(pages) == 1 else out_path.with_name(f"{out_path.stem}-{idx}.png")
            if pix.save(str(target), "PNG"):
                saved_count += 1
        self._show_feedback(f"Zapisano {saved_count} plik(i) PNG")

    def _render_wish_view(self) -> None:
        _clear_layout(self.aux_layout)
        w_parts = partition_wishes(self.state.setdefault("wish_items", []), tz_name=self._tz())
        hdr = QLabel("LISTA MARZEŃ (WISH)")
        hdr.setStyleSheet(f"color: {WISH_ACCENT}; font-size: 10px; font-weight: 700; letter-spacing: 1px;")
        self.aux_layout.addWidget(hdr)

        # Sub-tabs: Aktywne / Historia / Kompakt (Issue #21)
        tab_row = QHBoxLayout()
        tab_row.setSpacing(4)
        hist_count = len([w for w in w_parts["history"] if matches_wish_filter(w, self._wish_filter_flags, self._wish_filter_mode)])
        act_count = len([w for w in w_parts["active_only"] if matches_wish_filter(w, self._wish_filter_flags, self._wish_filter_mode)])
        for tkey, tlabel in (
            ("active", f"Aktywne ({act_count})"),
            ("history", f"Historia ({hist_count})"),
            ("share", "Kompakt / Share"),
        ):
            is_cur = self._wish_tab == tkey
            tb = QPushButton(tlabel)
            tb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            tb.setCursor(Qt.CursorShape.PointingHandCursor)
            tb.setStyleSheet(
                f"QPushButton {{ background: {'rgba(227, 179, 65, 0.16)' if is_cur else BG_PANEL}; "
                f"color: {WISH_ACCENT if is_cur else TEXT_MUTED}; "
                f"border: 1px solid {WISH_ACCENT if is_cur else BORDER_SUBTLE}; "
                "border-radius: 5px; padding: 3px 6px; font-size: 10px; font-weight: 700; }}"
            )
            tb.clicked.connect(lambda _=False, k=tkey: self._set_wish_tab(k))
            tab_row.addWidget(tb, 1)
        self.aux_layout.addLayout(tab_row)

        # Compact filter bar for P/M/S/G + LUB/I mode (Issue #17)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(4)
        all_active = len(self._wish_filter_flags) == 0
        all_btn = QPushButton("Wszystkie")
        all_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        all_btn.setStyleSheet(
            f"QPushButton {{ background: {'rgba(227, 179, 65, 0.16)' if all_active else 'transparent'}; "
            f"color: {WISH_ACCENT if all_active else TEXT_MUTED}; "
            f"border: 1px solid {WISH_ACCENT if all_active else BORDER_SUBTLE}; "
            "border-radius: 4px; padding: 2px 6px; font-size: 10px; font-weight: 600; }}"
        )
        all_btn.clicked.connect(lambda: self._toggle_wish_filter_flag("ALL"))
        filter_row.addWidget(all_btn)

        for flag in WISH_FLAGS:
            fb = QPushButton(flag)
            fb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            fb.setCursor(Qt.CursorShape.PointingHandCursor)
            fb.setStyleSheet(_wish_flag_btn_style(flag, flag in self._wish_filter_flags))
            fb.clicked.connect(lambda _=False, f=flag: self._toggle_wish_filter_flag(f))
            filter_row.addWidget(fb)

        if len(self._wish_filter_flags) >= 2:
            mode_lbl = "LUB" if self._wish_filter_mode == "or" else "I"
            mode_btn = QPushButton(mode_lbl)
            mode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            mode_btn.setToolTip("Przełącz tryb łączenia filtrów: LUB (dowolna) / I (wszystkie wybrane)")
            mode_btn.setStyleSheet(
                f"QPushButton {{ background: {'rgba(227, 179, 65, 0.22)' if self._wish_filter_mode == 'and' else BG_PANEL}; "
                f"color: {TEXT_PRIMARY}; border: 1px solid {WISH_ACCENT if self._wish_filter_mode == 'and' else BORDER_SUBTLE}; "
                "border-radius: 4px; padding: 2px 6px; font-size: 10px; font-weight: 700; }}"
            )
            mode_btn.clicked.connect(self._toggle_wish_filter_mode)
            filter_row.addWidget(mode_btn)

        filter_row.addStretch(1)
        self.aux_layout.addLayout(filter_row)

        if self._wish_tab == "share":
            tools = QHBoxLayout()
            tools.setSpacing(4)
            inc_cb = QCheckBox("Zrealizowane")
            inc_cb.setChecked(self._wish_share_include_done)
            inc_cb.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px;")
            inc_cb.toggled.connect(self._toggle_wish_share_include_done)
            tools.addWidget(inc_cb)
            tools.addStretch(1)
            tools.addWidget(self._small_btn("Tekst", self._copy_wish_share_text))
            tools.addWidget(self._small_btn("Kopiuj PNG", self._copy_wish_share_image))
            tools.addWidget(self._small_btn("Zapisz PNG", self._save_wish_share_pngs))
            self.aux_layout.addLayout(tools)

            share_items = self._filtered_share_wishes()
            self.aux_layout.addWidget(self._build_wish_share_card(share_items))
            self.aux_layout.addStretch(1)
            return

        if self._wish_tab == "history":
            filtered_groups: list[tuple[str, list[dict[str, Any]]]] = []
            for ym, group_items in w_parts["history_by_month"]:
                matched = [w for w in group_items if matches_wish_filter(w, self._wish_filter_flags, self._wish_filter_mode)]
                if matched:
                    filtered_groups.append((ym, matched))

            if self._wish_history_month != "ALL" and not any(ym == self._wish_history_month for ym, _ in filtered_groups):
                self._wish_history_month = "ALL"

            if len(filtered_groups) > 1:
                mrow = QHBoxLayout()
                mrow.setSpacing(4)
                for mkey, mlabel in [("ALL", "Wszystkie")] + [(ym, format_month_label(ym)) for ym, _ in filtered_groups]:
                    is_sel = self._wish_history_month == mkey
                    mb = QPushButton(mlabel)
                    mb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    mb.setCursor(Qt.CursorShape.PointingHandCursor)
                    mb.setStyleSheet(
                        f"QPushButton {{ background: {'rgba(227, 179, 65, 0.16)' if is_sel else 'transparent'}; "
                        f"color: {WISH_ACCENT if is_sel else TEXT_MUTED}; "
                        f"border: 1px solid {WISH_ACCENT if is_sel else BORDER_SUBTLE}; "
                        "border-radius: 4px; padding: 1px 5px; font-size: 9.5px; font-weight: 600; }}"
                    )
                    mb.clicked.connect(lambda _=False, mk=mkey: self._set_wish_history_month(mk))
                    mrow.addWidget(mb)
                mrow.addStretch(1)
                self.aux_layout.addLayout(mrow)

            visible_groups = [
                (ym, items)
                for ym, items in filtered_groups
                if self._wish_history_month == "ALL" or ym == self._wish_history_month
            ]
            if not visible_groups:
                empty = QLabel("Brak zrealizowanych marzeń dla wybranego filtra.")
                empty.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; padding: 8px 0;")
                empty.setWordWrap(True)
                self.aux_layout.addWidget(empty)
            for ym, group_items in visible_groups:
                gcard = QFrame()
                gcard.setStyleSheet(f"QFrame {{ background: {BG_PANEL}; border: 1px solid {BORDER_SUBTLE}; border-radius: 6px; }}")
                gvl = QVBoxLayout(gcard)
                gvl.setContentsMargins(8, 6, 8, 6)
                gvl.setSpacing(4)
                ghdr = QLabel(f"{format_month_label(ym)} ({len(group_items)})")
                ghdr.setStyleSheet(f"color: {WISH_ACCENT}; font-size: 10.5px; font-weight: 700; border: none;")
                gvl.addWidget(ghdr)
                for item in group_items:
                    rh = QHBoxLayout()
                    rh.setSpacing(5)
                    d_obj = iso_to_local_date(item.get("done_at"), self._tz())
                    d_lbl = QLabel(d_obj.strftime("%d.%m") if d_obj else "—")
                    d_lbl.setFixedWidth(34)
                    d_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px; border: none;")
                    rh.addWidget(d_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

                    t_lbl = QLabel(item["text"])
                    t_lbl.setTextFormat(Qt.TextFormat.PlainText)
                    t_lbl.setWordWrap(True)
                    t_lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 11px; border: none;")
                    rh.addWidget(t_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

                    fl = normalize_wish_flags(item.get("flags"))
                    if fl:
                        parts_html = " ".join(
                            f"<span style='color:{WISH_FLAG_COLORS.get(f, WISH_ACCENT)};font-weight:700'>{f}</span>"
                            for f in fl
                        )
                        fl_lbl = QLabel(parts_html)
                        fl_lbl.setTextFormat(Qt.TextFormat.RichText)
                        fl_lbl.setStyleSheet("font-size: 9.5px; border: none;")
                        rh.addWidget(fl_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

                    rb = self._small_btn("↩", lambda _=False, wid=item["id"]: self._toggle_wish_done(wid))
                    rb.setToolTip("Przywróć do aktywnych marzeń")
                    rh.addWidget(rb, 0, Qt.AlignmentFlag.AlignVCenter)
                    gvl.addLayout(rh)
                self.aux_layout.addWidget(gcard)
            self.aux_layout.addStretch(1)
            return

        # Default sub-tab: active (+ done today crossed out)
        all_wishes = w_parts["active_view"]
        wishes = [w for w in all_wishes if matches_wish_filter(w, self._wish_filter_flags, self._wish_filter_mode)]
        if not wishes:
            msg = (
                "Brak marzeń pasujących do wybranego filtra."
                if all_wishes and self._wish_filter_flags
                else "Brak aktywnych marzeń. Wpisz poniżej albo użyj: +w <treść> #PM"
            )
            empty = QLabel(msg)
            empty.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; padding: 8px 0;")
            empty.setWordWrap(True)
            self.aux_layout.addWidget(empty)

        if not hasattr(self, "_checkbox_x_icon"):
            self._checkbox_x_icon = _make_checkbox_x_icon("#7cc593")

        for item in wishes:
            is_done = bool(item.get("done_at"))
            card = QFrame()
            card.setStyleSheet(f"QFrame {{ background: {BG_PANEL}; border: 1px solid {BORDER_SUBTLE}; border-radius: 6px; }}")
            vl = QVBoxLayout(card)
            vl.setContentsMargins(8, 6, 6, 5)
            vl.setSpacing(4)

            top = QHBoxLayout()
            top.setSpacing(6)

            chk_btn = QPushButton()
            chk_btn.setFixedSize(16, 16)
            chk_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            chk_btn.setToolTip("Cofnij realizację" if is_done else "Oznacz marzenie jako zrealizowane")
            if is_done:
                chk_btn.setIcon(self._checkbox_x_icon)
                chk_btn.setIconSize(QSize(10, 10))
                chk_btn.setStyleSheet(
                    f"QPushButton {{ background: rgba(70, 109, 83, 0.30); border: 1.5px solid {DONE_COLOR}; "
                    "border-radius: 3px; padding: 0px; }}"
                    "QPushButton:hover { background: rgba(70, 109, 83, 0.45); }"
                )
            else:
                chk_btn.setStyleSheet(
                    "QPushButton { background: transparent; border: 1.5px solid #4d5661; "
                    "border-radius: 3px; padding: 0px; }"
                    f"QPushButton:hover {{ border-color: {WISH_ACCENT}; background: rgba(227, 179, 65, 0.14); }}"
                )
            chk_btn.clicked.connect(lambda _=False, wid=item["id"]: self._toggle_wish_done(wid))
            top.addWidget(chk_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            lbl = DoubleClickLabel(item["text"])
            lbl.setWordWrap(True)
            lbl.setCursor(Qt.CursorShape.IBeamCursor)
            lbl.setToolTip("Kliknij dwukrotnie, aby edytować")
            lbl.setStyleSheet(
                f"color: {DONE_COLOR if is_done else TEXT_PRIMARY}; font-size: 12px; border: none; background: transparent;"
                + (" text-decoration: line-through;" if is_done else "")
            )
            lbl.double_clicked.connect(lambda wid=item["id"]: self._edit_wish_item(wid))
            top.addWidget(lbl, 1, Qt.AlignmentFlag.AlignVCenter)

            edit_btn = self._small_btn("✎", lambda _=False, wid=item["id"]: self._edit_wish_item(wid))
            edit_btn.setToolTip("Edytuj")
            top.addWidget(edit_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            del_btn = self._small_btn("✕", lambda _=False, wid=item["id"]: self._delete_wish_item(wid))
            del_btn.setToolTip("Usuń")
            top.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            vl.addLayout(top)

            flags_set = set(normalize_wish_flags(item.get("flags")))
            pill_row = QHBoxLayout()
            pill_row.setSpacing(4)
            for flag in WISH_FLAGS:
                pbtn = QPushButton(flag)
                pbtn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                pbtn.setCursor(Qt.CursorShape.PointingHandCursor)
                pbtn.setToolTip(f"Przełącz flagę {flag}")
                pbtn.setStyleSheet(_wish_flag_btn_style(flag, flag in flags_set, compact=True))
                pbtn.clicked.connect(lambda _=False, wid=item["id"], f=flag: self._toggle_wish_flag(wid, f))
                pill_row.addWidget(pbtn)
            pill_row.addStretch(1)
            vl.addLayout(pill_row)

            self.aux_layout.addWidget(card)
        self.aux_layout.addStretch(1)

    def _render_history_view(self) -> None:
        _clear_layout(self.aux_layout)
        title = "HISTORIA"
        if self._history_filter:
            title += f" (filtr: {self._history_filter})"
        hdr = QLabel(title)
        hdr.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 10px; font-weight: 700; letter-spacing: 1px;")
        self.aux_layout.addWidget(hdr)

        filtered = self._history_tasks
        if self._history_filter:
            needle = self._history_filter.lower()
            filtered = [
                t for t in filtered
                if needle in t["text"].lower() or needle in t["list"].lower()
            ]
        if not filtered:
            empty = QLabel("Pusto.")
            empty.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")
            self.aux_layout.addWidget(empty)
        for idx, task in enumerate(filtered, start=1):
            row = QFrame()
            row.setStyleSheet(f"QFrame {{ background: {BG_PANEL}; border-radius: 5px; }}")
            hl = QHBoxLayout(row)
            hl.setContentsMargins(6, 4, 6, 4)
            color = EPAM_ACCENT if task["list"] == "EPAM" else PRIV_ACCENT
            lbl = QLabel(f"<span style='color:{color};font-weight:700'>{idx}. {task['list']}</span> {task['text']}")
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; border: none;")
            hl.addWidget(lbl, 1, Qt.AlignmentFlag.AlignVCenter)
            restore_btn = self._small_btn("↩ przywróć", lambda _=False, tid=task["id"]: self._restore_task_by_id(tid))
            hl.addWidget(restore_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self.aux_layout.addWidget(row)
        self.aux_layout.addStretch(1)

    def _render_help_view(self) -> None:
        _clear_layout(self.aux_layout)
        hdr = QLabel("KOMENDY I SKRÓTY")
        hdr.setStyleSheet(f"color: {EPAM_ACCENT}; font-size: 10px; font-weight: 700; letter-spacing: 1px;")
        self.aux_layout.addWidget(hdr)
        lines = [
            "Mysz: kwadratowy checkbox = zrobione, dwuklik na tekst = edycja / powtarzanie",
            "+e <treść> [@termin] [!] — dodaj do EPAM (! = push na Android)",
            "+p <treść> [@termin] [!] — dodaj do PRIV (aliasy: +, dodaj)",
            "+d <treść> — dodaj notatkę rozwojową DEV",
            "+w <treść> [#P/#M/#PM] — dodaj marzenie do WISH z opcjonalnymi flagami",
            "ok <nr> (lub <nr> ok) — przekreśl / cofnij ukończenie",
            "przyp <nr> (lub <nr> przyp) — włącz / wyłącz push",
            "Komendy z numerem działają w obu kolejnościach (np. 4 ok, 4 usun)",
            "prio <nr1> <nr2> — zamień dwa zadania miejscami",
            "up <nr> / down <nr> — przesuń w sekcji",
            "termin <nr> <@termin|brak> — ustaw lub usuń termin",
            "edytuj <nr> <treść> [@termin] [!] — edytuj zadanie",
            "przenies <nr> <epam|priv|dev> — przenieś między listami / do DEV",
            "usun <nr> — usuń zadanie",
            "dev | wish | log | lista | ustawienia | pomoc",
            "W zakładce DEV / WISH: sam tekst lub + <treść> dodaje element",
            "szukaj <tekst> — filtruj Historię",
            "przywroc <nr> — przywróć z Historii",
        ]
        for line in lines:
            lbl = QLabel(line)
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 11px;")
            self.aux_layout.addWidget(lbl)
        self.aux_layout.addStretch(1)

    def _small_btn(self, text: str, slot: Any) -> QPushButton:
        btn = QPushButton(text)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            f"""
            QPushButton {{
                background: #252b34;
                color: {TEXT_MUTED};
                border: 1px solid {BORDER_SUBTLE};
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 10px;
            }}
            QPushButton:hover {{ color: {TEXT_PRIMARY}; border-color: {EPAM_ACCENT}; }}
            QPushButton:disabled {{ color: #6f7a88; border-color: {BORDER_SUBTLE}; }}
            """
        )
        btn.clicked.connect(slot)
        return btn

    # Actions
    def _on_command_submit(self) -> None:
        raw = self.cmd_input.text()
        self.cmd_input.clear()
        stripped = raw.strip()
        if not stripped:
            return
        parsed = parse_command(stripped, today=today_in_tz(self._tz()))
        act = parsed.action
        args = parsed.args

        # When inside DEV view, plain text and `+` / `dodaj` should create DEV notes (never PRIV tasks).
        if self._current_view == "dev":
            first_token = stripped.split(maxsplit=1)[0].lower()
            if act == "add" and first_token in ("+", "dodaj"):
                rest = stripped.split(maxsplit=1)[1].strip() if " " in stripped else ""
                body = capitalize_first(rest)
                if body:
                    self.state["dev_notes"].append(make_dev_note(body))
                    self._commit_mutation()
                return
            if act == "error" and str(args.get("message", "")).startswith("Nieznana komenda:"):
                self.state["dev_notes"].append(make_dev_note(capitalize_first(stripped)))
                self._commit_mutation()
                return

        # When inside WISH view, plain text and `+` / `dodaj` create WISH items (never PRIV tasks).
        if self._current_view == "wish":
            first_token = stripped.split(maxsplit=1)[0].lower()
            if act == "add" and first_token in ("+", "dodaj"):
                rest = stripped.split(maxsplit=1)[1].strip() if " " in stripped else ""
                body_raw, flags = extract_wish_flags_from_text(rest)
                body = capitalize_first(body_raw)
                if body:
                    merged_flags = normalize_wish_flags(flags or list(self._wish_filter_flags))
                    self.state.setdefault("wish_items", []).append(make_wish_item(body, flags=merged_flags))
                    self._wish_tab = "active"
                    self._commit_mutation()
                return
            if act == "error" and str(args.get("message", "")).startswith("Nieznana komenda:"):
                body_raw, flags = extract_wish_flags_from_text(stripped)
                body = capitalize_first(body_raw)
                if body:
                    merged_flags = normalize_wish_flags(flags or list(self._wish_filter_flags))
                    self.state.setdefault("wish_items", []).append(make_wish_item(body, flags=merged_flags))
                    self._wish_tab = "active"
                    self._commit_mutation()
                return

        if act == "empty":
            return
        if act == "error":
            self._show_feedback(args["message"], error=True)
            return
        if act == "help":
            self.show_help_view()
            return
        if act == "history":
            self._history_filter = ""
            self.show_history_view()
            return
        if act == "list":
            self.show_list_view()
            return
        if act == "dev":
            self.show_dev_view()
            return
        if act == "wish":
            self.show_wish_view()
            return
        if act == "settings":
            self.open_settings_dialog()
            return
        if act == "search":
            self._history_filter = args["query"]
            self.show_history_view()
            return
        if act == "add":
            task = make_task(args["list"], args["text"], args["deadline"], remind=args["remind"])
            insert_task_respecting_order(self.state["tasks"], task)
            self._current_view = "list"
            self._commit_mutation()
            return
        if act == "add_dev":
            self.state["dev_notes"].append(make_dev_note(args["text"]))
            self._current_view = "dev"
            self._commit_mutation()
            return
        if act == "add_wish":
            self.state.setdefault("wish_items", []).append(
                make_wish_item(args["text"], flags=args.get("flags"))
            )
            self._current_view = "wish"
            self._wish_tab = "active"
            self._commit_mutation()
            return
        if act == "restore":
            idx = args["index"]
            if idx > len(self._history_tasks):
                self._show_feedback("Brak takiego numeru w Historii", error=True)
                return
            self._restore_task_by_id(self._history_tasks[idx - 1]["id"])
            return

        if act in ("done", "toggle_remind", "deadline", "edit", "move_list", "delete", "move_rel"):
            task = self._get_visible_task(args["index"])
            if task is None:
                return
            now = utc_now_iso()
            if act == "done":
                handle_recurring_toggle_done(self.state, task, now_iso=now)
            elif act == "toggle_remind":
                task["remind"] = not bool(task.get("remind"))
                task["updated_at"] = now
                self._show_feedback("Przypomnienie push: WŁ." if task["remind"] else "Przypomnienie push: WYŁ.")
            elif act == "deadline":
                task["deadline"] = args["deadline"]
                task["updated_at"] = now
            elif act == "edit":
                task["text"] = args["text"]
                if args["update_deadline"]:
                    task["deadline"] = args["deadline"]
                if args["update_remind"]:
                    task["remind"] = args["remind"]
                task["updated_at"] = now
            elif act == "move_list":
                if args["list"] == "DEV":
                    task["deleted_at"] = now
                    task["updated_at"] = now
                    self.state["dev_notes"].append(make_dev_note(task["text"]))
                    self._current_view = "dev"
                    self._show_feedback("Przeniesiono zadanie do zakładki DEV")
                else:
                    task["list"] = args["list"]
                    task["order"] = None
                    task["updated_at"] = now
            elif act == "delete":
                task["deleted_at"] = now
                task["updated_at"] = now
            elif act == "move_rel":
                if not move_task_relative(self.state["tasks"], task, args["delta"]):
                    self._show_feedback("Nie można przesunąć dalej", error=True)
                    return
            self._commit_mutation()
            return

        if act == "swap":
            t1 = self._get_visible_task(args["index1"])
            t2 = self._get_visible_task(args["index2"])
            if t1 is None or t2 is None:
                return
            if not is_task_visible_active(t1) or not is_task_visible_active(t2):
                self._show_feedback("Można zamieniać tylko aktywne zadania", error=True)
                return
            swap_tasks(self.state["tasks"], t1, t2)
            self._commit_mutation()

    def _get_visible_task(self, idx: int) -> dict[str, Any] | None:
        if 1 <= idx <= len(self._visible_tasks):
            return self._visible_tasks[idx - 1]
        self._show_feedback(f"Brak zadania nr {idx}", error=True)
        return None

    def _toggle_task_done_by_id(self, tid: str) -> None:
        for task in self.state["tasks"]:
            if task["id"] == tid:
                handle_recurring_toggle_done(self.state, task, now_iso=utc_now_iso())
                self._commit_mutation()
                return

    def _open_task_edit_dialog(self, tid: str) -> None:
        snapshot = next((t for t in self.state["tasks"] if t["id"] == tid and not t.get("deleted_at")), None)
        if snapshot is None:
            return
        dlg = TaskEditDialog(copy.deepcopy(snapshot), self._tz(), None)
        if int(self._exec_modal_dialog(dlg)) != int(QDialog.DialogCode.Accepted):
            return
        # Re-lookup live task dict after modal returns in case a background sync replaced self.state (Issue #15).
        task = next((t for t in self.state["tasks"] if t["id"] == tid and not t.get("deleted_at")), None)
        if task is None:
            return
        now = utc_now_iso()
        if dlg.result_action == "delete":
            task["deleted_at"] = now
            task["updated_at"] = now
            self._commit_mutation()
            return
        if dlg.result_action == "move_dev":
            task["deleted_at"] = now
            task["updated_at"] = now
            self.state["dev_notes"].append(make_dev_note(task["text"]))
            self._current_view = "dev"
            self._show_feedback("Przeniesiono zadanie do zakładki DEV")
            self._commit_mutation()
            return
        vals = dlg.values()
        if not vals["text"]:
            self._show_feedback("Treść zadania nie może być pusta", error=True)
            return
        if vals["list"] != task["list"]:
            task["list"] = vals["list"]
            task["order"] = None
        task["text"] = vals["text"]
        task["deadline"] = vals["deadline"]
        task["remind"] = vals["remind"]
        if vals["recurrence"] is not None:
            task["recurrence"] = vals["recurrence"]
        else:
            task.pop("recurrence", None)
        task["updated_at"] = now
        if task.get("done_at") and task.get("recurrence"):
            ensure_recurring_series(self.state)
        self._commit_mutation()

    def _toggle_remind_by_id(self, tid: str) -> None:
        for task in self.state["tasks"]:
            if task["id"] == tid:
                task["remind"] = not bool(task.get("remind"))
                task["updated_at"] = utc_now_iso()
                self._commit_mutation()
                return

    def _restore_task_by_id(self, tid: str) -> None:
        for task in self.state["tasks"]:
            if task["id"] == tid:
                task["done_at"] = None
                task["updated_at"] = utc_now_iso()
                self._current_view = "list"
                self._commit_mutation()
                return

    def _toggle_dev_done(self, nid: str) -> None:
        for note in self.state["dev_notes"]:
            if note["id"] == nid:
                now = utc_now_iso()
                note["done_at"] = None if note.get("done_at") else now
                note["updated_at"] = now
                if note.get("issue_number") and self.config.github_token:
                    target_state = "closed" if note["done_at"] else "open"
                    self.worker.request_set_issue_state(note["id"], int(note["issue_number"]), target_state)
                self._commit_mutation()
                return

    def _edit_dev_note(self, nid: str) -> None:
        snapshot = next((n for n in self.state["dev_notes"] if n["id"] == nid and not n.get("deleted_at")), None)
        if snapshot is None:
            return
        dlg = TextItemEditDialog("Edytuj notatkę DEV", snapshot["text"], None)
        if int(self._exec_modal_dialog(dlg)) != int(QDialog.DialogCode.Accepted):
            return
        # Re-lookup live note dict after modal returns (Issue #15).
        note = next((n for n in self.state["dev_notes"] if n["id"] == nid and not n.get("deleted_at")), None)
        if note is None:
            return
        now = utc_now_iso()
        if dlg.delete_requested:
            note["deleted_at"] = now
            note["updated_at"] = now
            self._commit_mutation()
            return
        txt = dlg.text_value()
        if not txt:
            self._show_feedback("Treść notatki nie może być pusta", error=True)
            return
        note["text"] = txt
        note["updated_at"] = now
        self._commit_mutation()

    def _delete_dev_note(self, nid: str) -> None:
        for note in self.state["dev_notes"]:
            if note["id"] == nid:
                now = utc_now_iso()
                note["deleted_at"] = now
                note["updated_at"] = now
                self._commit_mutation()
                return

    def _edit_wish_item(self, wid: str) -> None:
        wishes = self.state.setdefault("wish_items", [])
        snapshot = next((w for w in wishes if w["id"] == wid and not w.get("deleted_at")), None)
        if snapshot is None:
            return
        dlg = TextItemEditDialog(
            "Edytuj marzenie (WISH)",
            snapshot["text"],
            None,
            wish_flags=normalize_wish_flags(snapshot.get("flags")),
        )
        if int(self._exec_modal_dialog(dlg)) != int(QDialog.DialogCode.Accepted):
            return
        # Re-lookup live wish dict after modal returns (Issue #15).
        item = next((w for w in self.state.setdefault("wish_items", []) if w["id"] == wid and not w.get("deleted_at")), None)
        if item is None:
            return
        now = utc_now_iso()
        if dlg.delete_requested:
            item["deleted_at"] = now
            item["updated_at"] = now
            self._commit_mutation()
            return
        txt = dlg.text_value()
        if not txt:
            self._show_feedback("Treść nie może być pusta", error=True)
            return
        item["text"] = txt
        item["flags"] = dlg.flags_value()
        item["updated_at"] = now
        self._commit_mutation()

    def _delete_wish_item(self, wid: str) -> None:
        for item in self.state.setdefault("wish_items", []):
            if item["id"] == wid:
                now = utc_now_iso()
                item["deleted_at"] = now
                item["updated_at"] = now
                self._commit_mutation()
                return

    def _push_note_to_issue(self, note: dict[str, Any]) -> None:
        if not self.config.github_token:
            self._show_feedback("Ustaw GitHub PAT w Ustawieniach", error=True)
            return
        if note["id"] in self._pending_issue_note_ids or note.get("issue_number"):
            return
        self._pending_issue_note_ids.add(note["id"])
        self._show_feedback("Tworzę GitHub Issue...")
        title = capitalize_first(note["text"])[:80]
        body = f"{note['text']}\n\n---\n_Wysłane z Task Organizer Desktop v{__version__}_"
        self.worker.request_create_issue(note["id"], title, body)
        self.render_current_view()

    def open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self.config, self.state.get("settings") or {}, None)
        if int(self._exec_modal_dialog(dlg)) != int(QDialog.DialogCode.Accepted):
            return
        token, gist_id, repo, screen_name, remind_hours, tz_name = dlg.values()
        old_screen = self.config.screen_name
        self.config.github_token = token
        self.config.gist_id = gist_id
        self.config.github_repo = repo
        self.config.update_repo = repo
        self.config.screen_name = screen_name
        if old_screen != screen_name:
            self.config.x = None
            self.config.y = None
        save_config(self.config)
        self.worker.update_config(self.config)

        self.state.setdefault("wish_items", [])
        st_set = self.state.setdefault("settings", {})
        st_set["remind_hours"] = remind_hours
        st_set["timezone"] = tz_name
        st_set["settings_updated_at"] = utc_now_iso()
        self.restore_position(initial=False)
        self._commit_mutation()

    def _toggle_autostart(self, checked: bool) -> None:
        ok, msg = _set_autostart(checked)
        self._show_feedback(msg, error=not ok)
        if not ok and hasattr(self, "act_autostart"):
            self.act_autostart.setChecked(_is_autostart_enabled())

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._toggle_tray_visibility()

    def _toggle_tray_visibility(self) -> None:
        if self._hidden_to_tray or not self.isVisible():
            self._hidden_to_tray = False
            self.show()
            self.raise_()
            self.activateWindow()
            self.ensure_topmost()
        else:
            self.hide_to_tray()

    def hide_to_tray(self) -> None:
        self._hidden_to_tray = True
        self.hide()

    def closeEvent(self, event: QEvent) -> None:
        if not self._quitting:
            event.ignore()
            self.hide_to_tray()

    def force_quit(self) -> None:
        """Stop timers, flush any pending save, hide tray, stop HTTP thread cleanly, exit process."""
        if self._quitting:
            return
        self._quitting = True
        for timer in (self._sync_timer, self._topmost_timer, self._screen_timer, self._midnight_timer):
            timer.stop()
        self.tray.hide()
        flush = self._dirty_save and self.config.is_configured
        self.worker.stop(flush_save=flush)
        wait_ms = 3500 if flush else 1200
        if not self.worker.wait(wait_ms):
            self.worker.terminate()
            self.worker.wait(300)
        app = QApplication.instance()
        if app is not None:
            app.quit()


def main() -> int:
    if not _acquire_single_instance_mutex():
        return 0
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    win = TaskOrganizerWindow()
    win.show()
    win.ensure_topmost()
    exit_code = app.exec()
    os._exit(exit_code)
