"""桌面悬浮窗: 圆角小卡片按需显示硬件、本机和路由器网速，悬停查看详情。未锁定时整窗可拖动, 松手时靠近屏幕边缘自动吸附;
贴住左/右/上边后鼠标移开会缩进屏幕外, 只露出一条按 CPU 温度着色的细边, 鼠标碰到再滑出;
两块屏幕相接的边也能缩, 改为原地淡入淡出 (不滑到隔壁屏幕上), 细边要鼠标停一下才出来, 免得跨屏时误触。
置顶时如果所在屏幕被全屏程序 (游戏、视频、演示) 占着就暂时隐藏, 退出全屏后再出来。
右键菜单切换置顶、贴边隐藏、显示项目、显示样式和不透明度, 选项保存在 settings["floating"]。"""
import ctypes
from ctypes import wintypes as wt
import time
import tkinter as tk
from tkinter import font
from types import SimpleNamespace

from hwmonitor import settings
from hwmonitor.ui.display import fmt_duration, fmt_gb, fmt_rate, temp_color
from hwmonitor.ui.terminal_window import rate_text, wan_label
from hwmonitor.ui.theme import (BORDER, CARD, FG, FLOAT_CPU, FLOAT_DIVIDER, FLOAT_GPU, FLOAT_MEM, FLOAT_TRACK,
                                FLOAT_VRAM, MUTED, RATE_FAST, RATE_GB, SUB, font as ui_font)

SNAP = "24p"  # 松手时离工作区边缘这么近就吸附 (Tk 距离, 随 DPI 缩放)
STRIP = 4  # 隐藏后露出的细边宽度
HIDE_DELAY = 0.5  # 鼠标离开多久后缩进去 (秒)
SHARED_DWELL, SHARED_PAD = 0.1, "16p"  # 两块屏幕相接处的细边: 鼠标在附近停留多久才出来 (跨屏划过不触发), 感应范围向两侧放宽多少
POLL_MS = 100  # 轮询鼠标位置判断是否离开; 缩进后细边的 <Enter> 直接触发滑出, 不等轮询
SLIDE_TIME, FRAME_MS = 0.15, 8  # 滑动时长 (秒) 按实际流逝时间算, 不受系统定时器精度 (约 15.6ms) 影响
ITEMS = {"cpu": "CPU", "gpu": "显卡", "mem": "内存", "vram": "显存", "net": "本机网络"}
OPACITIES = (1.0, 0.9, 0.8, 0.7)
FULLSCREEN_EVERY = 5  # 每隔几次轮询检查一次前台是否全屏 (约 0.5 秒)
DESKTOP_CLASSES = {"Progman", "WorkerW"}
TASKBAR_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def snap(x, y, w, h, work, dist):
    """松手位置 -> (x, y, 贴住的边)。先把窗口收回工作区 (work = 左, 上, 右, 下), 再吸附到 dist 像素以内的边。
    左右优先于上边; 底边只吸附不算贴边, 不在任务栏上方缩进去。"""
    left, top, right, bottom = work
    x, y = max(left, min(x, right - w)), max(top, min(y, bottom - h))
    edge = None
    if x - left <= dist:
        x, edge = left, "left"
    elif right - w - x <= dist:
        x, edge = right - w, "right"
    if y - top <= dist:
        y, edge = top, edge or "top"
    elif bottom - h - y <= dist:
        y = bottom - h
    return x, y, edge


def tucked(x, y, w, h, edge, work):
    """缩进屏幕外时整窗的位置 (只露出 STRIP 像素), 滑动动画的终点。"""
    left, top, right, _ = work
    return {"left": (left - w + STRIP, y), "right": (right - STRIP, y), "top": (x, top - h + STRIP)}[edge]


def strip_rect(x, y, w, h, edge, work):
    """缩进后细边的 (x, y, 宽, 高)。"""
    left, top, right, _ = work
    return {"left": (left, y, STRIP, h), "right": (right - STRIP, y, STRIP, h), "top": (x, top, w, STRIP)}[edge]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def _monitor_at(x, y, nearest=True):
    user = ctypes.windll.user32
    user.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    user.MonitorFromPoint.restype = ctypes.c_void_p
    return user.MonitorFromPoint(wt.POINT(int(x), int(y)), 2 if nearest else 0)  # MONITOR_DEFAULTTONEAREST / NULL


def work_area(win, x, y):
    """点 (x, y) 所在 (或最近) 显示器去掉任务栏后的区域 (左, 上, 右, 下)。多屏、任务栏在任意一边都适用。"""
    try:
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        user = ctypes.windll.user32
        user.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
        if user.GetMonitorInfoW(_monitor_at(x, y), ctypes.byref(info)):
            r = info.rcWork
            return r.left, r.top, r.right, r.bottom
    except (AttributeError, OSError):
        pass
    return 0, 0, win.winfo_screenwidth(), win.winfo_screenheight()


def primary_work_area(win):
    """主显示器去掉任务栏后的区域。保存的悬浮窗坐标已经不在任何屏幕上时用它。"""
    try:
        user = ctypes.windll.user32
        user.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
        user.MonitorFromPoint.restype = ctypes.c_void_p
        user.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        monitor = user.MonitorFromPoint(wt.POINT(0, 0), 1)  # MONITOR_DEFAULTTOPRIMARY
        if user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            r = info.rcWork
            return r.left, r.top, r.right, r.bottom
    except (AttributeError, OSError):
        pass
    return 0, 0, win.winfo_screenwidth(), win.winfo_screenheight()


