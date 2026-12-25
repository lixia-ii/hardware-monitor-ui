"""主窗口: 实时显示 CPU/显卡温度、利用率、内存/显存占用、风扇转速与网速, 以及可选分组卡片和提示条。"""
import ctypes
from ctypes import wintypes as wt
import logging
import math
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import font, ttk
from typing import NamedTuple

from hwmonitor import paths, settings
from hwmonitor.core.history import TemperaturePeaks
from hwmonitor.core.runtime import RuntimeState
from hwmonitor.sensors.backend import WindowsBackend
from hwmonitor.core.collector import Collector
from hwmonitor.sensors import lhm, reading
from hwmonitor.system import autostart, deps, pawnio, tray, webserver
from hwmonitor.system.management_server import ManagementServer
from hwmonitor.system.webbridge import Bridge
from hwmonitor.ui.web_management import WebManagementMixin
from hwmonitor.ui import theme
from hwmonitor.ui.alerts_dialog import AlertsDialogMixin
from hwmonitor.ui.customize_dialog import CustomizeDialogMixin
from hwmonitor.ui.device_cards import DeviceCardsMixin
from hwmonitor.ui.dialogs import DialogMixin
from hwmonitor.ui.display import (DEVICE_TITLES, GROUP_NAMES, METRIC_NAMES, fmt_gb, fmt_rate, rpm_summary,
                                  short_cpu, short_gpu, temp_color, temp_summary)
from hwmonitor.ui.floating import FloatingWindowMixin, work_area
from hwmonitor.ui.history_dialog import HistoryDialogMixin
from hwmonitor.ui.info_window import InfoWindowMixin
from hwmonitor.ui.settings_dialog import SettingsDialogMixin
from hwmonitor.ui.theme import (BG, BORDER, CARD, CHIP_HOVER, ERR_BG, ERR_BORDER, FG, FIELD, INFO_BG, INFO_BORDER,
                                MUTED, OK_BG, OK_BORDER, ON_FG, RED, SUB, TEMP_OK, TEMP_WARM, TRACK, WARN_BG,
                                WARN_BORDER, set_icon)

# 提示条级别: (背景, 边框, 文字)
NOTICE_STYLES = {
    "success": (OK_BG, OK_BORDER, TEMP_OK),
    "info": (INFO_BG, INFO_BORDER, ON_FG),
    "warning": (WARN_BG, WARN_BORDER, TEMP_WARM),
    "error": (ERR_BG, ERR_BORDER, RED),
}


class WindowBounds(NamedTuple):
    width: int
    height: int
    x: int
    y: int

    def spec(self):
        return f"{self.width}x{self.height}+{self.x}+{self.y}"


class DesktopDisplay(NamedTuple):
    dpi: int
    work: tuple[int, int, int, int]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def desktop_display(bounds, hwnd=None):
    """读取同一台显示器的有效 DPI 和工作区，避开 Tk 缓存的屏幕尺寸与缩放。"""
    user = ctypes.windll.user32
    user.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user.MonitorFromWindow.restype = wt.HMONITOR
    window_monitor = user.MonitorFromWindow(hwnd, 0) if hwnd else None
    monitor = window_monitor
    if not monitor:
        x, y = (bounds.x, bounds.y) if bounds else (0, 0)
        w, h = (bounds.width, bounds.height) if bounds else (1, 1)
        rect = wt.RECT(x, y, x + w, y + h)
        user.MonitorFromRect.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD]
        user.MonitorFromRect.restype = wt.HMONITOR
        monitor = user.MonitorFromRect(ctypes.byref(rect), 1)  # 无交集时回主屏
    info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
    user.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MonitorInfo)]
    if not monitor or not user.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None  # RDP 正切换时可能暂时没有工作区，下次再读
    work = info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom
    if work[0] >= work[2] or work[1] >= work[3]:
        return None
    if window_monitor and hasattr(user, "GetDpiForWindow"):
        user.GetDpiForWindow.argtypes = [wt.HWND]
        user.GetDpiForWindow.restype = wt.UINT
        dpi = user.GetDpiForWindow(hwnd)
        if dpi:
            return DesktopDisplay(dpi, work)
    # 启动还没映射窗口、窗口在托盘里，或整窗掉出所有屏幕时，直接查目标显示器。
    try:
        get_dpi = ctypes.windll.shcore.GetDpiForMonitor
        get_dpi.argtypes = [wt.HMONITOR, ctypes.c_int, ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.UINT)]
        x_dpi, y_dpi = wt.UINT(), wt.UINT()
        if get_dpi(monitor, 0, ctypes.byref(x_dpi), ctypes.byref(y_dpi)) == 0 and x_dpi.value:
            return DesktopDisplay(x_dpi.value, work)
    except (AttributeError, OSError):
        pass
    return None


def _frame_space(dpi):
    user = ctypes.windll.user32
    if hasattr(user, "AdjustWindowRectExForDpi"):
        adjust = user.AdjustWindowRectExForDpi
        adjust.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD, wt.BOOL, wt.DWORD, wt.UINT]
        rect = wt.RECT()
        if adjust(ctypes.byref(rect), 0x00CF0000, False, 0, dpi):  # WS_OVERLAPPEDWINDOW
            return rect.right - rect.left, rect.bottom - rect.top
    return math.ceil(16 * dpi / 96), math.ceil(40 * dpi / 96)


def fit_window(bounds, work, minimum, frame, ratio=1.0):
    """缩放客户区并约束整窗（含标题栏和边框）；屏幕消失时把窗口放回工作区中央。"""
    left, top, right, bottom = work
    fw, fh = frame
    w = min(max(1, right - left - fw), max(minimum[0], round(bounds.width * ratio)))
    h = min(max(1, bottom - top - fh), max(minimum[1], round(bounds.height * ratio)))
    x, y = bounds.x, bounds.y
    if x >= right or y >= bottom or x + bounds.width + fw <= left or y + bounds.height + fh <= top:
        x, y = (left + right - w - fw) // 2, (top + bottom - h - fh) // 2
    return WindowBounds(w, h, max(left, min(x, right - w - fw)), max(top, min(y, bottom - h - fh)))


