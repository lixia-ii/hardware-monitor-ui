"""TP-Link 在线终端详情。仅使用主窗口收到的采集快照。"""
import ipaddress
import tkinter as tk
from tkinter import ttk

from hwmonitor.ui.display import fmt_rate
from hwmonitor.ui.theme import BG, CARD, FIELD, SUB, font, set_icon


def rate_text(value):
    return " ".join(fmt_rate(value)[:2]).strip()


def _address_key(terminal):
    try:
        address = ipaddress.ip_address(terminal["ip"])
        return address.version, int(address)
    except ValueError:
        return 0, terminal["ip"]


def wan_label(data):
    if data["offline"]:
        return "未连接"
    return {"0": "WAN断开", "1": "已联网", "2": "连接中", "3": "断开中", "4": "WAN异常"}.get(
        data.get("wan_status"), "状态未知")


class TerminalWindow(tk.Toplevel):
    columns = {"name": "设备名称", "ip": "IP 地址", "id": "MAC 地址", "up": "↑ 上传", "down_rate": "↓ 下载"}

    def __init__(self, app, data, name):
        super().__init__(app.root)
        self.withdraw()
        self.configure(bg=BG)
        self.attributes("-topmost", app.root.attributes("-topmost"))
        app._size_dialog(self, "630p", "390p")
        self.bind("<Escape>", lambda _: self.destroy())
        self.sort_key = None
        self.descending = True
        self.terminals = None
        self.query = tk.StringVar(self)
        body = ttk.Frame(self, padding="12p")
        body.pack(fill="both", expand=True)
        self.summary = ttk.Label(body, font=font(10, "bold"))
        self.summary.pack(fill="x", pady=(0, "10p"))
        tools = ttk.Frame(body)
        tools.pack(fill="x", pady=(0, "8p"))
        ttk.Label(tools, text="搜索名称、IP 或 MAC").pack(side="left", padx=(0, "6p"))
        ttk.Button(tools, text="按总速率排序", command=lambda: self.sort(None)).pack(side="right", padx=("6p", 0))
        self.search = ttk.Entry(tools, textvariable=self.query, width=10)
        self.search.pack(fill="x", expand=True)
        self.bind("<Control-f>", self._focus_search)
        self.note = ttk.Label(body, style="Hint.TLabel", wraplength=self.winfo_pixels("550p"))
        self.note.pack(side="bottom", fill="x", pady=("7p", 0))
        self.note.bind("<Configure>", lambda e: self.note.configure(wraplength=max(1, e.width)))
        table = ttk.Frame(body)
        table.pack(fill="both", expand=True)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        tree = self.tree = ttk.Treeview(table, show="headings", columns=tuple(self.columns),
                                        style="Router.Treeview", selectmode="browse")
        tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=tree.xview)
        def xview(first, last):
            horizontal.set(first, last)
            if float(first) > 0 or float(last) < 1:
                horizontal.grid(row=1, column=0, sticky="ew")
            else:
                horizontal.grid_remove()
        tree.configure(yscrollcommand=scroll.set, xscrollcommand=xview)
        for key, width in zip(self.columns, (105, 104, 130, 86, 86)):
            anchor = "e" if key in ("up", "down_rate") else "w"
            size = self.winfo_pixels(f"{width}p")
            tree.column(key, anchor=anchor, width=size, minwidth=size, stretch=key == "name")
            tree.heading(key, anchor=anchor, command=lambda k=key: self.sort(k))
        tree.tag_configure("even", background=FIELD)
        tree.tag_configure("odd", background=CARD)
        tree.bind("<<TreeviewSelect>>", lambda _: self._selection())
        tree.bind("<Button-3>", self._menu)
        self.query.trace_add("write", lambda *_: self._refresh(reset=True))
        self.refresh(data, name)
        app.center_on_main(self)
        self.deiconify()
        set_icon(self)
        self.search.focus_set()

    def _focus_search(self, _):
        self.search.focus_set()
        self.search.selection_range(0, "end")
        return "break"

    def refresh(self, data, name):
        self.title(f"{name} · 在线终端")
        count = data.get("clients")
        self.summary.configure(text=f"{wan_label(data)}    在线 {count if count is not None else '--'} 台"
                                    f"      ↑ {rate_text(data.get('up'))}      ↓ {rate_text(data.get('down_rate'))}")
        terminals = None if data["offline"] else data.get("terminals")
        if terminals != self.terminals or not hasattr(self, "matches"):
            self.terminals = terminals
            self._refresh()

    def sort(self, key):
        self.descending = not self.descending if key and self.sort_key == key else key in ("up", "down_rate")
        self.sort_key = key
        self._refresh(reset=True)

    def _refresh(self, reset=False):
        key = self.sort_key
        for col, title in self.columns.items():
            marker = (" ▼" if self.descending else " ▲") if col == key else ""
            self.tree.heading(col, text=title + marker)
        query = self.query.get().strip().casefold()
        rows = [t for t in self.terminals or [] if not query or query in t["name"].casefold()
                or query in t["ip"] or query.replace("-", ":") in t["id"].casefold()]
        if key in ("up", "down_rate"):
            rows.sort(key=lambda t: (t[key] is None, (t[key] or 0) * (-1 if self.descending else 1)))
        elif key == "ip":
            rows.sort(key=_address_key, reverse=self.descending)
        elif key:
            rows.sort(key=lambda t: t[key].casefold(), reverse=self.descending)
        self.matches = {t["id"]: t for t in rows}
        tree = self.tree
        previous = tree.get_children()
        first = 0 if reset else round(tree.yview()[0] * len(previous))
        for ident in previous:
            if ident not in self.matches:
                tree.delete(ident)
        for i, t in enumerate(rows):
            ident = t["id"]
            if tree.exists(ident):
                tree.move(ident, "", i)
            else:
                tree.insert("", i, iid=ident)
            tree.item(ident, values=(t["name"], t["ip"] or "--", ident, rate_text(t["up"]), rate_text(t["down_rate"])),
                      tags=("odd" if i % 2 else "even",))
        tree.yview_moveto(first / max(1, len(rows)))
        self._selection()

    def _selection(self):
        selected = self.tree.selection()
        if self.terminals is None:
            text = "终端数据暂不可用"
        elif not self.terminals:
            text = "暂无在线终端"
        elif not self.matches:
            text = "没有匹配的终端"
        elif selected:
            t = self.matches[selected[0]]
            text = f"{t['name']}  ·  {t['ip'] or 'IP 未提供'}  ·  {t['id']}"
        else:
            text = f"显示 {len(self.matches)} / {len(self.terminals)} 台  ·  点击表头排序，右键复制设备信息"
        self.note.configure(text=text)

    def _menu(self, event):
        ident = self.tree.identify_row(event.y)
        if not ident:
            return
        self.tree.selection_set(ident)
        terminal = self.matches[ident]
        menu = tk.Menu(self, tearoff=False, bg=CARD, fg=SUB)
        for key in ("name", "ip", "id"):
            value = terminal[key]
            menu.add_command(label="复制" + self.columns[key], state="normal" if value else "disabled",
                             command=lambda text=value: self._copy(text))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.destroy()

    def _copy(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