def edge_is_free(edge, work):
    """这条边外侧没有别的显示器 (也不是任务栏)。否则滑进去会露在隔壁屏幕上, 改为原地淡入淡出。"""
    left, top, right, bottom = work
    mid_x, mid_y = (left + right) // 2, (top + bottom) // 2
    x, y = {"left": (left - 1, mid_y), "right": (right, mid_y), "top": (mid_x, top - 1)}[edge]
    try:
        return not _monitor_at(x, y, nearest=False)
    except (AttributeError, OSError):
        return True


def covers(rect, monitor):
    """窗口矩形 (左, 上, 右, 下) 盖满整个显示器。普通最大化只占工作区, 任务栏还露着, 不算。"""
    return rect[0] <= monitor[0] and rect[1] <= monitor[1] and rect[2] >= monitor[2] and rect[3] >= monitor[3]


def fullscreen_in(windows, monitor):
    """windows 按 Z 序从上往下排 (rect, cls, topmost, framed_max)。这块屏幕上最上面的普通窗口盖满整块屏幕就是全屏,
    跟焦点在哪块屏幕无关。压在上面的置顶小窗 (通知、别的悬浮工具) 和任务栏跳过; 遇到没盖满的普通窗口、
    桌面 (点桌面时它也盖满屏幕) 或带标题栏的最大化窗口 (任务栏自动隐藏时也盖满) 就不是。
    全屏程序自己的附属小窗 (远程桌面顶部的连接栏、播放器控制条) 也压在它上面: 有 owner 的先记下,
    最后盖满屏幕的窗口正好是它们的 owner 才算全屏。"""
    owners = set()
    for w in windows:
        r = w.rect
        if r[2] <= monitor[0] or r[0] >= monitor[2] or r[3] <= monitor[1] or r[1] >= monitor[3]:
            continue  # 不在这块屏幕上
        if w.cls in TASKBAR_CLASSES:
            continue
        if w.cls in DESKTOP_CLASSES:
            return False
        if covers(r, monitor):
            return not w.framed_max and owners <= {getattr(w, "hwnd", None)}
        owner = getattr(w, "owner", None)
        if owner:
            owners.add(owner)
        elif not w.topmost:
            return False
    return False


def _windows(skip):
    """所有看得见的顶层窗口, 按 Z 序从上往下。跳过 skip (悬浮窗自己)、最小化、被 DWM 隐藏 (别的虚拟桌面、
    后台 UWP) 和鼠标可穿透的透明覆盖层。"""
    user, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
    for name in ("IsWindowVisible", "IsIconic", "IsZoomed"):
        getattr(user, name).argtypes = [wt.HWND]
    user.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    user.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user.GetAncestor.restype = wt.HWND
    dwm.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    out = []
    def visit(hwnd, _):
        if hwnd == skip or not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
            return True
        cloaked = wt.DWORD()
        if dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return True  # DWMWA_CLOAKED
        ex = user.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        if ex & 0x20:  # WS_EX_TRANSPARENT
            return True
        rect = wt.RECT()
        if not user.GetWindowRect(hwnd, ctypes.byref(rect)) or rect.right <= rect.left or rect.bottom <= rect.top:
            return True
        cls = ctypes.create_unicode_buffer(64)
        user.GetClassNameW(hwnd, cls, 64)
        framed = user.GetWindowLongW(hwnd, -16) & 0x00C00000 == 0x00C00000  # GWL_STYLE, WS_CAPTION
        root_owner = user.GetAncestor(hwnd, 3)  # GA_ROOTOWNER: 附属窗口最顶层的 owner, 没有 owner 时是自己
        out.append(SimpleNamespace(rect=(rect.left, rect.top, rect.right, rect.bottom), cls=cls.value,
                                   topmost=bool(ex & 0x8), framed_max=framed and bool(user.IsZoomed(hwnd)),
                                   hwnd=hwnd, owner=root_owner if root_owner and root_owner != hwnd else None))
        return True
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)(visit)
    user.EnumWindows(proc, 0)
    return out


def fullscreen_app_on(win, x, y):
    """点 (x, y) 所在显示器正被全屏程序占着 (不管焦点在不在它上面)。"""
    try:
        user = ctypes.windll.user32
        user.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        if not user.GetMonitorInfoW(_monitor_at(x, y), ctypes.byref(info)):
            return False
        m = info.rcMonitor
        return fullscreen_in(_windows(_root_hwnd(win)), (m.left, m.top, m.right, m.bottom))
    except (AttributeError, OSError):
        return False


def _root_hwnd(win):
    user = ctypes.windll.user32
    user.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user.GetAncestor.restype = wt.HWND
    return user.GetAncestor(win.winfo_id(), 2)  # GA_ROOT


def _round_corners(win, on=True):
    """Windows 11 上让 DWM 画圆角和细边框; 旧系统不支持时返回 False, 改用 Tk 画 1 像素边框。
    缩成细边时要关掉 (on=False), 否则 4 像素宽的窗口几乎被圆角裁光。"""
    try:
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
        hwnd = _root_hwnd(win)
        pref = ctypes.c_int(2 if on else 1)  # DWMWA_WINDOW_CORNER_PREFERENCE: DWMWCP_ROUND / DONOTROUND
        if dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref)) != 0:
            return False
        r, g, b = (int(BORDER[i:i + 2], 16) for i in (1, 3, 5))
        color = wt.DWORD(r | g << 8 | b << 16)
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(color), ctypes.sizeof(color))  # DWMWA_BORDER_COLOR
        return True
    except (AttributeError, OSError):
        return False