class MainWindow(WebManagementMixin, SettingsDialogMixin, CustomizeDialogMixin, HistoryDialogMixin, FloatingWindowMixin,
                 InfoWindowMixin, AlertsDialogMixin, DeviceCardsMixin, DialogMixin):
    """主窗口: CPU/显卡卡片、可选分组、提示条与底部工具栏; 各对话框和悬浮窗由混入类提供。"""

    def __init__(self):
        self.root = r = tk.Tk()
        # 开机自启 (计划任务带 --autostart) 时直接待在托盘, 不弹窗口
        self.hidden_start = "--autostart" in sys.argv
        if self.hidden_start:
            r.withdraw()
        self.settings = settings.load()
        self._ui_scale = self.settings["ui_scale"]  # 用户改界面缩放仍在下次启动后生效
        saved = self.settings.get("window")
        self._normal_bounds = WindowBounds(*(saved[k] for k in WindowBounds._fields)) if saved else None
        self._pending_bounds = None
        self._display_candidate = None
        self._next_display_check = 0.0
        self._geometry_job = None
        self._display = desktop_display(self._normal_bounds) or DesktopDisplay(
            round(float(r.tk.call("tk", "scaling")) * 72), (0, 0, r.winfo_screenwidth(), r.winfo_screenheight()))
        theme.use_font(self.settings["font_size"])
        theme.apply_scale(r, self._ui_scale, self._display.dpi)
        theme.apply_appearance(self.settings["appearance"])
        self.root.report_callback_exception = lambda *args: logging.getLogger(__name__).error("Tk callback failed", exc_info=args)
        self.pawnio_missing = False  # 用户暂不安装 PawnIO 时, 提示条常驻"安装"按钮
        self._pairing_notice = ""  # 网页管理端待使用的配对码, 有效期内常驻提示条
        self.data = None
        self.sensor_names = {}
        self.terminal_windows = {}
        self.status_msg = ("", 0.0)  # 临时消息与到期时间, 到期前盖过配对码和读取错误
        self._flash_level = "info"
        self._action = self.install_pawnio
        self.installing = False
        r.title("硬件监控")
        r.configure(bg=BG)
        r.resizable(True, True)
        self._theme_images = theme.apply_style(r)  # 自绘图片须保持引用
        set_icon(r)
        self._build_content()
        r.bind("<MouseWheel>", self._main_mousewheel, add="+")
        for key in ("Home", "End", "Prior", "Next"):
            r.bind(f"<{key}>", self._main_scroll_key, add="+")
        r.bind("<Button-3>", self._main_menu, add="+")

        r.protocol("WM_DELETE_WINDOW", self.close)
        self.splash = None
        if "--self-test" not in sys.argv:
            self._show_splash()

        # 托盘图标常驻; 点最小化时隐藏到托盘。托盘不可用 (极少见) 时保持普通的最小化和关闭即退出
        self.tray = tray.Tray(theme.ICON, "硬件监控")
        if self.tray.ok:
            # Tk 没有"最小化"事件, 只能监听 <Unmap>; 子控件的 Unmap 也会冒泡上来, 按 widget 过滤
            r.bind("<Unmap>", lambda e: e.widget is r and r.state() == "iconic" and r.withdraw())
        elif self.hidden_start:
            r.iconify()
        if "--self-test" not in sys.argv:
            threading.Thread(target=autostart.sync, daemon=True).start()
        self.gpu_sel = self.settings["gpu_id"]
        self.gpu_cur = None
        self.runtime = RuntimeState()
        self.runtime.load_alerts(paths.DATA / "alerts.sqlite3")
        self._seen_alert_revision = self.runtime.alert_revision
        self.history = self.runtime.history
        self.temp_peaks = TemperaturePeaks()
        self.recent_alerts = self.runtime.recent_alerts
        self.alert_engine = self.runtime.alert_engine
        # 硬件传感器在进程内读取 (LibreHardwareMonitorLib); 自检不打开硬件
        self.web = webserver.WebServer()
        self.management = ManagementServer()
        self.web_bridge = self.management.bridge = Bridge()
        self._management_firewall = None
        self._firewall = None
        self.collector = Collector(self.settings, web=self.web,
                                   backend=None if "--self-test" in sys.argv else WindowsBackend(lhm.Sensors()),
                                   login_state=paths.DATA / "tplink-login.json")
        self.collector.start()
        self._storage_notice = None
        self._apply_display()
        self._apply_web()
        if "--self-test" not in sys.argv:
            r.after(300, self.check_pawnio)
        self.float_win = None
        if self.settings["topmost"]:
            r.attributes("-topmost", True)
        self._restore_geometry()
        if self.settings.get("floating", {}).get("enabled"):
            self.show_floating()
        self._apply_management()
        r.bind("<Configure>", self._schedule_geometry_save, add="+")
        self.tick()

    def _build_content(self):
        r = self.root
        self.metric_blocks = {}
        self.metric_titles = {}
        self._chevron_glyphs = None
        # 底部工具栏 (提示条 + 按钮) 固定在窗口底部, 不随卡片滚动; 先 pack 才不会被卡片区挤掉
        self.footer = tk.Frame(r, bg=BG, padx="7p", pady="4p")
        self.footer.pack(side="bottom", fill="x")
        self.footer_line = tk.Frame(r, bg=BORDER, height=1)
        self.footer_line.pack(side="bottom", fill="x")
        self.viewport = tk.Frame(r, bg=BG)
        self.viewport.pack(fill="both", expand=True)
        self._wheel_remainder = 0
        self.main_canvas = tk.Canvas(self.viewport, bg=BG, highlightthickness=0,
                                     width="300p", height="300p", yscrollincrement=1)
        # 细滚动条浮在右侧留白上 (类似 Windows 11), 出现/消失时卡片宽度不变, 不会左右跳动
        self.main_scrollbar = ttk.Scrollbar(self.viewport, orient="vertical", style="Thin.Vertical.TScrollbar",
                                            command=self.main_canvas.yview)
        self.main_scrollbar.bind("<MouseWheel>", self._main_mousewheel)
        self.main_canvas.configure(yscrollcommand=self.main_scrollbar.set)
        self.main_canvas.pack(fill="both", expand=True)
        self.main_content = main = tk.Frame(self.main_canvas, bg=BG, padx="10p", pady="10p")
        self.main_window = self.main_canvas.create_window(0, 0, window=main, anchor="nw")
        self.main_canvas.bind("<Configure>", self._sync_main_scroll)
        main.bind("<Configure>", self._sync_main_scroll)

        self.values = {}
        self.bars = {}
        self._devices(main)

        # 网卡实时网速 (所有物理网卡之和): 只有两个数, 直接放在标题行右侧, 整张卡片只占一行
        self.net_box = self._card(main, GROUP_NAMES["network"])
        self.net_box.pack_forget()
        self.net_vals = self._rate_labels(self.net_box.head, "net_up", "net_down")
        self.net_hint = ""
        self._hide_net_tip = self._history_link(self.net_box.master, "network", lambda: self.net_hint)

        # 设备 (OpenWrt / 远程电脑): 每台设备一张卡片, 由 _render_routers 按需创建。
        # router_group 只是"设备"分组在 GROUP_NAMES 顺序里的占位, 本身从不显示; 排版见 _layout。
        self.router_group = tk.Frame(main, bg=BG)
        self.router_order = []
        self.router_widgets = {}

        self.case_box = self._card(main, "机箱风扇", collapse_key="case")

        # 水冷泵: 只有检测到时才显示, 插在机箱风扇下面
        self.pump_box = self._card(main, "水冷泵", collapse_key="pump")

        # 硬盘 / 内存 / 网卡各一项, 可点击标题收起或展开 (记住上次的状态)
        self.extra_boxes = {k: self._card(main, f"{label}温度", collapse_key=k)
                            for k, label in reading.EXTRA_LABELS.items()}
        # 可选分组卡片的末尾锚点, 分组按顺序插在它前面
        self.content_end = tk.Frame(main, bg=BG, height=0)
        self.content_end.pack(fill="x")

        # 提示条: 有消息才显示, 贴在卡片区底部 (底栏高度不变, 卡片不跟着跳); 按级别换配色;
        # 缺少 PawnIO 驱动或 pythonnet 时右侧带"安装"按钮
        self._notice_level = "error"
        self.notice = tk.Frame(self.viewport, bg=ERR_BG, padx="8p", pady="5p",
                               highlightthickness=1, highlightbackground=ERR_BORDER)
        self.notice.columnconfigure(0, weight=1)
        self.status = tk.Label(self.notice, text="", bg=ERR_BG, fg=RED, font=theme.font(9),
                               wraplength="120p", justify="left", anchor="w")
        self.status.grid(row=0, column=0, sticky="ew")
        self.action_btn = ttk.Button(self.notice, text="安装", style="Accent.TButton", width=7,  # 定宽, 切换文字时不跳
                                     command=lambda: self._action(), cursor="hand2")
        self.notice.bind("<Configure>", self._wrap_status)
        if self.installing:
            self.action_btn.state(["disabled"])
            self.action_btn.configure(text="安装中…")

        # 底栏: 无边框的图标按钮, 悬停才显示底色; 告警有未查看的新记录时图标带小红点
        self.btn_bar = tk.Frame(self.footer, bg=BG)
        self.btn_bar.pack(fill="x")
        icons = self.root.toolbar_icons

        def tool(text, icon, command):
            return ttk.Button(self.btn_bar, text=text, image=icons[icon], compound="left",
                              style="Toolbar.TButton", command=command, cursor="hand2", takefocus=False)
        self.info_btn = tool("硬件信息", "hardware", self.show_info)
        self.info_btn.pack(side="right")
        self.history_btn = tool("历史", "history", self.show_history)
        self.history_btn.pack(side="right", padx=(0, "2p"))
        self.alerts_btn = tool("告警", "alerts", self._open_alerts)
        self.alerts_btn.pack(side="right", padx=(0, "2p"))
        self._alert_badge = False
        tool("设置", "settings", self.show_settings).pack(side="left")
        # 可选分组: 没有数据就不显示。按此顺序排在底栏之前
        self.optional = [b if b is self.router_group else b.master for b in self._group_boxes()]
        self.shown = ()

    def _show_splash(self):
        """启动时整个窗口先盖一层纯色, 中间走进度条, 硬件传感器打开 (首份数据到达) 后再露出界面。
        打开要几秒且拿不到真实进度, 进度条按时间逐渐逼近 95%, 数据到了补满再撤掉。"""
        s = self.splash = tk.Frame(self.root, bg=BG)
        s.place(x=0, y=0, relwidth=1, relheight=1)
        s.lift()
        box = tk.Frame(s, bg=BG)
        box.place(relx=0.5, rely=0.45, anchor="center")
        track = tk.Frame(box, bg=TRACK, width=box.winfo_pixels("160p"), height=box.winfo_pixels("3p"))
        track.pack()
        tk.Label(box, text="加载中…", bg=BG, fg=SUB, font=theme.font(9)).pack(pady=("10p", 0))
        self._splash_fill = tk.Frame(track, bg=theme.SERIES_CPU)
        self._splash_start = time.monotonic()
        self._splash_step()

    def _splash_step(self):
        if not self.splash:
            return
        rel = 0.95 * (1 - math.exp(-(time.monotonic() - self._splash_start) / 2.5))
        self._splash_fill.place(x=0, y=0, relheight=1, relwidth=max(rel, 0.02))
        self._splash_job = self.root.after(30, self._splash_step)

    def _hide_splash(self):
        splash, self.splash = self.splash, None
        self.root.after_cancel(self._splash_job)
        self._splash_fill.place(x=0, y=0, relheight=1, relwidth=1)
        self.root.after(200, splash.destroy)  # 让补满的进度条停留一下

    def toggle_topmost(self):
        self.set_topmost(not self.settings["topmost"])

    def set_topmost(self, on):
        """主窗口置顶 (设置页开关和托盘菜单共用), 保存到设置。"""
        self.settings["topmost"] = on
        self._save_settings()
        self.root.attributes("-topmost", on)
        var = getattr(self, "_topmost_var", None)
        if var is not None:  # 设置窗里的开关跟随 (如从托盘菜单切换)
            var.set(on)
        # 已打开的设置、历史、硬件信息等窗口跟随, 免得被置顶的主窗口压在下面; 悬浮窗有自己的置顶选项
        def follow(widget):
            for child in widget.winfo_children():
                if isinstance(child, tk.Toplevel) and child is not self.float_win:
                    child.attributes("-topmost", on)
                    follow(child)
        follow(self.root)

    def check_pawnio(self):
        """启动时检查 PawnIO 驱动 (同 LibreHardwareMonitor): 未安装或过旧时询问是否安装; 开机自启时只在提示条提醒。"""
        state = pawnio.status()
        if state == "ok":
            return
        self.pawnio_missing = True
        self._notice((self.data or {}).get("error"))
        if not self.hidden_start and self._ask_pawnio(state):
            self.install_pawnio()


    def _install(self, job, done):
        """提示条"安装"按钮的公共流程: 后台执行 job, 期间按钮禁用; 结果交给 done(ok)。"""
        if getattr(self, "installing", False):
            return
        self.installing = True
        self.action_btn.state(["disabled"])
        self._set(self.action_btn, "安装中…")

        def finish(ok):
            self.installing = False
            self.action_btn.state(["!disabled"])
            self._set(self.action_btn, "安装")
            done(ok)
        self._background(self.root, job, finish)

    def install_pawnio(self):
        def job():
            try:
                return pawnio.install()
            except OSError:
                logging.getLogger(__name__).exception("PawnIO install failed")
                return False

        def done(ok):
            if ok:
                self.pawnio_missing = False
                self.collector.reload_hardware()
                self._flash("PawnIO 已安装，正在重新初始化硬件传感器…", "success")
            else:
                self._flash("PawnIO 未安装成功，可稍后点击「安装」重试。", "error")
        self._install(job, done)

    def install_deps(self):
        """源码运行缺少 pythonnet 时: 在程序目录 pip install -e ., 装好后立即重新打开硬件。"""
        def done(ok):
            if ok:
                self.collector.reload_hardware()
                self._flash("依赖已安装，正在初始化硬件传感器…", "success")
            else:
                self._flash("依赖安装失败（详见日志），也可在程序目录手动运行 pip install -e .", "error")
        self._install(deps.install, done)

    def _apply_web(self):
        """按设置启动/停止传感器数据接口; 局域网开关或端口变化时更新防火墙规则。返回错误消息。"""
        web = self.settings["web"]
        error = self.web.apply(web["enabled"], web["lan"], web["port"])
        if error:
            self._flash(error, "error")
        want = web["port"] if web["enabled"] and web["lan"] else None
        # 启动时 (_firewall 为 None) 只在开放局域网时校正规则 (程序目录可能移动过), 平时不必每次调用 netsh
        if want != self._firewall and "--self-test" not in sys.argv:
            webserver.firewall_later(want)
        self._firewall = want
        return error

    def _save_settings(self):
        self._state_revision = None  # 网页轮询的设置版本号立即重算
        try:
            settings.save(self.settings)
            return True
        except (OSError, ValueError):
            logging.getLogger(__name__).exception("Settings save failed")
            self._flash("设置保存失败，请检查程序目录的写入权限；本次运行仍使用新设置。", "error")
            return False

    def _flash(self, msg, level="info"):
        """临时消息显示 5 秒, 否则下一次渲染会立刻被读取到的错误覆盖。level: success / info / warning / error。"""
        self.status_msg = (msg, time.monotonic() + 5)
        self._flash_level = level
        self._set(self.status, msg)
        self._notice((self.data or {}).get("error"))

    def _notice(self, error):
        """提示条: 有消息才显示 (临时消息 > 配对码 > 读取错误); 缺少 pythonnet, 或缺少 PawnIO 且没有其他消息时, 显示提醒和安装按钮。"""
        msg, until = self.status_msg
        level = self._flash_level
        if time.monotonic() >= until:
            msg, level = (self._pairing_notice, "info") if self._pairing_notice else (error or "", "error")
        action = None
        if msg == lhm.NO_PYTHONNET:
            action = self.install_deps
            level = "warning"
        elif self.pawnio_missing and not msg:
            action = self.install_pawnio
            msg, level = "未安装 PawnIO 驱动，CPU 温度和主板风扇无法读取。", "warning"
        if action:
            self._action = action
        action = bool(action) or getattr(self, "installing", False)  # 安装中按钮保持显示 (禁用), 不随消息切换消失
        self._set(self.status, msg)
        if level != self._notice_level:
            self._notice_level = level
            bg, border, fg = NOTICE_STYLES[level]
            self.notice.config(bg=bg, highlightbackground=border)
            self.status.config(bg=bg, fg=fg)
        if bool(msg) != bool(self.notice.winfo_manager()):
            if msg:
                self.notice.pack(side="bottom", fill="x", padx="10p", pady=("4p", "6p"), before=self.main_canvas)
            else:
                self.notice.pack_forget()
            self._sync_main_scroll()
        if action != bool(self.action_btn.winfo_manager()):
            if action:
                self.action_btn.grid(row=0, column=1, padx=("8p", 0))
            else:
                self.action_btn.grid_remove()
            self._wrap_status()

    def _wrap_status(self, _=None):
        """消息按提示条的实际宽度换行 (扣掉按钮), 不把窗口撑宽。"""
        width = self.notice.winfo_width() - 2 * self.notice.winfo_pixels("8p") - 2
        if self.action_btn.winfo_manager():
            width -= self.action_btn.winfo_reqwidth() + self.notice.winfo_pixels("8p")
        if width > 50:
            self.status.config(wraplength=width)


    def _fit_geometry(self, bounds, ratio=1.0):
        r = self.root
        frame = _frame_space(self._display.dpi)
        left, top, right, bottom = self._display.work
        minimum = (max(1, min(r.winfo_pixels("300p"), right - left - frame[0])),
                   max(1, min(r.winfo_pixels("200p"), bottom - top - frame[1])))
        r.minsize(*minimum)
        return fit_window(bounds, self._display.work, minimum, frame, ratio)

    def _restore_geometry(self):
        """恢复普通窗口尺寸；尺寸过大或显示器已移除时，把整窗收回工作区。"""
        r = self.root
        if self._normal_bounds is None:
            w, h = r.winfo_pixels("300p"), r.winfo_pixels("440p")
            left, top, right, bottom = self._display.work
            self._normal_bounds = WindowBounds(w, h, (left + right - w) // 2, (top + bottom - h) // 2)
        self._normal_bounds = self._fit_geometry(self._normal_bounds)
        r.geometry(self._normal_bounds.spec())
        if not self.hidden_start and (self.settings.get("window") or {}).get("zoomed"):
            r.state("zoomed")

    def _window_bounds(self):
        match = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", self.root.geometry())
        return WindowBounds(*map(int, match.groups())) if match else None

    def _schedule_geometry_save(self, event=None):
        """用户拖动或缩放窗口后稍等再保存, 拖动过程中不反复写盘。"""
        r = self.root
        if event is not None and event.widget is not r:
            return
        if self._pending_bounds and r.state() == "normal" and r.winfo_ismapped():
            bounds, self._pending_bounds = self._pending_bounds, None
            r.geometry(bounds.spec())
        if self._geometry_job:
            r.after_cancel(self._geometry_job)
        self._geometry_job = r.after(800, self._save_geometry)

    def _save_geometry(self):
        r = self.root
        if self._geometry_job:
            r.after_cancel(self._geometry_job)
            self._geometry_job = None
        if self._display_candidate:
            # 系统切换显示输出时可能先发 Configure，不能把过渡期的像素尺寸当成新布局。
            if not getattr(self, "closing", False):
                self._schedule_geometry_save()
            return
        state = r.state()
        if not r.winfo_viewable() or state not in ("normal", "zoomed"):
            return
        if state == "normal":
            self._normal_bounds = self._window_bounds() or self._normal_bounds
        window = {**self._normal_bounds._asdict(), "zoomed": state == "zoomed"}
        if window != self.settings.get("window"):
            self.settings["window"] = window
            self._save_settings()

    def _check_desktop_display(self, now):
        # 托盘隐藏时也要检查。RDP 重新挂载显示器时，DPI 和工作区未必同时就绪。
        if now < self._next_display_check:
            return
        self._next_display_check = now + 0.25
        r = self.root
        hwnd = None
        if r.winfo_ismapped():
            user = ctypes.windll.user32
            user.GetAncestor.argtypes = [wt.HWND, wt.UINT]
            user.GetAncestor.restype = wt.HWND
            hwnd = user.GetAncestor(r.winfo_id(), 2)  # Tk 顶层窗口的原生外框
        bounds = self._window_bounds() if r.state() == "normal" else self._normal_bounds
        display = desktop_display(bounds or self._normal_bounds, hwnd)
        if display is None or display == self._display:
            self._display_candidate = None
        elif not self._display_candidate or self._display_candidate[0] != display:
            self._display_candidate = (display, now)
        elif now - self._display_candidate[1] >= 0.5:
            fw = self.float_win
            if fw is not None and fw.winfo_exists() and (fw.drag or fw.menu_open or fw.sliding):
                return  # 不在悬浮窗的拖动、菜单或动画过程中替换它
            self._display_candidate = None
            self._adapt_desktop_display(display)

    def _adapt_desktop_display(self, display):
        r = self.root
        ratio = display.dpi / self._display.dpi
        self._display = display
        theme.apply_scale(r, self._ui_scale, display.dpi)
        state = r.state()
        live = (self._window_bounds() if state == "normal" else None) or self._normal_bounds
        # Windows 可能已按新 DPI 调过外框。用切换前的普通尺寸换算，避免重复缩放。
        bounds = WindowBounds(self._normal_bounds.width, self._normal_bounds.height, live.x, live.y) if ratio != 1 else live
        self._normal_bounds = self._fit_geometry(bounds, ratio)
        if state in ("zoomed", "iconic"):
            self._pending_bounds = self._normal_bounds  # 还原为普通窗口再应用，不打断最大化/最小化
        else:
            r.geometry(self._normal_bounds.spec())
        if ratio != 1:
            self._rebuild_scaled_content()
        fw = self.float_win
        if fw is not None and fw.winfo_exists() and (ratio != 1 or fw.work != work_area(fw, *fw.pos)):
            fw.destroy()
            self._build_floating()
        self._schedule_geometry_save()

    def _rebuild_scaled_content(self):
        # Tk 8.6 不会重算所有控件、布局和样式。只重建主界面，不关已打开的对话框和后台服务。
        scroll = self.main_canvas.yview()[0]
        for widget in (self.footer, self.footer_line, self.viewport):
            widget.destroy()
        self._theme_images = theme.apply_style(self.root)
        self._build_content()
        self._apply_display()
        if self.data:
            self.render(self.data)
        else:
            self._notice(None)
        if self.splash:
            self.splash.lift()
        self.root.update_idletasks()
        self.main_canvas.yview_moveto(scroll)

    def _sync_main_scroll(self, _=None):
        """内容保持自然高度，超出视口时才显示浮在右侧留白上的细滚动条, 卡片宽度始终不变。"""
        canvas = self.main_canvas
        overflow = self.main_content.winfo_reqheight() > canvas.winfo_height()
        if overflow and not self.main_scrollbar.winfo_manager():
            self.main_scrollbar.place(in_=canvas, relx=1, x=-canvas.winfo_pixels("2p"), rely=0, relheight=1, anchor="ne")
        elif not overflow and self.main_scrollbar.winfo_manager():
            self.main_scrollbar.place_forget()
            canvas.yview_moveto(0)
        canvas.itemconfigure(self.main_window, width=canvas.winfo_width())
        canvas.configure(scrollregion=canvas.bbox("all"))

    def _reveal(self, card):
        """展开靠下的分组后自动滚动, 让展开的内容整张露出来 (卡片比视口高时优先露出标题)。"""
        self.root.update_idletasks()
        self._sync_main_scroll()
        canvas = self.main_canvas
        total = self.main_content.winfo_height()
        view_top, view_h = canvas.canvasy(0), canvas.winfo_height()
        top = card.winfo_y()
        bottom = top + card.winfo_height() + self.main_content.winfo_pixels("10p")  # 连同底部留白
        if total <= view_h or bottom <= view_top + view_h:
            return
        canvas.yview_moveto(min(top, bottom - view_h) / total)

    def _main_mousewheel(self, event):
        if event.widget.winfo_toplevel() is self.root and self.main_scrollbar.winfo_manager() and event.delta:
            # Windows 一格为 120；只积累不足一个像素的余数，不把触摸板的小增量放大成整格。
            self._wheel_remainder -= event.delta * self.main_canvas.winfo_pixels("20p")
            pixels = math.trunc(self._wheel_remainder / 120)
            self._wheel_remainder -= pixels * 120
            if pixels:
                self.main_canvas.yview_scroll(pixels, "units")
            return "break"

    def _main_scroll_key(self, event):
        if event.widget.winfo_toplevel() is not self.root or not self.main_scrollbar.winfo_manager():
            return
        self._wheel_remainder = 0
        if event.keysym in ("Home", "End"):
            self.main_canvas.yview_moveto(0 if event.keysym == "Home" else 1)
        else:
            self.main_canvas.yview_scroll(-1 if event.keysym == "Prior" else 1, "pages")
        return "break"

    def _foldable_cards(self):
        return [card.body for card in self.main_content.pack_slaves() if hasattr(card, "body")]

    def _fold_all(self, collapse):
        changed = False
        for body in self._foldable_cards():
            if bool(body.winfo_manager()) == collapse:
                body.toggle(batch=True)
                changed = True
        if changed:
            self.root.update_idletasks()
            self._sync_main_scroll()
            self._save_settings()

    def _main_menu(self, event):
        if event.widget is self.main_scrollbar or not str(event.widget).startswith(str(self.viewport) + "."):
            return
        self._hide_gpu_tip()
        self._hide_cpu_tip()
        for hide in self._history_tips:
            hide()
        cards = self._foldable_cards()
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="自定义显示…", command=self.show_customization)
        for collapse, title in ((False, "全部展开"), (True, "全部收起")):
            enabled = any(bool(body.winfo_manager()) == collapse for body in cards)
            menu.add_command(label=title, state="normal" if enabled else "disabled",
                             command=lambda folded=collapse: self._fold_all(folded))
        menu.add_separator()
        topmost = tk.BooleanVar(menu, self.settings["topmost"])
        floating = tk.BooleanVar(menu, self.float_win is not None)
        menu.add_checkbutton(label="主窗口置顶", variable=topmost, command=self.toggle_topmost)
        menu.add_checkbutton(label="桌面悬浮窗", variable=floating, command=self.toggle_floating)
        menu.add_separator()
        menu.add_command(label="设置…", command=self.show_settings)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.destroy()
        return "break"

    def show_window(self):
        r = self.root
        r.deiconify()
        r.state("normal")
        # 从托盘恢复时先让 Tk 完成尺寸计算和首帧绘制，减少短暂的白块与空白区域。
        r.update_idletasks()
        r.lift()
        r.focus_force()
        if self.data:
            self.render(self.data)

    def _open_alerts(self):
        self._seen_alert_revision = self.runtime.alert_revision
        self._sync_alert_badge()
        self.show_alerts()

    def _sync_alert_badge(self):
        """告警窗口开着时新记录直接算已读; 否则有未看过的记录就给底栏图标加小红点。"""
        window = getattr(self, "alerts_win", None)
        if window is not None and window.winfo_exists() and window.winfo_viewable():
            self._seen_alert_revision = self.runtime.alert_revision
        unread = self.runtime.alert_revision != self._seen_alert_revision
        if unread != self._alert_badge:
            self._alert_badge = unread
            self.alerts_btn.config(image=self.root.toolbar_icons["unread" if unread else "alerts"])

    def _check_alerts(self, d):
        for msg in self.runtime.alerts(d, self.settings["alerts"]):
            logging.getLogger(__name__).warning(msg)
            if not self.tray.notify("硬件告警", msg):
                self._flash(msg, "warning")


    def close(self):
        """点 x: 托盘可用时按设置最小化到托盘或退出, 没选过就询问。"""
        action = self.settings.get("close_action", "ask") if self.tray.ok else "exit"
        if action == "ask":
            action = self._ask_close()
        if action == "tray":
            self.root.withdraw()
        elif action == "exit":
            self.quit()


    def quit(self):
        if getattr(self, "closing", False):
            return
        self.closing = True
        self._save_geometry()
        self.tray.destroy()
        self.root.withdraw()
        self.collector.stop()
        def stop():
            self.management.stop()
            self.web.stop()
            # 端口已空出, 先让出单实例: 新实例不必等下面关闭硬件 (采集线程可能正在打开内存条, 要几秒)
            tray.release_single_instance()
            self.runtime.close_alerts()
            self.collector.join(timeout=8)  # 采集线程退出时关闭硬件, 释放驱动
            return True
        self._background(self.root, stop, lambda _: self.root.destroy())

    def _history_link(self, widget, key, detail=None):
        def hint():
            extra = detail() if detail else ""
            return (extra + "\n" if extra else "") + "点击查看历史曲线"

        hide = self._hover_hint(widget, hint)
        self._history_tips.append(hide)

        def open_history(_):
            hide()
            self.show_history(key)

        # Tk 子控件的点击不会冒泡到父框架，数值、单位和进度条都应能点击。
        def bind(part):
            part.config(cursor="hand2")
            part.bind("<Button-1>", open_history, add="+")
            for child in part.winfo_children():
                bind(child)
        bind(widget)
        return hide

    def _devices(self, parent):
        """CPU / 显卡各一张卡片: 大字温度, 下面是利用率、内存/显存占用 (带进度条) 和风扇。"""
        self._history_tips = []
        self._peak_hints = {}
        row = tk.Frame(parent, bg=BG)
        # 主卡片保持自然高度，收起分组或拉高窗口时不产生卡片内空白。
        row.pack(fill="x")
        row.rowconfigure(0, weight=1)
        for i, (dev, name, accent) in enumerate((("cpu", "CPU", theme.SERIES_CPU), ("gpu", "显卡", theme.SERIES_GPU))):
            row.columnconfigure(i, weight=1, uniform="dev")
            card = tk.Frame(row, bg=CARD, padx="10p", pady="8p", highlightthickness=1, highlightbackground=BORDER)
            # 两侧各留一半间距, 两张卡片才一样宽 (padx 也算在 uniform 列宽里)
            card.grid(row=0, column=i, sticky="nsew", padx=(0, "3p") if i == 0 else ("3p", 0))
            head = tk.Frame(card, bg=CARD)
            head.pack(fill="x")
            title_label = tk.Label(head, text=name, bg=CARD, fg=MUTED, font=theme.font(10, "bold"))
            title_label.pack(side="left")
            self.metric_titles[dev + "_temp"] = title_label
            self._history_link(title_label, dev + "_temp")
            chip = tk.Label(head, bg=CARD, fg=SUB, font=theme.font(8), width=1, anchor="e")
            if dev == "cpu":
                self.cpu_chip = chip
                self.cpu_name = ""
                self.model_font = font.Font(font=chip.cget("font"))
                self._hide_cpu_tip = self._hover_hint(chip, lambda: self.cpu_name)
                chip.bind("<Configure>", self._fit_cpu_name)
                chip.pack(side="right", fill="x", expand=True, padx=("3p", 0))
            else:  # 多显卡时点击弹出菜单选择
                # 不用 Menubutton: 按钮本体不认深色配色; 弹出菜单跟随 dark_menus 的系统深色主题
                self.gpu_chip = chip
                self.gpu_list = []
                self.gpu_name, self.gpu_multi = "", False
                self._hide_gpu_tip = self._hover_hint(chip, lambda: self.gpu_name)
                chip.bind("<Configure>", self._fit_gpu_name)
                chip.bind("<Button-1>", self._gpu_menu, add="+")
                chip.bind("<Enter>", lambda _: len(self.gpu_list) > 1 and chip.config(bg=CHIP_HOVER), add="+")
                chip.bind("<Leave>", lambda _: chip.config(bg=CARD), add="+")
            temp = tk.Frame(card, bg=CARD)
            temp.pack(fill="x", pady=("2p", "2p"))
            self.metric_blocks[dev + "_temp"] = [temp]
            self.values[f"{dev}_temp"] = tk.Label(temp, text="--", bg=CARD, fg=MUTED, font=theme.font(24, "bold", numeric=True))
            self.values[f"{dev}_temp"].pack(side="left")
            # 单位用小字, 底部对齐到数字基线附近
            self.values[f"{dev}_temp_unit"] = tk.Label(temp, text="°C", bg=CARD, fg=MUTED, font=theme.font(12, "bold", numeric=True))
            self.values[f"{dev}_temp_unit"].pack(side="left", anchor="s", pady=(0, "6p"))
            key = dev + "_temp"
            self.values[key + "_peak"] = tk.Label(temp, bg=CARD, fg=SUB, font=theme.font(9))
            temp.bind("<Configure>", lambda _, k=key: self._fit_peak(k))
            self._history_link(temp, key, lambda k=key: self._peak_hints.get(k))
            for kind, title in (("load", "利用率"), ("mem_load", "内存" if dev == "cpu" else "显存"), ("fan", "风扇")):
                key = f"{dev}_{kind}" if dev == "gpu" or kind != "mem_load" else "mem_load"
                f = tk.Frame(card, bg=CARD)
                f.pack(fill="x", pady=("4p", 0))
                f.columnconfigure(0, weight=1)
                title_label = tk.Label(f, text=title, bg=CARD, fg=SUB, font=theme.font(9), anchor="w", width=1)
                title_label.grid(row=0, column=0, sticky="ew")
                title_label.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width - 4)))
                self.metric_titles[key] = title_label
                self.metric_blocks[key] = [f]
                value = self.values[key] = tk.Label(f, text="--", bg=CARD, fg=FG, font=theme.font(10, "bold", numeric=True))
                value.grid(row=0, column=2, sticky="e")
                if kind == "mem_load":
                    gb = self.values[key + "_gb"] = tk.Label(f, bg=CARD, fg=MUTED, font=theme.font(8, numeric=True))
                    gb.grid(row=0, column=1, sticky="e", padx=(0, "4p"))
                    f.bind("<Configure>", lambda e: self._fit_memory())
                if kind != "fan":
                    track = tk.Frame(card, bg=TRACK, height="3p")
                    track.pack(fill="x", pady=("3p", 0))
                    self.metric_blocks[key].append(track)
                    bar = tk.Frame(track, bg=accent)
                    bar.rel = 0
                    self.bars[key] = bar
                    self._history_link(f, key)
                    self._history_link(track, key)

        self._memory_samples = {}
        self._memory_layout = None

    def _update_temp_peaks(self):
        peaks = self.temp_peaks.current(self.gpu_cur, self.gpu_list)
        for key, peak in peaks.items():
            text = ""
            if peak and self.settings["show_temp_peak"]:
                value, timestamp = peak
                text = f"最高 {value:.0f}°"
                at = time.strftime("%H:%M:%S", time.localtime(timestamp))
                self._peak_hints[key] = f"最近 1 小时最高 {value:.1f} °C · {at}"
            else:
                self._peak_hints.pop(key, None)
            self._set(self.values[key + "_peak"], text)
            self._fit_peak(key)

    def _fit_peak(self, key):
        # place 不参与布局测量：空间不足只隐藏最高值，不挤压当前温度，悬停仍可查看。
        peak = self.values[key + "_peak"]
        required = self.values[key].winfo_reqwidth() + self.values[key + "_unit"].winfo_reqwidth()
        fits = required + peak.winfo_reqwidth() + peak.winfo_pixels("4p") <= peak.master.winfo_width()
        if peak.cget("text") and fits:
            if not peak.winfo_manager():
                peak.place(relx=1, rely=0.5, anchor="e")
        elif peak.winfo_manager():
            peak.place_forget()

    def _fit_memory(self):
        """按整机容量和 100% 预留空间，避免读数位数变化时两张卡片来回换行。"""
        keys = ("mem_load", "gpu_mem_load")
        layout = tuple((self.values[k].master.winfo_width(), bool(self.values[k].master.winfo_manager()),
                        self.metric_titles[k].cget("text"), self._memory_samples.get(k, "")) for k in keys)
        if layout == self._memory_layout:
            return
        self._memory_layout = layout
        stacked = False
        for key, (width, visible, title, capacity) in zip(keys, layout):
            if visible and width > 1 and capacity:
                parts = ((self.metric_titles[key], title), (self.values[key], "100 %"), (self.values[key + "_gb"], capacity))
                needed = sum(self.root.tk.call("font", "measure", w.cget("font"), text) + 4 for w, text in parts)
                if needed + self.root.winfo_pixels("4p") > width:
                    stacked = True
        for key in keys:
            gb = self.values[key + "_gb"]
            if not self._memory_samples.get(key):
                gb.grid_remove()
            elif stacked:
                gb.grid(row=1, column=0, columnspan=3, sticky="e", padx=0)
            else:
                gb.grid(row=0, column=1, columnspan=1, sticky="e", padx=(0, "4p"))

    def _gpu_menu(self, _=None):
        """多显卡时在型号标签下方弹出菜单, 列出完整型号, 当前显卡带选中标记。"""
        if len(self.gpu_list) < 2:
            return
        names = [n for _, n in self.gpu_list]
        menu = tk.Menu(self.root, tearoff=0)
        self._gpu_var = tk.StringVar(value=self.gpu_cur)  # 保持引用, 否则选中标记不显示
        for i, (hwid, name) in enumerate(self.gpu_list):
            label = f"{name} #{names[:i + 1].count(name)}" if names.count(name) > 1 else name  # 同型号多卡加序号区分
            menu.add_radiobutton(label=label, value=hwid, variable=self._gpu_var,
                                 command=lambda h=hwid: self._select_gpu(h))
        chip = self.gpu_chip
        menu.tk_popup(chip.winfo_rootx(), chip.winfo_rooty() + chip.winfo_height())

    def _select_gpu(self, hwid):
        self.gpu_sel = hwid
        self._show_gpu(hwid)  # 标签先切过去, 数值等下一次读取
        self._update_temp_peaks()
        self.settings["gpu_id"] = hwid
        self._save_settings()
        self.collector.configure(self.settings)

    def _show_gpu(self, hwid):
        self.gpu_cur = hwid
        name = next((n for h, n in self.gpu_list if h == hwid), "已选显卡（暂未连接）")
        multi = len(self.gpu_list) > 1
        if name != self.gpu_name or multi != self.gpu_multi:
            self._hide_gpu_tip()
            self.gpu_name, self.gpu_multi = name, multi
            self.gpu_chip.config(cursor="hand2" if multi else "", bg=CARD)
            self._fit_gpu_name()

    def _fit_cpu_name(self, _=None):
        available = self.cpu_chip.winfo_width() - 4
        text = short_cpu(self.cpu_name) if self.cpu_name else ""
        self._set(self.cpu_chip, self._elide(self.model_font, text, available) if text else "")

    def _fit_gpu_name(self, _=None):
        suffix = "  ▾" if self.gpu_multi else ""
        available = self.gpu_chip.winfo_width() - self.model_font.measure(suffix) - 4
        self._set(self.gpu_chip, self._elide(self.model_font, short_gpu(self.gpu_name), available) + suffix)

    def _update_gpu(self, d):
        """显示显卡型号标签: 多块时可点击切换, 一块时只显示型号, 没有显卡就隐藏。"""
        self.gpu_list = d["gpus"]
        if not self.gpu_list:
            self.gpu_cur = self.gpu_sel
            if self.gpu_chip.winfo_manager():
                self.gpu_chip.pack_forget()
            return
        self._show_gpu(d["gpu_id"] or self.gpu_sel or self.gpu_list[0][0])
        if not self.gpu_chip.winfo_manager():
            self.gpu_chip.pack(side="right", fill="x", expand=True, padx=("3p", 0))

    def _card(self, parent, title, collapse_key=None):
        """分组卡片, 返回放内容的 body 框架 (body.master 是卡片本身)。
        collapse_key: 点击标题行收起/展开 (左侧箭头指示), 状态以此为键存进设置, 下次启动保持; 第一次默认展开。
        收起后标题行右侧显示摘要 (body.summary), 不展开也能看到关键读数。"""
        card = tk.Frame(parent, bg=CARD, padx="10p", pady="7p", highlightthickness=1, highlightbackground=BORDER)
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x")
        expanded_glyph, collapsed_glyph, glyph_font = self._chevrons()
        collapsed = collapse_key in self.settings.get("collapsed", [])
        # 不可收起的卡片也放一个同色 (看不见) 的箭头占位, 各卡片标题左对齐
        arrow = tk.Label(head, text=collapsed_glyph if collapsed else expanded_glyph, bg=CARD,
                         fg=MUTED if collapse_key else CARD, font=glyph_font)
        gap = head.winfo_pixels("4p")
        arrow.pack(side="left", padx=(0, gap))
        title_label = tk.Label(head, text=title, bg=CARD, fg=MUTED, font=theme.font(9, "bold"))
        title_label.pack(side="left")
        body = tk.Frame(card, bg=CARD)
        body.head = head
        body.arrow = arrow
        body.title_label = title_label
        # 收起后的摘要: [MAX] 粗体数字 + 小号单位, 与网速、设备徽标的样式一致
        body.summary = summary = tk.Frame(head, bg=CARD)
        summary.unit = tk.Label(summary, text="", bg=CARD, fg=FG, font=theme.font(8, "bold", numeric=True), width=3, anchor="w")
        summary.unit.pack(side="right", anchor="s", pady=(0, "1p"))
        summary.num = tk.Label(summary, text="", bg=CARD, fg=FG, font=theme.font(10, "bold", numeric=True))
        summary.num.pack(side="right", padx=(0, "2p"))
        summary.tag = tk.Label(summary, text="", bg=FIELD, fg=SUB, font=theme.font(7, "bold", numeric=True), padx="3p", pady=0)
        summary.parts = ("", "", "", FG)
        # 内容行与标题文字左对齐 (箭头悬在左侧), 层级一目了然
        body_pack = {"fill": "x", "pady": ("4p", 0), "padx": (arrow.winfo_reqwidth() + gap, 0)}
        if not collapsed:
            body.pack(**body_pack)
        if collapse_key:
            card.body = body

            def set_summary(tag, num, unit, color):
                summary.parts = (tag, num, unit, color)
                self._set(summary.num, num, color)
                self._set(summary.unit, unit, color)
                self._set(summary.tag, tag)
                if bool(tag) != bool(summary.tag.winfo_manager()):
                    if tag:
                        summary.tag.pack(side="right", padx=(0, "5p"))
                    else:
                        summary.tag.pack_forget()
                show = bool(num) and not body.winfo_manager()
                if show != bool(body.summary.winfo_manager()):
                    if show:
                        body.summary.pack(side="right")
                    else:
                        body.summary.pack_forget()

            def toggle(_=None, *, batch=False):
                keys = set(self.settings.get("collapsed", []))
                if body.winfo_manager():
                    body.pack_forget()
                    arrow.config(text=collapsed_glyph)
                    keys.add(collapse_key)
                else:
                    body.pack(**body_pack)
                    arrow.config(text=expanded_glyph)
                    keys.discard(collapse_key)
                set_summary(*summary.parts)
                if hasattr(body, "sync_header"):  # 设备卡片: 展开后标题行只保留名称
                    body.sync_header()
                self.settings["collapsed"] = sorted(keys)
                if batch:
                    return
                self._sync_main_scroll()
                if body.winfo_manager():
                    self._reveal(card)
                self._save_settings()

            def hover(on):
                for w in (arrow, title_label):
                    w.config(fg=FG if on else MUTED)
            body.toggle, body.set_summary, body.hover = toggle, set_summary, hover
            self._bind_toggle(body)
        return body

    def _chevrons(self):
        """展开/收起箭头: 优先用 Windows 自带的 Segoe MDL2 Assets 图标字体 (系统设置等程序同款), 没有就用三角符号。"""
        if self._chevron_glyphs is None:
            from tkinter import font
            if "Segoe MDL2 Assets" in font.families(self.root):
                self._chevron_glyphs = ("", "", theme.font(7, family="Segoe MDL2 Assets"))  # ChevronDownMed / ChevronRightMed
            else:
                self._chevron_glyphs = ("▾", "▸", theme.font(10))
        return self._chevron_glyphs

    @staticmethod
    def _bind_toggle(body):
        """整个标题行都可点击, 悬停时标题和箭头高亮。标题行后加的控件需再调用一次。"""
        pending = [body.head]
        while pending:
            w = pending.pop()
            pending.extend(w.winfo_children())
            w.config(cursor="hand2")
            w.bind("<Button-1>", body.toggle)
            w.bind("<Enter>", lambda _: body.hover(True))
            w.bind("<Leave>", lambda _: body.hover(False))

    def _group_boxes(self):
        """可选分组卡片, 顺序与 dialogs.GROUP_NAMES 一致。"""
        return (self.net_box, self.router_group, self.case_box, self.pump_box, *self.extra_boxes.values())

    @staticmethod
    def _rate_labels(head, up, down, compact=False):
        """标题行右侧的 ↑ / ↓ 速率, 返回 {键: (数字标签, 单位标签)}。"""
        labels = {}
        for key, arrow in ((down, "↓"), (up, "↑")):  # 从右往左排, 上传显示在左侧
            # 单位小字、随量级变色, 数字粗体; 各自定宽, 位数或单位变化时不跳
            unit = tk.Label(head, text="", bg=CARD, fg=MUTED, font=theme.font(8, "bold", numeric=True), width=4, anchor="w")
            unit.pack(side="right", anchor="s", pady=(0, "1p"))
            num = tk.Label(head, text="--", bg=CARD, fg=MUTED, font=theme.font(10 if compact else 11, "bold", numeric=True), width=4, anchor="e")
            num.pack(side="right", padx=(0, 0 if compact else "2p"))
            tk.Label(head, text=arrow, bg=CARD, fg=MUTED, font=theme.font(9)).pack(
                side="right", padx=(("1p" if key == down else 0) if compact else ("10p" if key == down else "6p"), 0))
            labels[key] = (num, unit)
        return labels

    @staticmethod
    def _value(parent):
        """右对齐的数值标签。"""
        v = tk.Label(parent, text="--", bg=CARD, fg=FG, font=theme.font(10, "bold", numeric=True))
        v.pack(side="right")
        return v

    def _bar(self, key, pct):
        bar = self.bars[key]
        rel = 0 if pct is None else max(0.0, min(pct, 100.0)) / 100
        if bar.rel != rel:
            bar.rel = rel
            if rel:
                bar.place(x=0, y=0, relheight=1, relwidth=rel)
            else:  # relwidth=0 仍会画出 1 像素, 直接隐藏
                bar.place_forget()

    def _tray_events(self):
        """处理托盘点击。选了退出返回 False。"""
        for ev in self.tray.poll():
            if ev == "menu":
                ev = self.tray.menu(floating=self.float_win is not None, topmost=self.settings["topmost"])
            if ev == "show":
                self.show_window()
            elif ev == "floating":
                self.toggle_floating()
            elif ev == "topmost":
                self.toggle_topmost()
            elif ev == "quit":
                self.quit()
                return False
        return True

    def tick(self):
        if getattr(self, "closing", False):
            return
        self._check_desktop_display(time.monotonic())
        if not self._tray_events():
            return
        self._device_notifications()
        self.web_bridge.drain(self._web_dispatch)
        self._pairing_events()
        self._sync_alert_badge()
        data = self.runtime.latest(self.collector, self.settings)
        if data and data["selection"] == (self.settings["gpu_id"], self.settings["nic_ids"]):
            self.data = data
            self.temp_peaks.update(self.history, data, time.time())
            self._check_alerts(data)
            self._update_floating(data)
            temps = [f"{name} {data[k]:.0f}°C" for k, name in (("cpu_temp", "CPU"), ("gpu_temp", "显卡")) if data[k] is not None]
            self.tray.set_tip("\n".join(["硬件监控", *temps]))
            if self.root.state() in ("normal", "zoomed") and self.root.winfo_viewable():
                self.render(data)
            elif self.terminal_windows:
                self._update_terminal_windows(data.get("routers", []))
        if data and self.splash and not data.get("initializing"):
            self._hide_splash()
        error = self.runtime.storage_error(self.collector)
        if error and error != self._storage_notice:
            self._storage_notice = error
            self._flash(error, "error")
        self.root.after(100, self.tick)  # 也负责响应托盘点击, 间隔不宜太长

    @staticmethod
    def _set(label, text, fg=None):
        """只在内容变化时才更新控件, 避免整页重绘闪烁。"""
        if label.cget("text") != text:
            label.config(text=text)
        if fg is not None and str(label.cget("fg")) != fg:
            label.config(fg=fg)

    def _visible_rows(self, box, rows, summarize=None):
        """应用指标的显示名称、可见性和顺序。summarize 使用可见行的原始数值。"""
        group = getattr(box, "pref_group", "other")
        filtered = []
        for index, (key, name, text, color, value) in enumerate(rows):
            pref_key = f"sensor:{group}:{key}"
            # Old settings used an enumeration index. Migrate only an unambiguous
            # name; identical devices need their own stable hardware identity.
            prefix = f"sensor:{group}:{name}:"
            old = [k for k in self.settings["display"] if k.startswith(prefix) and k[len(prefix):].isdigit()]
            if pref_key not in self.settings["display"] and len(old) == 1 and sum(r[1] == name for r in rows) == 1:
                self.settings["display"][pref_key] = self.settings["display"].pop(old[0])
            self.sensor_names[pref_key] = name
            pref = self.settings["display"].get(pref_key, {})
            if pref.get("visible", True):
                filtered.append((pref.get("order", 100), index, (key, pref.get("name") or name, text, color), value))
        if summarize and hasattr(box, "set_summary"):
            box.set_summary(*summarize([v for *_, v in filtered if v is not None]))
        return [r for _, _, r, _ in sorted(filtered, key=lambda f: f[:2])]

    def _rows(self, box, rows, empty_text, make_value, summarize=None):
        """动态行: 仅当行集合变化时才重建, 否则只更新数值。rows: [(key, 名称, 数值文本, 颜色, 数值)]"""
        rows = self._visible_rows(box, rows, summarize)
        keys = [(r[0], r[1]) for r in rows]
        if getattr(box, "_keys", None) != keys:
            for w in box.winfo_children():
                w.destroy()
            box._keys, box._vals = keys, {}
            if not rows:
                tk.Label(box, text=empty_text, bg=CARD, fg=MUTED, font=theme.font(9)).pack(anchor="w")
            for key, name, _, _ in rows:
                f = tk.Frame(box, bg=CARD)
                f.pack(fill="x", pady="1p")
                tk.Label(f, text=name, bg=CARD, fg=SUB, font=theme.font(9)).pack(side="left")
                box._vals[key] = make_value(f)
        for key, _, text, color in rows:
            self._set(box._vals[key], text, color)

    def render(self, d):
        cpu_name = d.get("cpu_name") or ""
        if cpu_name != self.cpu_name:
            self._hide_cpu_tip()
            self.cpu_name = cpu_name
            self._fit_cpu_name()
        self._update_gpu(d)
        for k in ("cpu_temp", "gpu_temp"):
            t = d[k]
            self._set(self.values[k], "--" if t is None else f"{t:.0f}", temp_color(t))
            self._set(self.values[k + "_unit"], "°C", temp_color(t))
        self._update_temp_peaks()
        for k in ("cpu_load", "gpu_load", "mem_load", "gpu_mem_load"):
            u = d[k]
            self._set(self.values[k], "--" if u is None else f"{u:.0f} %", MUTED if u is None else FG)
            self._bar(k, u)
        for k, used, total in (("mem_load", "mem_used", "mem_total"), ("gpu_mem_load", "gpu_mem_used", "gpu_mem_total")):
            self._set(self.values[k + "_gb"], fmt_gb(d[used], d[total]))
            self._memory_samples[k] = fmt_gb(d[total], d[total]) if d[used] is not None else ""
        self._fit_memory()
        self._render_rates(self.net_vals, d)
        mode = "自动汇总物理网卡" if d.get("net_selection") is None else "手动选择网卡"
        sources = "、".join(d.get("net_sources", [])) or "暂无可用网卡"
        hint = f"统计方式：{mode}\n参与统计：{sources}"
        if hint != self.net_hint:
            self._hide_net_tip()
            self.net_hint = hint
        routers = d.get("routers", [d["router"]] if d.get("router") else [])
        router = bool(routers)
        self._render_routers(routers)
        cpu_fan = d["cpu_fan"]
        self._set(self.values["cpu_fan"], "--" if cpu_fan is None else f"{cpu_fan:.0f} RPM", MUTED if cpu_fan is None else FG)
        if d["gpu_fan"] is not None:
            gpu_fan = f"{d['gpu_fan']:.0f} RPM"
        elif d["gpu_fan_pct"] is not None:
            gpu_fan = f"{d['gpu_fan_pct']:.0f} %"
        else:
            gpu_fan = "--"
        self._set(self.values["gpu_fan"], gpu_fan, MUTED if gpu_fan == "--" else FG)

        def sensor_id(group, index, name):
            ids = d.get("sensor_ids", {}).get(group, [])
            return ids[index] if index < len(ids) else "legacy:" + name
        self._rows(self.case_box,
                   [(sensor_id("case_fans", i, n), n, f"{rpm:.0f} RPM", FG if rpm else MUTED, rpm)
                    for i, (n, rpm) in enumerate(d["case_fans"])],
                   "未检测到风扇", self._value, rpm_summary)
        for kind, box in self.extra_boxes.items():
            self._rows(box,
                       [(sensor_id("extra_temps", i, n), n, f"{t:.0f} °C", temp_color(t), t)
                        for i, (k, n, t) in enumerate(d["extra_temps"]) if k == kind],
                       "未检测到", self._value, temp_summary)
        pumps = d.get("pumps", [])
        self._rows(self.pump_box,
                   [(sensor_id("pumps", i, n), n, f"{rpm:.0f} RPM", None, rpm) for i, (n, rpm) in enumerate(pumps)],
                   "", self._value, rpm_summary)
        # 卡片是否显示按"过滤后还有没有可见行"判断: 全部隐藏时不该再提示"未检测到"。
        has = [d["net_up"] is not None or d["net_down"] is not None, bool(router),
               bool(self.case_box._keys), bool(self.pump_box._keys)] + [
            bool(box._keys) for box in self.extra_boxes.values()]
        self._layout(has)
        self._notice(d["error"])
        temps = [f"{name} {d[k]:.0f}°C" for k, name in (("cpu_temp", "CPU"), ("gpu_temp", "显卡")) if d[k] is not None]
        self.tray.set_tip("\n".join(["硬件监控", *temps]))  # 托盘悬停即可看温度, 不用打开窗口

    def _render_rates(self, labels, d):
        for k, (num, unit) in labels.items():
            n, u, color = fmt_rate(d[k])
            self._set(num, n, MUTED if d[k] is None else FG)  # 数字固定白色, 只有单位随量级变色
            self._set(unit, u, color)

    def _apply_display(self):
        prefs = self.settings["display"]
        for key, widgets in self.metric_blocks.items():
            for widget in widgets:
                if not hasattr(widget, "saved_pack"):
                    widget.saved_pack = widget.pack_info()
                widget.pack_forget()
        for key in sorted(self.metric_blocks, key=lambda k: prefs.get(k, {}).get("order", 100)):
            p = prefs.get(key, {})
            if p.get("visible", True):
                for widget in self.metric_blocks[key]:
                    widget.pack(**widget.saved_pack)
            if key in self.metric_titles:
                # CPU/显卡温度块的标题就是卡片标题: 温度隐藏时退回设备名, 否则卡片会顶着一行
                # "CPU 温度" 却看不到温度。
                if key in DEVICE_TITLES and not p.get("visible", True):
                    title = DEVICE_TITLES[key]
                else:
                    title = p.get("name") or METRIC_NAMES[key]
                self.metric_titles[key].config(text=title)
        self.groups = dict(zip(GROUP_NAMES, self._group_boxes()))
        for key, box in self.groups.items():
            box.pref_group = key
            if key != "router":
                box.title_label.config(text=prefs.get(key, {}).get("name") or GROUP_NAMES[key])
            box._keys = None
        self.shown = None

    def _layout(self, has):
        prefs = self.settings["display"]
        items = []
        for (key, _), widget, available in zip(self.groups.items(), self.optional, has):
            if key == "router":
                for ident in self.router_order:
                    pref_key = "router:" + ident
                    pref = prefs.get(pref_key, {})
                    items.append((pref_key, self.router_widgets[ident][0].master,
                                  available and pref.get("visible", True), pref.get("order", 100)))
            else:
                pref = prefs.get(key, {})
                items.append((key, widget, available and pref.get("visible", True), pref.get("order", 100)))
        shown = tuple(items)
        if shown == self.shown:
            return
        self.shown = shown
        for widget in (*self.optional, *(box.master for box, _ in self.router_widgets.values())):
            widget.pack_forget()
        for _, widget, visible, _ in sorted(items, key=lambda item: item[3]):
            if visible:
                widget.pack(fill="x", pady=("6p", 0), before=self.content_end)
        self._sync_main_scroll()
