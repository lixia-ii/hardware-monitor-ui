"""硬件信息：后台读取系统和设备清单，支持按设备复制和分组浏览。"""
import ctypes
import tkinter as tk
from tkinter import ttk

from hwmonitor.sensors import hwinfo
from hwmonitor.ui.dialogs import copy_text, place_window, scroll_canvas, window_header
from hwmonitor.ui.theme import BG, BORDER, CARD, FG, RED, SUB, set_icon, font as ui_font


GROUPS = (("核心硬件", ("处理器", "主板", "内存", "显卡")), ("存储设备", ("磁盘",)),
          ("显示设备", ("显示器",)), ("网络设备", ("网卡",)), ("音频设备", ("声卡",)))


class InfoWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.details = []
        self.collapsed = {"网络设备", "音频设备"}
        self.title("硬件信息")
        self.configure(bg=BG)
        self.attributes("-topmost", app.root.attributes("-topmost"))
        set_icon(self)
        place_window(self, "645p", "510p", "420p", "270p")
        self.bind("<Escape>", lambda _: self.destroy())
        header = window_header(self, "硬件信息")
        self.copy_all = ttk.Button(header, text="复制全部", style="Accent.TButton", command=self._copy_all)
        self.copy_all.pack(side="right")
        self.refresh = ttk.Button(header, text="刷新", command=self.load)
        self.refresh.pack(side="right", padx="7p")
        self.note = ttk.Label(header, style="Hint.TLabel")
        self.note.pack(side="right")
        self.canvas = scroll_canvas(self)
        content = tk.Frame(self.canvas, bg=BG)
        item = self.canvas.create_window(0, 0, anchor="nw", window=content)
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(item, width=e.width))
        content.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=(0, 0, e.width, e.height)))
        self.bind("<FocusIn>", self._reveal, add="+")
        summary = tk.Frame(content, bg=CARD, padx="14p", pady="10p", highlightbackground=BORDER, highlightthickness=1)
        summary.pack(fill="x")
        self.model = self._label(summary, "正在读取硬件信息…", ui_font(13, "bold"))
        self.system = self._label(summary, "", ui_font(10), SUB)
        self.uptime = self._label(summary, "", ui_font(9), SUB)
        self.listing = tk.Frame(content, bg=BG)
        self.listing.pack(fill="x")
        self._tick()
        self.load()

    @staticmethod
    def _label(parent, text, font, color=FG):
        label = tk.Label(parent, text=text, bg=CARD, fg=color, anchor="w", justify="left", font=font, wraplength="280p")
        label.pack(fill="x")
        label.bind("<Configure>", lambda e: label.config(wraplength=max(1, e.width - 6)))
        return label

    def _tick(self):
        ticks = ctypes.windll.kernel32.GetTickCount64
        ticks.restype = ctypes.c_ulonglong
        s = ticks() // 1000
        self.uptime.configure(text=f"已运行  {s // 86400} 天 {s % 86400 // 3600} 小时 {s % 3600 // 60:02} 分 {s % 60:02} 秒")
        self.after(1000, self._tick)

    def _reveal(self, event):
        widget = event.widget
        if not str(widget).startswith(str(self.listing) + ".") or widget is not self.focus_get():
            return
        offset = widget.winfo_rooty() - self.canvas.winfo_rooty()
        overflow = offset + widget.winfo_height() - self.canvas.winfo_height()
        if offset < 0 or overflow > 0:
            self.canvas.yview_scroll(offset if offset < 0 else overflow, "units")

    def load(self):
        self.refresh.state(["disabled"])
        self.copy_all.state(["disabled"])
        self.note.config(text="读取中…")
        self.app._background(self, hwinfo.load, self._fill)

    def _fill(self, info):
        self.refresh.state(["!disabled"])
        self.note.config(text="")
        self.details = []
        for child in self.listing.winfo_children():
            child.destroy()
        if not info or info.get("error"):
            self.refresh.config(text="重试")
            self.system.config(fg=RED, text=(info or {}).get("error") or "读取失败，请重试。")
            self.model.config(text="无法读取硬件信息")
            self.canvas.yview_moveto(0)
            return
        self.refresh.config(text="刷新")
        self.copy_all.state(["!disabled"])
        self.model.config(text=info["model"])
        self.system.config(fg=SUB, text=info["os"])
        self.details = info["details"]
        by_name = dict(self.details)
        for title, keys in GROUPS:
            rows = [(key, by_name[key]) for key in keys if key in by_name]
            if rows:
                self._group(title, rows)

    def _group(self, title, rows):
        box = tk.Frame(self.listing, bg=BG)
        box.pack(fill="x", pady=("9p", 0))
        head = tk.Frame(box, bg=BG, cursor="hand2", takefocus=True)
        head.pack(fill="x", pady=(0, "4p"))
        open_icon, closed_icon, face = self.app._chevrons()
        arrow = tk.Label(head, bg=BG, fg=SUB, font=face)
        arrow.pack(side="left", padx=(0, "5p"))
        title_label = tk.Label(head, text=title, bg=BG, fg=FG, font=ui_font(10, "bold"))
        title_label.pack(side="left")
        card = tk.Frame(box, bg=BORDER, padx=1, pady=1)
        for key, values in rows:
            for i, text in enumerate(values or ["--"]):
                label = f"{key} {i + 1}" if len(values) > 1 else key
                row = tk.Frame(card, bg=CARD, padx="11p", pady="6p")
                row.pack(fill="x", pady=(1 if card.pack_slaves() else 0, 0))
                tk.Label(row, text=label, width=9, anchor="w", bg=CARD, fg=SUB, font=ui_font(9)).pack(side="left")
                button = ttk.Button(row, text="复制", style="CardLink.TButton", command=lambda v=text: self._copy(v))
                button.pack(side="right", padx=("6p", 0))
                if not values:
                    button.state(["disabled"])
                self._label(row, text, ui_font(10))

        def show():
            closed = title in self.collapsed
            arrow.configure(text=closed_icon if closed else open_icon)
            if closed:
                card.pack_forget()
            else:
                card.pack(fill="x")
        def toggle(_):
            self.collapsed.symmetric_difference_update({title})
            show()
            return "break"
        for widget in (head, arrow, title_label):
            widget.bind("<Button-1>", toggle)
        head.bind("<Return>", toggle)
        head.bind("<space>", toggle)
        head.bind("<FocusIn>", lambda _: title_label.configure(underline=0))
        head.bind("<FocusOut>", lambda _: title_label.configure(underline=-1))
        show()

    def _copy(self, value):
        self.note.config(text=copy_text(self, value))

    def _copy_all(self):
        lines = [label.cget("text") for label in (self.model, self.system, self.uptime)]
        for label, values in self.details:
            lines.extend(f"{label}：{value}" for value in values or ["--"])
        self._copy("\n".join(lines))


class InfoWindowMixin:
    def show_info(self):
        if getattr(self, "info_win", None) and self.info_win.winfo_exists():
            self.info_win.deiconify()
            self.info_win.lift()
            self.info_win.focus_set()
            return
        self.info_win = InfoWindow(self)