def _set_alpha(win, alpha):
    """不透明度用分层窗口实现, 100% 也保持分层 (Tk 在 -alpha 1.0 时会去掉): 普通窗口不绘制屏幕外的部分,
    从屏幕边滑出来时新露出的一截要晚一两帧才画上, 期间透出背后的内容 (常见为一道白影); 分层窗口整窗都画好。"""
    # 全屏遮罩可能在贴边动画中途出现，后续动画帧和设置变更也不能让窗口提前显现。
    if win.covered:
        alpha = 0
    try:
        user = ctypes.windll.user32
        user.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        user.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
        user.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.DWORD, ctypes.c_ubyte, wt.DWORD]
        hwnd = _root_hwnd(win)
        user.SetWindowLongW(hwnd, -20, user.GetWindowLongW(hwnd, -20) | 0x80000)  # GWL_EXSTYLE, WS_EX_LAYERED
        user.SetLayeredWindowAttributes(hwnd, 0, round(alpha * 255), 2)  # LWA_ALPHA
    except (AttributeError, OSError):
        win.attributes("-alpha", alpha)


def _set(label, text, fg=None):
    if label.cget("text") != text:
        label.config(text=text)
    if fg is not None and str(label.cget("fg")) != fg:
        label.config(fg=fg)


def row_groups(options, router_keys):
    """样式只决定哪些行带进度条，显示项目和路由器选择独立保存。"""
    hardware = tuple(k for k in ("cpu", "gpu", "mem", "vram") if options["show_" + k])
    network = (("net",) if options["show_net"] else ()) + tuple(router_keys)
    bars = tuple(k for k in hardware if options["style"] == "standard" or k in ("mem", "vram"))
    return hardware, network, bars


def _speeds(up, down):
    return f"↑ {rate_text(up)}   ↓ {rate_text(down)}"


def router_hint(name, data):
    if not data:
        return name + "\n等待采集"
    if data.get("offline"):
        return name + " · 离线" + ("\n" + data["status"] if data.get("status") else "")
    lines = [name, _speeds(data.get("up"), data.get("down_rate"))]
    if data.get("type") == "tplink":
        lines[0] += " · " + wan_label(data)
        if data.get("clients") is not None:
            lines.append(f"在线设备：{data['clients']} 台")
        if data.get("wan_uptime") is not None:
            lines.append("WAN 在线：" + fmt_duration(data["wan_uptime"]))
        if data.get("terminals"):
            lines.append("实时流量 TOP 3")
            for terminal in data["terminals"][:3]:
                lines.append(f"{terminal['name']}  " + _speeds(terminal.get("up"), terminal.get("down_rate")))
    else:
        if data.get("nic"):
            lines.append("统计接口：" + data["nic"])
        if data.get("uptime") is not None:
            lines.append("运行时间：" + fmt_duration(data["uptime"]))
    return "\n".join(lines)


