"""桌面告警记录：按日期分组，筛选、翻页或向下浏览时保留当前记录快照。"""
from datetime import date, timedelta
import tkinter as tk
from tkinter import ttk

from hwmonitor.core.management import paginate
from hwmonitor.ui.dialogs import copy_text, place_window, segments, window_header
from hwmonitor.ui.theme import BG, CARD, FG, MUTED, ON_FG, RED, SELECT, SUB, TEMP_WARM, set_icon, font as ui_font


TYPES = {"温度": ("▲", RED), "风扇": ("◆", TEMP_WARM), "设备": ("●", ON_FG), "其他": ("■", SUB)}


def alert_type(message):
    # 历史库只保存原文；设备名称可能含有“温度”“风扇”等字样。
    if " · 上线：" in message or " · 下线：" in message or (" · " in message and message.endswith((" 上线", " 下线"))):
        return "设备"
    if "风扇仅" in message or "风扇异常" in message:
        return "风扇"
    if "温度" in message and "超过" in message:
        return "温度"
    return "其他"


class AlertsWindow(tk.Toplevel):
    def __init__(self, parent, runtime):
        super().__init__(parent)
        self.runtime = runtime
        self.page = 1
        self.rows = []
        self.revision = None
        self._job = None
        self.title("告警记录")
        self.configure(bg=BG)
        place_window(self, "615p", "480p", "470p", "320p")
        self.attributes("-topmost", parent.attributes("-topmost"))
        set_icon(self)
        header = window_header(self, "告警记录")
        self.latest = ttk.Button(header, text="查看最新", command=self.refresh_latest)
        self.latest.pack(side="right")
        self.note = ttk.Label(header, style="Hint.TLabel")
        self.note.pack(side="right", padx="8p")
        filters = ttk.Frame(self, padding=("14p", 0, "14p", "8p"))
        filters.pack(fill="x")
        self.category = tk.StringVar(self, "全部")
        self.query = tk.StringVar(self)
        segments(filters, self.category, ("全部", *TYPES)).pack(side="left")
        self.search = ttk.Entry(filters, textvariable=self.query, width=19)
        self.search.pack(side="right")
        ttk.Label(filters, text="搜索", foreground=SUB).pack(side="right", padx="6p")
        self.storage_note = ttk.Label(self, foreground=RED, wraplength=self.winfo_pixels("420p"))
        self.bind("<Control-f>", lambda _: self.search.focus_set())
        self.bind("<Escape>", lambda _: self.destroy())

        footer = ttk.Frame(self, padding=("14p", "9p"))
        footer.pack(side="bottom", fill="x")
        self.summary = ttk.Label(footer, style="Hint.TLabel")
        self.summary.pack(side="left")
        pages = ttk.Frame(footer)
        pages.pack(side="right")
        self.previous = ttk.Button(pages, text="上一页", command=lambda: self.show_page(self.page - 1))
        self.previous.pack(side="left")
        self.page_var = tk.StringVar(self)
        self.page_select = ttk.Combobox(pages, textvariable=self.page_var, state="readonly", width=4)
        self.page_select.pack(side="left", padx=("7p", "3p"))
        self.page_select.bind("<<ComboboxSelected>>", lambda _: self.show_page(int(self.page_var.get())))
        self.page_count = ttk.Label(pages)
        self.page_count.pack(side="left", padx=(0, "7p"))
        self.next = ttk.Button(pages, text="下一页", command=lambda: self.show_page(self.page + 1))
        self.next.pack(side="left")

        self.body = ttk.Frame(self, padding=("14p", 0))
        self.body.pack(fill="both", expand=True)
        self.text = tk.Text(self.body, bg=CARD, fg=FG, font=ui_font(10), wrap="char", state="disabled", width=1, height=1,
                            relief="flat", borderwidth=0, highlightthickness=0, padx="11p", pady="3p",
                            selectbackground=SELECT, selectforeground=FG, cursor="arrow")
        scrollbar = ttk.Scrollbar(self.body, orient="vertical", style="Thin.Vertical.TScrollbar", command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.text.pack(fill="both", expand=True)
        self.text.tag_configure("day", font=ui_font(11, "bold"), spacing1="7p", spacing3="5p")
        self.text.tag_configure("meta", font=ui_font(9), foreground=SUB, spacing1="6p", spacing3="2p")
        self.text.tag_configure("message", spacing3="7p", lmargin1="13p", lmargin2="13p")
        self.text.tag_configure("empty", foreground=MUTED, spacing1="32p", justify="center")
        for key, (_, color) in TYPES.items():
            self.text.tag_configure(key, foreground=color, font=ui_font(9, "bold"))
        self.text.tag_configure("copy", foreground=ON_FG)
        self.text.tag_bind("copy", "<Enter>", lambda _: self.text.configure(cursor="hand2"))
        self.text.tag_bind("copy", "<Leave>", lambda _: self.text.configure(cursor="arrow"))
        self.text.tag_bind("copy", "<Button-1>", self._copy)
        self.text.bind("<Configure>", self._align)
        self.category.trace_add("write", self._filter)
        self.query.trace_add("write", self._filter)
        self.refresh_latest()
        self._poll()

    def _align(self, event):
        self.text.tag_configure("meta", tabs=("58p", "left", max(1, event.width - self.winfo_pixels("27p")), "right"))

    def _copy(self, event):
        index = self.text.index(f"@{event.x},{event.y}")
        row = self.events.get(index.split(".")[0])
        if row:
            self.note.config(text=copy_text(self, row["time"] + "  " + row["message"]))
        return "break"

    def refresh_latest(self):
        self.rows = list(self.runtime.recent_alerts)
        self.revision = self.runtime.alert_revision
        self.latest.config(text="查看最新", style="TButton")
        self._filter()

    def _filter(self, *_):
        category, query = self.category.get(), self.query.get().strip().casefold()
        self.filtered = [row for row in self.rows if (category == "全部" or alert_type(row["message"]) == category)
                         and (not query or query in row["message"].casefold() or query in row["time"])]
        self.show_page(1)

    def show_page(self, page):
        result = paginate(self.filtered, page)
        self.page = result["page"]
        self.page_var.set(str(self.page))
        self.page_select.configure(values=tuple(str(i) for i in range(1, result["pages"] + 1)))
        self.page_count.configure(text=f'/ {result["pages"]} 页')
        self.previous.state(["!disabled"] if self.page > 1 else ["disabled"])
        self.next.state(["!disabled"] if self.page < result["pages"] else ["disabled"])
        start = (self.page - 1) * result["page_size"] + 1 if result["total"] else 0
        end = min(self.page * result["page_size"], result["total"])
        self.summary.configure(text=f'共 {result["total"]} 条  ·  当前 {start}–{end} 条' if end else "共 0 条")
        self.note.config(text="")
        self.events = {}
        today = date.today()
        dates = {today.isoformat(): "今天", (today - timedelta(days=1)).isoformat(): "昨天"}
        previous = None
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for event in result["items"]:
            day, _, clock = event["time"].partition(" ")
            if previous != day:
                title = dates[day] + "  ·  " + day if day in dates else day
                self.text.insert("end", title + "\n", "day")
                previous = day
            kind = alert_type(event["message"])
            self.events[self.text.index("end-1c").split(".")[0]] = event
            self.text.insert("end", TYPES[kind][0] + "  " + kind, ("meta", kind))
            self.text.insert("end", "\t" + clock + "\t", "meta")
            self.text.insert("end", "复制", ("meta", "copy"))
            self.text.insert("end", "\n", "meta")
            self.text.insert("end", event["message"] + "\n", "message")
        if not result["items"]:
            message = "没有匹配的告警，请调整筛选条件。" if self.rows else "暂无告警，监控服务会持续监测。"
            self.text.insert("end", message, "empty")
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)

    def _poll(self):
        error = self.runtime.alert_storage_error
        if error:
            self.storage_note.configure(text=error)
            self.storage_note.pack(before=self.body, anchor="w", padx="14p", pady=(0, "6p"))
        else:
            self.storage_note.pack_forget()
        if self.revision != self.runtime.alert_revision:
            if self.page == 1 and self.text.yview()[0] == 0 and not self.text.tag_ranges("sel"):
                self.refresh_latest()
            else:
                self.latest.config(text="有新告警 · 查看最新", style="Accent.TButton")
        self._job = self.after(1000, self._poll)

    def destroy(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        super().destroy()


class AlertsDialogMixin:
    def show_alerts(self):
        # 从设置打开时，告警窗口必须接管模态抓取，否则关闭和翻页都收不到事件。
        modal = self.root.grab_current()
        window = getattr(self, "alerts_win", None)
        if window is not None and window.winfo_exists():
            if not modal or modal is window:
                window.deiconify()
                window.lift()
                window.focus_set()
                return
            window.destroy()
        window = self.alerts_win = AlertsWindow(modal or self.root, self.runtime)
        if modal:
            def restore_grab(event):
                if event.widget is window and modal.winfo_exists():
                    modal.grab_set()
                    modal.focus_set()
            window.bind("<Destroy>", restore_grab, add="+")
            window.transient(modal)
            window.grab_set()
            window.focus_set()