class _FloatingContent:
    def _build_content(self, app):
        self.app = app
        self.options = app.settings["floating"]
        self.data = {}
        self.router_data = {}
        self.router_names = {}
        self._shown = self._bars = ()
        self.drag = None
        self.hidden = self.sliding = self.menu_open = self.covered = False
        self.body = tk.Frame(self, bg=CARD, padx="8p", pady="5p")
        tk.Frame(self.body, bg=CARD, width="120p", height=0).pack()
        self.divider = tk.Frame(self.body, bg=FLOAT_DIVIDER, height=1)
        self.name_font = font.Font(font=ui_font(8))
        self.rate_font = font.Font(font=ui_font(9, "bold", numeric=True))
        self.unit_font = font.Font(font=ui_font(7, numeric=True))
        # 按三位数和最宽单位预留位置；本机与所有路由器共用相同的列宽。
        self.rate_width = self.rate_font.measure("999")
        self.unit_width = max(self.unit_font.measure(unit) for unit in ("B/s", "KB/s", "MB/s", "GB/s"))
        self.load_width = font.Font(font=ui_font(10, "bold", numeric=True)).measure("100") + self.unit_font.measure("%")
        self.rows = {"cpu": self._device_row("CPU", FLOAT_CPU), "gpu": self._device_row("显卡", FLOAT_GPU),
                     "mem": self._mem_row("内存", FLOAT_MEM), "vram": self._mem_row("显存", FLOAT_VRAM),
                     "net": self._net_row("网络")}
        for key, row in self.rows.items():
            self._bind_hint(key, row)

    # ---------- 内容 ----------
    # 每行: 名称 | 主数值 (大号数字 + 小号单位) | 次要信息 | 利用率, 下方一条圆头进度条; 各行用同一组列宽对齐
    def _line(self, name, *, network=False):
        row = tk.Frame(self.body, bg=CARD)
        top = tk.Frame(row, bg=CARD)
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)
        row.title = tk.Label(top, text=name, bg=CARD, fg=SUB, font=self.name_font, width=5 if network else 4,
                             anchor="w", padx=0, pady=0, borderwidth=0)
        row.title.grid(row=0, column=0, sticky="w", padx=(0, "2p"))
        return row, top

    @staticmethod
    def _pair(parent, num_font, unit_font, unit, fg=FG, top=False):
        """大号数字 + 小号灰色单位, 单位默认底部对齐, top=True 时像上标一样靠上 (°C)。"""
        box = tk.Frame(parent, bg=CARD)
        num = tk.Label(box, text="--", bg=CARD, fg=fg, font=num_font, padx=0, pady=0, borderwidth=0)
        num.pack(side="left", anchor="s")
        box.unit = unit
        box.unit_label = tk.Label(box, text="", bg=CARD, fg=MUTED, font=unit_font, padx=0, pady=0, borderwidth=0)
        box.unit_label.pack(side="left", anchor="n" if top else "s", padx=("1p", 0), pady=("4p", 0) if top else (0, "1p"))
        box.num = num
        return box

    @staticmethod
    def _show(box, value, fmt="{:.0f}", fg=None):
        _set(box.num, "--" if value is None else fmt.format(value), fg)
        _set(box.unit_label, "" if value is None else box.unit)

    def _bar(self, row, color):
        bar = tk.Canvas(row, bg=CARD, width=0, height="2p", highlightthickness=0, borderwidth=0)
        bar.track = bar.create_line(0, 0, 0, 0, fill=FLOAT_TRACK, capstyle="round")
        bar.fill = bar.create_line(0, 0, 0, 0, fill=color, capstyle="round")
        bar.frac = 0
        bar.bind("<Configure>", lambda _: self._draw_bar(bar), add="+")
        return bar

    @staticmethod
    def _draw_bar(bar, percent=...):
        if percent is not ...:
            bar.frac = max(0.0, min(1.0, (percent or 0) / 100))
        w, h = bar.winfo_width(), bar.winfo_height()
        r = h / 2
        bar.itemconfig(bar.track, width=h)
        bar.itemconfig(bar.fill, width=h, state="normal" if bar.frac > 0 else "hidden")
        bar.coords(bar.track, r, r, max(r, w - r), r)
        bar.coords(bar.fill, r, r, r + (w - h) * bar.frac, r)

    def _load(self, top):
        load = self._pair(top, ui_font(10, "bold", numeric=True), self.unit_font, "%")
        top.columnconfigure(3, minsize=self.load_width + self.winfo_pixels("4p"))
        load.grid(row=0, column=3, sticky="e", padx=("3p", 0))
        return load

    def _device_row(self, name, color):
        row, top = self._line(name)
        value = self._pair(top, ui_font(13, "bold", numeric=True), ui_font(8, numeric=True), "°C", MUTED, top=True)
        value.grid(row=0, column=1, sticky="w")
        fan = tk.Label(top, text="", bg=CARD, fg=MUTED, font=ui_font(8, numeric=True), padx=0, pady=0, borderwidth=0)
        fan.grid(row=0, column=2, sticky="e", padx=("2p", 0))
        return SimpleNamespace(frame=row, value=value, load=self._load(top), fan=fan, bar=self._bar(row, color))

    def _mem_row(self, name, color):
        row, top = self._line(name)
        capacity = self._pair(top, ui_font(9, numeric=True), ui_font(8, numeric=True), "")
        capacity.grid(row=0, column=1, columnspan=2, sticky="w")
        return SimpleNamespace(frame=row, capacity=capacity, load=self._load(top), bar=self._bar(row, color))

    def _net_row(self, name):
        row, top = self._line(name, network=True)
        cells = tk.Frame(top, bg=CARD)
        cells.grid(row=0, column=1, sticky="ew")
        cells.columnconfigure((0, 1), weight=1, uniform="net")
        out = []
        for col, (symbol, color) in enumerate((("↑", RATE_GB), ("↓", RATE_FAST))):
            cell = tk.Frame(cells, bg=CARD)
            cell.grid(row=0, column=col, sticky="e")
            cell.columnconfigure(1, minsize=self.rate_width)
            cell.columnconfigure(2, minsize=self.unit_width + self.winfo_pixels("2p"))
            arrow = tk.Label(cell, text=symbol, bg=CARD, fg=color, font=self.rate_font, padx=0, pady=0, borderwidth=0)
            num = tk.Label(cell, bg=CARD, fg=FG, font=self.rate_font, padx=0, pady=0, borderwidth=0)
            unit = tk.Label(cell, bg=CARD, fg=MUTED, font=self.unit_font, padx=0, pady=0, borderwidth=0)
            arrow.grid(row=0, column=0, padx=("2p", "1p"))
            num.grid(row=0, column=1, sticky="e")
            unit.grid(row=0, column=2, sticky="sw", padx=("2p", 0), pady=(0, "1p"))
            out.append(SimpleNamespace(arrow=arrow, num=num, unit_label=unit))
        state = tk.Label(top, bg=CARD, fg=MUTED, font=ui_font(9))
        return SimpleNamespace(frame=row, up=out[0], down=out[1], cells=cells, state=state)

    def _bind_hint(self, key, row):
        row.hide_tip = self.app._hover_hint(row.frame, lambda: self._hint(key))

    def _hide_tips(self):
        for row in self.rows.values():
            row.hide_tip()

    def _hint(self, key):
        if self.hidden or self.sliding or self.menu_open or self.covered or self.drag:
            return ""
        d = self.data
        if key.startswith("router:"):
            return router_hint(self.router_names[key], self.router_data.get(key))
        if key == "net":
            sources = "、".join(d.get("net_sources", [])) or "暂无可用网卡"
            return "本机网络\n" + _speeds(d.get("net_up"), d.get("net_down")) + "\n参与统计：" + sources
        if key in ("mem", "vram"):
            prefix = "mem" if key == "mem" else "gpu_mem"
            used, total = d.get(prefix + "_used"), d.get(prefix + "_total")
            lines = [ITEMS[key]]
            if key == "vram" and d.get("gpu_name"):
                lines[0] += " · " + d["gpu_name"]
            lines.append("已用 / 总量：" + (fmt_gb(used, total) or "--"))
            if used is not None and total:
                lines.append(f"剩余：{max(0, total - used) / 1024 ** 3:.1f} GB")
            return "\n".join(lines)
        lines = [d.get(key + "_name") or ITEMS[key]]
        temp, load = d.get(key + "_temp"), d.get(key + "_load")
        lines.append("当前温度：" + (f"{temp:.1f} °C" if temp is not None else "--"))
        peak = self.app.temp_peaks.current(d.get("gpu_id"), d.get("gpus", []))[key + "_temp"]
        if peak:
            at = time.strftime("%H:%M:%S", time.localtime(peak[1]))
            lines.append(f"近 1 小时最高：{peak[0]:.1f} °C · {at}")
        if load is not None:
            lines.append(f"利用率：{load:.0f}%")
        if self.rows[key].fan.cget("text"):
            lines.append("风扇转速：" + self.rows[key].fan.cget("text").removeprefix("风扇 "))
        if key == "gpu":
            lines.append("显存：" + (fmt_gb(d.get("gpu_mem_used"), d.get("gpu_mem_total")) or "--"))
        return "\n".join(lines)

    def _routers(self):
        prefs = self.app.settings["display"]
        return {"router:" + r["id"]: prefs.get("router:" + r["id"], {}).get("name") or r["name"]
                for r in settings.floating_routers(self.app.settings["routers"])}

    def _layout(self):
        names = {k: v for k, v in self._routers().items() if k.removeprefix("router:") in self.options["router_ids"]}
        hardware, network, bars = row_groups(self.options, names)
        shown = hardware + network
        if names != self.router_names or shown != self._shown or bars != self._bars:
            self._hide_tips()
            for key in self.router_names.keys() - names.keys():
                self.rows.pop(key).frame.destroy()
            for key, name in names.items():
                if key not in self.rows:
                    self.rows[key] = self._net_row("")
                    self._bind_hint(key, self.rows[key])
                title = self.rows[key].frame.title
                title.config(text=self.app._elide(self.name_font, name, self.name_font.measure("0") * int(title.cget("width"))))
            self.router_names = names
            self._shown, self._bars = shown, bars
            _set(self.rows["net"].frame.title, "本机" if names else "网络")
            self.divider.pack_forget()
            for row in self.rows.values():
                row.frame.pack_forget()
            for i, key in enumerate(hardware):
                row = self.rows[key]
                if key in bars:
                    row.bar.pack(fill="x", pady=("1p", 0))
                else:
                    row.bar.pack_forget()
                row.frame.pack(fill="x", pady=("4p" if i else 0, 0))
            if hardware and network:
                self.divider.pack(fill="x", pady="4p")
            for i, key in enumerate(network):
                self.rows[key].frame.pack(fill="x", pady=("2p" if i else 0, 0))
        if not self.hidden and not self.body.winfo_manager():
            self.body.pack(fill="both", expand=True, padx=getattr(self, "border", 1), pady=getattr(self, "border", 1))

    @staticmethod
    def _rates(row, up, down, status=""):
        if status:
            if not row.state.winfo_manager() or row.state.cget("text") != status:
                row.hide_tip()
                row.cells.grid_remove()
                _set(row.state, status)
                row.state.grid(row=0, column=1, columnspan=3, sticky="e")
            return
        if row.state.winfo_manager():
            row.hide_tip()
            row.state.grid_remove()
            row.cells.grid()
        for box, speed in ((row.up, up), (row.down, down)):
            num, unit, _ = fmt_rate(speed)
            # 舍入后可能出现 10.0 或 1000，不能让某一行的箭头挤出三位数列。
            if num == "1000":
                num, unit = "1.0", {"B/s": "KB/s", "KB/s": "MB/s", "MB/s": "GB/s"}[unit]
            elif num == "10.0":
                num = "10"
            elif unit == "GB/s" and len(num) > 3:
                num = f"{speed / 1024 ** 3:.0f}"
            _set(box.num, num)
            _set(box.unit_label, unit)

    def refresh(self, d):
        self.data = d
        self._layout()
        for key in ("cpu", "gpu"):
            row, temp, load = self.rows[key], d.get(f"{key}_temp"), d.get(f"{key}_load")
            self._show(row.value, temp, fg=temp_color(temp))
            self._show(row.load, load)
            self._draw_bar(row.bar, load)
            rpm, pct = d.get(f"{key}_fan"), d.get(f"{key}_fan_pct")  # 部分显卡只报告转速百分比
            _set(row.fan, f"{rpm:.0f} RPM" if rpm is not None else f"风扇 {pct:.0f}%" if pct is not None else "")
        for key, prefix in (("mem", "mem"), ("vram", "gpu_mem")):
            row, load = self.rows[key], d.get(prefix + "_load")
            self._show(row.load, load)
            used, _, total = fmt_gb(d.get(prefix + "_used"), d.get(prefix + "_total")).partition("/")
            _set(row.capacity.num, used or "--")
            _set(row.capacity.unit_label, "/ " + total if total else "")
            self._draw_bar(row.bar, load)
        self._rates(self.rows["net"], d.get("net_up"), d.get("net_down"))
        self.router_data = {"router:" + r["id"]: r for r in d.get("routers", []) if r.get("type") != "hwmonitor"}
        for key in self.router_names:
            data = self.router_data.get(key, {})
            status = "等待采集" if not data else "离线" if data.get("offline") else ""
            self._rates(self.rows[key], data.get("up"), data.get("down_rate"), status)


class FloatingPreview(_FloatingContent, tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=BORDER)
        self._build_content(app)
        self.refresh(app.data or {})


class FloatingWindow(_FloatingContent, tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.withdraw()
        self.overrideredirect(True)
        self.configure(bg=BORDER)
        self.on_save, self.on_close, self.on_open = app._save_settings, app.hide_floating, app.show_window
        self.alive = True
        self._poll_job = self._slide_job = None
        self._context_menu = None
        self.ticks = 0
        self.leave_since = self.hover_since = None
        self.edge = None
        self.shared = False  # 贴的边外侧是别的屏幕或任务栏
        self._build_content(app)
        self.attributes("-topmost", self.options["topmost"])
        self.strip = tk.Frame(self, bg=MUTED, cursor="hand2")  # 缩进后露出的细边
        self.strip.bind("<Enter>", lambda _: self.covered or self.menu_open or self.shared or self.reveal())
        self.refresh(app.data or {})
        self.deiconify()
        self.update_idletasks()
        self.border = 0 if _round_corners(self) else 1
        _set_alpha(self, self.options["opacity"])
        self.body.pack_configure(padx=self.border, pady=self.border)
        self._settle(self.options["x"], self.options["y"], save=False)
        self.body.bind("<Configure>", self._resize)
        # 子控件的事件也会经过所在顶层窗口的绑定标签, 绑在窗口上就覆盖了整张卡片和细边
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Double-Button-1>", lambda _: self.on_open())
        self.bind("<Button-3>", self._menu)
        self._poll_job = self.after(POLL_MS, self._poll)

    def refresh(self, d):
        super().refresh(d)
        color = temp_color(d.get("cpu_temp"))
        if str(self.strip.cget("bg")) != color:
            self.strip.config(bg=color)

    # ---------- 拖动、吸附与菜单 ----------
    def _press(self, event):
        self._hide_tips()
        if self.hidden or self.sliding or self.options["locked"]:
            return
        self.drag = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def _move(self, event):
        if self.drag:
            self.geometry(f"+{event.x_root - self.drag[0]}+{event.y_root - self.drag[1]}")

    def _release(self, _):
        if self.drag:
            self.drag = None
            self._settle(self.winfo_x(), self.winfo_y())

    def _settle(self, x, y, save=True):
        """把窗口放到 (x, y), 收回屏幕内并吸附到附近的边, 记下贴住的边用于自动隐藏。"""
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        if not _monitor_at(x + w // 2, y + h // 2, nearest=False):
            left, top, _, _ = primary_work_area(self)
            x, y = left + 40, top + 40
        self.work = work_area(self, x + w // 2, y + h // 2)
        x, y, edge = snap(x, y, w, h, self.work, self.winfo_pixels(SNAP))
        self.edge = edge
        self.shared = bool(edge) and not edge_is_free(edge, self.work)
        self.pos = (x, y)
        self._move_to(f"+{x}+{y}")
        self.leave_since = None
        if save:
            self.options.update(x=x, y=y)
            self.on_save()

    def _fit_position(self, width, height):
        # 勾选项目或长读数改变尺寸时留在原显示器；贴右边时保持右侧对齐。
        x, y = self.pos
        if self.edge == "right":
            x = self.work[2] - width
        return snap(x, y, width, height, self.work, 0)[:2]

    def _resize(self, event):
        if self.hidden or self.sliding or self.drag:
            return
        pos = self._fit_position(event.width + 2 * self.border, event.height + 2 * self.border)
        if pos != self.pos:
            self.pos = pos
            self.geometry(f"+{pos[0]}+{pos[1]}")

    def _menu(self, event):
        self._hide_tips()
        # Windows 会在 tk_popup 返回后才派发选中项的命令。下次弹出时再释放旧菜单，
        # 避免销毁尚未执行的回调，同时只保留一份菜单。
        if self._context_menu is not None:
            self._context_menu.destroy()
        menu = self._context_menu = tk.Menu(self.master, tearoff=0)
        self._vars = {}
        self._opacity = tk.DoubleVar(value=self.options["opacity"])
        menu.add_command(label="打开主窗口", command=self.on_open)
        menu.add_separator()

        def check(parent, key, label, value, enabled=True):
            var = self._vars[key] = tk.BooleanVar(self, value)
            parent.add_checkbutton(label=label, variable=var, command=lambda: self._toggle(key),
                                   state="normal" if enabled else "disabled")

        for key, label in (("topmost", "置顶显示"), ("autohide", "贴边自动隐藏"), ("locked", "锁定位置")):
            check(menu, key, label, self.options[key])
        items = tk.Menu(menu, tearoff=0)
        for key, label in ITEMS.items():
            check(items, "show_" + key, label, self.options["show_" + key], self._shown != (key,))
        routers = tk.Menu(items, tearoff=0)
        choices = self._routers()
        for key, name in choices.items():
            check(routers, key, name, key in self.router_names, self._shown != (key,))
        items.add_separator()
        items.add_cascade(label="路由器网速", menu=routers, state="normal" if choices else "disabled")
        menu.add_cascade(label="显示项目", menu=items)
        styles = tk.Menu(menu, tearoff=0)
        style = self._vars["style"] = tk.StringVar(self, self.options["style"])
        for value, label in (("standard", "标准样式"), ("simple", "简约样式")):
            styles.add_radiobutton(label=label, value=value, variable=style, command=lambda: self._toggle("style"))
        menu.add_cascade(label="显示样式", menu=styles)
        alpha = tk.Menu(menu, tearoff=0)
        for value in sorted({*OPACITIES, self.options["opacity"]}, reverse=True):
            alpha.add_radiobutton(label=f"{value:.0%}", value=value, variable=self._opacity,
                                  command=lambda v=value: self._set_opacity(v))
        menu.add_cascade(label="不透明度", menu=alpha)
        menu.add_separator()
        menu.add_command(label="关闭悬浮窗", command=self.on_close)
        self.menu_open = True
        try:
            menu.tk_popup(event.x_root, event.y_root)  # Windows 上菜单关闭后才返回
        finally:
            menu.grab_release()
            self.menu_open = False
            self.leave_since = None

    def _toggle(self, key):
        self.app._set_floating_option(key, self._vars[key].get())

    def _apply(self, key):
        if key == "topmost":
            if not self.hidden:  # 缩进时细边始终置顶, 滑出来再生效
                self.attributes("-topmost", self.options["topmost"])
        elif key == "autohide":
            if not self.options["autohide"]:
                self.reveal()
        elif key == "opacity":
            self.apply_opacity(self.options["opacity"])
        elif key == "locked":
            self.drag = None
        else:
            self.refresh(self.data)

    def apply_options(self, before):
        """选项在别处 (网页管理端) 被修改后, 按右键菜单相同的方式让已打开的窗口立即生效。"""
        for key in ("topmost", "autohide", "opacity", "locked"):
            if self.options.get(key) != before.get(key):
                if key in getattr(self, "_vars", {}):
                    self._vars[key].set(self.options[key])
                self._apply(key)
        self.refresh(self.data)

    def apply_opacity(self, value):
        if not self.sliding:  # 滑动中的渐变结束时自己会用到新值
            _set_alpha(self, value)

    def _set_opacity(self, value):
        self.app._set_floating_option("opacity", value)

    # ---------- 贴边自动隐藏 ----------
    def _poll(self):
        if not self.alive:
            return
        self._poll_job = self.after(POLL_MS, self._poll)
        self.ticks += 1
        if self.ticks % FULLSCREEN_EVERY == 0:
            self._check_fullscreen()
        if self.covered or self.drag or self.sliding or self.menu_open:
            return
        if not (self.options["autohide"] and self.edge):
            self.leave_since = None
            return
        px, py = self.winfo_pointerxy()
        x, y = self.winfo_rootx(), self.winfo_rooty()
        inside = x - 1 <= px <= x + self.winfo_width() and y - 1 <= py <= y + self.winfo_height()
        if self.hidden:
            if not self.shared:
                if inside:
                    self.reveal()
                return
            pad = self.winfo_pixels(SHARED_PAD)  # 细边只有几像素, 往右一推就过到隔壁屏幕, 放宽了才好停住
            near = x - pad <= px <= x + self.winfo_width() + pad and y - pad <= py <= y + self.winfo_height() + pad
            if not near:
                self.hover_since = None
            elif self.hover_since is None:
                self.hover_since = time.monotonic()
            elif time.monotonic() - self.hover_since >= SHARED_DWELL:
                self.reveal()
        elif inside:
            self.leave_since = None
        elif self.leave_since is None:
            self.leave_since = time.monotonic()
        elif time.monotonic() - self.leave_since >= HIDE_DELAY:
            self.conceal()

    def _check_fullscreen(self):
        """置顶 (缩进后的细边也始终置顶) 时会压在全屏游戏、视频上, 这时暂时藏起来, 退出全屏再出来。"""
        if self.drag or self.menu_open:
            return
        left, top, right, bottom = self.work
        covered = (self.options["topmost"] or self.hidden) and fullscreen_app_on(self, (left + right) // 2, (top + bottom) // 2)
        if covered == self.covered:
            return
        self.covered = covered
        self._hide_tips()
        self.leave_since = None
        # ctypes 直接 ShowWindow 会在 Tk 事件循环之外同步触发 <Unmap> 等 Python 回调，
        # 导致 PyEval_RestoreThread 致命错误。分层窗口透明度为 0 时鼠标穿透，恢复时也不抢焦点。
        _set_alpha(self, self.options["opacity"])

    def _move_to(self, spec):
        """连续改位置时 Tk 会合并成一次, 之前移动的 ConfigureNotify 回来又把位置改回旧值; 每次都立即生效。"""
        self.geometry(spec)
        self.update_idletasks()

    def _slide(self, start, end, done, fade=None):
        """从 start 滑到 end; fade=(起, 止) 时同时渐变不透明度。"""
        self.sliding = True
        began = time.monotonic()
        def step():
            self._slide_job = None
            if not self.alive:
                return
            p = min(1.0, (time.monotonic() - began) / SLIDE_TIME)
            t = 1 - (1 - p) ** 3  # 先快后慢
            if start != end:
                self._move_to(f"+{round(start[0] + (end[0] - start[0]) * t)}+{round(start[1] + (end[1] - start[1]) * t)}")
            if fade:
                _set_alpha(self, fade[0] + (fade[1] - fade[0]) * t)
            if p < 1:
                self._slide_job = self.after(FRAME_MS, step)
            else:
                done()  # done 里可能 update(), 结束前一直算在滑动中, 挡住轮询和 <Enter>
                self.sliding = False
        step()

    def conceal(self):
        """缩进屏幕外, 动画结束后整窗换成一条细边 (始终置顶, 免得被别的窗口盖住找不回来)。
        贴的边外侧是别的屏幕或任务栏时改为原地淡出, 不滑到隔壁屏幕上。"""
        if self.hidden or self.sliding or not self.edge:
            return
        self._hide_tips()
        w, h = self.winfo_width(), self.winfo_height()
        opacity = self.options["opacity"]
        def done():
            self.hidden = True
            self.body.pack_forget()
            self.strip.pack(fill="both", expand=True)
            if not self.border:
                _round_corners(self, False)
            self.update()  # 先在原尺寸下把细边颜色画满, 再缩小, 露出来的那条不会先白一下
            if not self.alive:
                return
            sx, sy, sw, sh = strip_rect(*self.pos, w, h, self.edge, self.work)
            self._move_to(f"{sw}x{sh}+{sx}+{sy}")
            if self.shared:
                _set_alpha(self, opacity)
            self.attributes("-topmost", True)
        if self.shared:
            self._slide(self.pos, self.pos, done, fade=(opacity, 0))
        else:
            self._slide(self.pos, tucked(*self.pos, w, h, self.edge, self.work), done)

    def reveal(self):
        if not self.hidden or self.sliding:
            return
        self.hidden = False
        self.leave_since = self.hover_since = None
        self.sliding = True  # 下面 update() 期间别让轮询、菜单等再进来
        self.strip.pack_forget()
        if not self.border:
            _round_corners(self)
        self._layout()
        self.attributes("-topmost", self.options["topmost"])
        self.update_idletasks()
        # 尺寸和起点一次设好: 先取消固定尺寸会让整张卡片在细边位置闪一下再跳出去
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.pos = self._fit_position(w, h)
        start = self.pos if self.shared else tucked(*self.pos, w, h, self.edge, self.work)
        if self.shared:
            _set_alpha(self, 0)  # 原地淡入
        self._move_to(f"{w}x{h}+{start[0]}+{start[1]}")
        self.lift()
        self.update()  # 放大后新增的部分要等重绘, 先在屏幕外画好再滑进来, 不然会白一下
        if not self.alive:
            return
        self._slide(start, self.pos, lambda: self.geometry(""),  # 取消固定尺寸, 恢复按内容计算
                    fade=(0, self.options["opacity"]) if self.shared else None)

    def present(self):
        """从主窗口/设置里再次打开: 已缩进的先滑出来。"""
        self.reveal()
        self.lift()

    def destroy(self):
        self.alive = False
        self._hide_tips()
        if self._context_menu is not None:
            self._context_menu.destroy()
            self._context_menu = None
        for job in (self._poll_job, self._slide_job):
            if job is not None:
                self.after_cancel(job)
        super().destroy()


class FloatingWindowMixin:
    def _set_floating_option(self, key, value):
        options = self.settings["floating"]
        if key.startswith("router:"):
            ident = key.removeprefix("router:")
            ids = options["router_ids"]
            if value:
                ids.append(ident)
            elif ident in ids:
                ids.remove(ident)
        else:
            options[key] = value
        settings.sync_floating_items(options, self.settings["routers"])
        if self.float_win is not None:
            self.float_win._apply(key)
            self.float_win.on_save()
        else:
            self._save_settings()
        self._sync_floating()

    def _sync_floating(self):
        window = getattr(self, "settings_win", None)
        if window is not None and window.winfo_exists():
            self._float_var.set(self.float_win is not None and self.float_win.winfo_exists())
            window.refresh_floating()

    def toggle_floating(self):
        if self.float_win is not None and self.float_win.winfo_exists():
            self.hide_floating()
        else:
            self.show_floating()

    def show_floating(self):
        if self.float_win is not None and self.float_win.winfo_exists():
            self.float_win.present()
            return
        self.settings["floating"]["enabled"] = True
        self._build_floating()
        self._save_settings()
        self._sync_floating()

    def _build_floating(self):
        self.float_win = FloatingWindow(self)

    def hide_floating(self):
        if self.float_win is not None and self.float_win.winfo_exists():
            self.float_win.destroy()
        self.float_win = None
        self.settings.setdefault("floating", {})["enabled"] = False
        self._save_settings()
        self._sync_floating()

    def _update_floating(self, d):
        if self.float_win is not None and self.float_win.winfo_exists():
            self.float_win.refresh(d)
        preview = getattr(getattr(self, "settings_win", None), "floating_preview", None)
        if preview is not None and preview.winfo_exists() and preview.winfo_ismapped():
            preview.refresh(d)
