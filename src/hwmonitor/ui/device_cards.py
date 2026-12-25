"""主界面的设备卡片 (OpenWrt / 远程电脑 / TP-Link): 单行标题、详情、终端流量榜和在线状态变更提醒。"""
import queue
import tkinter as tk
from tkinter import font, ttk

from hwmonitor.ui.display import fmt_duration, fmt_gb, fmt_rate, temp_color
from hwmonitor.ui.terminal_window import TerminalWindow, wan_label
from hwmonitor.ui.theme import BORDER, BUTTON_HOVER, CARD, FG, FIELD, MUTED, RED, SUB, WAN_OK, font as ui_font


class TerminalPreview(tk.Frame):
    """主面板只放普通标签，滚轮始终交给外层画布。"""
    def __init__(self, parent, elide):
        super().__init__(parent, bg=CARD)
        self.elide = elide
        self.name_font = font.Font(font=ui_font(9))
        self.rows = []
        self.terminals = []
        self.hover_index = None
        self.tip = self.pending = None
        self.columnconfigure(0, weight=1)
        self.empty = tk.Label(self, bg=CARD, fg=MUTED, font=ui_font(8), pady="4p")
        self.headings = []
        for column, text in ((0, "设备"), (1, "↑ 上传"), (3, "↓ 下载")):
            label = tk.Label(self, text=text, bg=CARD, fg=MUTED, font=ui_font(8), anchor="e" if column else "w")
            label.grid(row=0, column=column, columnspan=2 if column else 1, sticky="ew")
            label.grid_remove()
            self.headings.append(label)
        self.headings[0].bind("<Configure>", self._fit_names)
        for index in range(5):
            cells = [tk.Label(self, bg=CARD, fg=SUB, font=self.name_font, anchor="w", width=1)]
            for _ in range(2):
                cells.append(tk.Label(self, bg=CARD, fg=FG, font=ui_font(9, "bold", numeric=True), width=5, anchor="e"))
                cells.append(tk.Label(self, bg=CARD, fg=MUTED, font=ui_font(8, numeric=True), width=4, anchor="w"))
            for column, cell in enumerate(cells):
                cell.grid(row=index + 1, column=column, sticky="nsew", ipady="2p")
                cell.grid_remove()
                cell.bind("<Enter>", lambda e, i=index: self._hover(i))
                for event in ("<Leave>", "<Unmap>", "<MouseWheel>"):
                    cell.bind(event, self._hide_tip)
            self.rows.append(cells)

    def refresh(self, terminals):
        preview = (terminals or [])[:5]
        if self.terminals == preview and preview:
            return
        index = self.hover_index
        if index is not None and (index >= len(preview) or any(
                preview[index][key] != self.terminals[index][key] for key in ("id", "name", "ip"))):
            self._hide_tip()
            if index < len(preview):
                self._hover(index)
        previous = self.terminals
        self.terminals = preview
        if len(previous) != len(preview):
            for label in self.headings:
                if preview:
                    label.grid()
                else:
                    label.grid_remove()
            for i, cells in enumerate(self.rows):
                for cell in cells:
                    if i < len(preview):
                        cell.grid()
                    else:
                        cell.grid_remove()
        if not preview:
            self.empty.configure(text="终端数据暂不可用" if terminals is None else "暂无在线终端")
            self.empty.grid(row=0, column=0, columnspan=5)
            return
        self.empty.grid_remove()
        for cells, terminal in zip(self.rows, preview):
            for column, key in ((1, "up"), (3, "down_rate")):
                number, unit, _ = fmt_rate(terminal[key])
                cells[column].configure(text=number, fg=FG if unit else MUTED)
                cells[column + 1].configure(text=unit)
        if [t["name"] for t in previous] != [t["name"] for t in preview]:
            self._fit_names()

    def _fit_names(self, _=None):
        width = max(0, self.headings[0].winfo_width() - self.winfo_pixels("4p"))
        for cells, terminal in zip(self.rows, self.terminals):
            cells[0].configure(text=self.elide(self.name_font, terminal["name"], width))

    def _hover(self, index):
        self._hide_tip()
        if index < len(self.terminals):
            self.hover_index = index
            for cell in self.rows[index]:
                cell.configure(bg=BUTTON_HOVER)
            self.pending = self.after(350, self._show_tip, index)

    def _show_tip(self, index):
        from hwmonitor.ui.floating import work_area
        self.pending = None
        if index >= len(self.terminals) or not self.winfo_viewable():
            return
        t = self.terminals[index]
        x, y = self.winfo_pointerxy()
        left, top, right, bottom = work_area(self, x, y)
        tip = self.tip = tk.Toplevel(self)
        tip.withdraw()
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        text = f"{t['name']}\n{t['ip'] or 'IP 未提供'}  ·  {t['id']}"
        tk.Label(tip, text=text, bg=FIELD, fg=FG, justify="left", font=ui_font(9), wraplength="220p",
                 padx="7p", pady="5p", highlightthickness=1, highlightbackground=BORDER).pack()
        tip.update_idletasks()
        x = max(left, min(x, right - tip.winfo_reqwidth()))
        y = y + 20 if y + 20 + tip.winfo_reqheight() <= bottom else max(top, y - tip.winfo_reqheight() - 6)
        tip.geometry(f"+{x}+{y}")
        tip.deiconify()

    def _hide_tip(self, _=None):
        if self.hover_index is not None:
            for cell in self.rows[self.hover_index]:
                cell.configure(bg=CARD)
            self.hover_index = None
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None

    def destroy(self):
        self._hide_tip()
        super().destroy()


class DeviceCardsMixin:
    def _device_notifications(self):
        groups = {}
        configs = {cfg["id"]: cfg for cfg in self.settings["routers"]}
        while True:
            try:
                event = self.collector.device_events.get_nowait()
            except queue.Empty:
                break
            cfg = configs.get(event["router_id"], {})
            if cfg.get("enabled") and cfg.get("notify_clients", True):
                groups.setdefault(event["router_id"], []).append(event)
        for ident, events in groups.items():
            parts = []
            for online, title in ((True, "上线"), (False, "下线")):
                names = [e["name"] for e in events if e["online"] == online]
                if names:
                    shown = "、".join(name[:24] for name in names[:4])
                    parts.append(title + "：" + shown + (f" 等 {len(names)} 台" if len(names) > 4 else ""))
            message = configs[ident]["name"] + " · " + "；".join(parts)
            self.runtime.record(message)
            if not self.tray.notify("设备在线状态变更", message, warning=False):
                self._flash(message)

    def _device_header(self, box, kind):
        """单行标题: 箭头 | 名称 (弹性占宽, 过长省略) | 利用率徽标 | 分隔线 | ↑ ↓ 网速。
        徽标和网速使用固定字符宽度, 多台设备上下对齐; 离线提示占用第二个徽标的位置, 不挤占名称。"""
        head = box.head
        box.arrow.pack_forget()
        box.title_label.pack_forget()
        box.arrow.grid(row=0, column=0, sticky="w", padx=(0, "4p"))
        box.title_label.config(width=1, anchor="w")
        box.title_label.grid(row=0, column=1, sticky="ew", padx=(0, "6p"))
        box.title_font = font.Font(font=box.title_label.cget("font"))
        box.device_name = ""
        box.fit_key = None
        head.columnconfigure(1, weight=1)
        metrics = tk.Frame(head, bg=CARD)
        metrics.grid(row=0, column=2)
        def chip(text, column):
            label = tk.Label(metrics, text=text, bg=FIELD, fg=SUB, font=ui_font(8, numeric=True),
                             width=6, padx="2p", pady="1p", anchor="center")
            label.grid(row=0, column=column, padx=(0 if column == 0 else "3p", 0))
            return label
        box.cpu_usage = chip("C --%", 0)
        if kind == "hwmonitor":
            box.gpu_usage = chip("G --%", 1)
        state = chip("", 1)
        if kind == "tplink":
            box.master.configure(highlightcolor=BORDER)
            box.cpu_usage.configure(bg=CARD, width=0, font=ui_font(8))
            box.status_dot = tk.Label(metrics, text="●", bg=CARD, fg=MUTED, font=ui_font(7), padx=0)
            box.status_dot.grid(row=0, column=1, padx=("5p", "2p"))
            state.configure(bg=CARD, width=0, font=ui_font(8), padx=0)
            state.grid_configure(column=2, padx=0)
            box.header_fields = {"clients", "wan_status"}
        state.text_font = font.Font(font=state.cget("font"))  # 截断网卡名时测量用
        if kind == "hwmonitor":
            state.grid_remove()  # 只在离线时替换显卡徽标
        box.header_state = state
        box.header_alert = False  # 徽标是否为需常显的状态提示 (离线、WAN 异常), 由 _set_header_state 维护
        box.header_divider = tk.Frame(head, bg=BORDER, width=1, height="12p")
        box.header_divider.grid(row=0, column=3, padx="6p")
        rates_frame = tk.Frame(head, bg=CARD)
        rates_frame.grid(row=0, column=4, sticky="e")
        box.header_rates = rates_frame
        rates = {}
        keys = ("net_up", "net_down") if kind == "hwmonitor" else ("up", "down_rate")
        for column, (key, arrow) in enumerate(zip(keys, ("↑", "↓"))):
            group = tk.Frame(rates_frame, bg=CARD)
            group.grid(row=0, column=column, padx=(0 if column == 0 else "4p", 0))
            tk.Label(group, text=arrow, bg=CARD, fg=SUB, font=ui_font(8, numeric=True)).pack(side="left")
            num = tk.Label(group, text="--", bg=CARD, fg=FG, font=ui_font(9, "bold", numeric=True), width=4, anchor="e")
            num.pack(side="left")
            unit = tk.Label(group, bg=CARD, fg=MUTED, font=ui_font(7, numeric=True), width=4, anchor="w")
            unit.pack(side="left", padx=("1p", 0))
            rates[key] = (num, unit)
        box.title_label.bind("<Configure>", lambda _: self._fit_device_name(box))
        box.sync_header = lambda: self._sync_device_header(box)
        box.sync_header()
        return state, rates

    @staticmethod
    def _sync_device_header(box):
        """TP-Link 展开后保留在线数和联网状态，其他设备只保留异常提示。"""
        expanded = bool(box.winfo_manager())
        offline = box.header_alert
        shown = {box.cpu_usage: not expanded, box.header_divider: not expanded, box.header_rates: not expanded,
                 box.header_state: offline or (not expanded and box.device_type != "hwmonitor")}
        if box.device_type == "tplink":
            shown[box.cpu_usage] = not expanded or "clients" in box.header_fields
            shown[box.header_state] = offline or not expanded or "wan_status" in box.header_fields
            shown[box.status_dot] = shown[box.header_state]
        if box.device_type == "hwmonitor":
            shown[box.gpu_usage] = not expanded and not offline  # 离线提示占用显卡徽标的位置
        for widget, show in shown.items():
            if show != bool(widget.winfo_manager()):
                if show:
                    widget.grid()
                else:
                    widget.grid_remove()

    def _set_header_state(self, box, text, color, alert):
        """更新状态徽标; 是否常显只看 alert, 不从文案反推。"""
        self._set(box.header_state, text, color)
        if box.header_alert != alert:
            box.header_alert = alert
            box.sync_header()

    def _fit_device_name(self, box):
        width = box.title_label.winfo_width()
        if box.fit_key == (box.device_name, width):  # 名称和宽度都没变时不必重新测量
            return
        box.fit_key = (box.device_name, width)
        text = self._elide(box.title_font, box.device_name, max(0, width - 4)) if width > 1 else box.device_name
        self._set(box.title_label, text)

    @staticmethod
    def _elide(fnt, text, available):
        """超出 available 像素时截断并加省略号。"""
        if fnt.measure(text) <= available:
            return text
        while text and fnt.measure(text + "…") > available:
            text = text[:-1]
        return text + "…"

    def _router_section(self, parent):
        vals = {}
        for key, title in (("temp", "温度"), ("cpu_load", "CPU"), ("mem_load", "内存"), ("load1", "负载"),
                           ("uptime", "运行时间"), ("nic", "WAN 网卡"), ("net", "WAN 网速")):
            frame = tk.Frame(parent, bg=CARD)
            frame.pack(fill="x", pady="1p")
            tk.Label(frame, text=title, bg=CARD, fg=SUB, font=ui_font(9)).pack(side="left")
            vals[key] = self._value(frame)
        return vals

    def _render_routers(self, routers):
        ids = {r.get("id", "primary") for r in routers}
        for ident in list(self.router_widgets):
            if ident not in ids:
                self.router_widgets.pop(ident)[0].master.destroy()
        self.router_order = [r.get("id", "primary") for r in routers]
        for r in routers:
            ident = r.get("id", "primary")
            kind = r.get("type", "openwrt")
            if ident in self.router_widgets and self.router_widgets[ident][0].device_type != kind:
                self.router_widgets.pop(ident)[0].master.destroy()
            if ident not in self.router_widgets:
                box = self._card(self.main_content, r.get("name") or "路由器", collapse_key="router:" + ident)
                box.device_type = kind
                state, rates = self._device_header(box, kind)
                if kind in ("hwmonitor", "tplink"):
                    box.pref_group = "device:" + ident
                    widgets = (state, rates, {})
                else:
                    widgets = (state, rates, self._router_section(box))
                self._bind_toggle(box)
                self.router_widgets[ident] = (box, widgets)
            box, widgets = self.router_widgets[ident]
            name = r.get("name") or "路由器"
            pref = self.settings["display"].get("router:" + ident, {})
            if box.device_name != (pref.get("name") or name):
                box.device_name = pref.get("name") or name
                self._fit_device_name(box)
            cpu = None if r["offline"] else r.get("cpu_load")
            if kind != "tplink":
                self._set(box.cpu_usage, "C --%" if cpu is None else f"C {cpu:.0f}%", MUTED if cpu is None else FG)
            if kind == "hwmonitor":
                gpu = None if r["offline"] else r.get("gpu_load")
                self._set(box.gpu_usage, "G --%" if gpu is None else f"G {gpu:.0f}%", MUTED if gpu is None else FG)
                self._render_remote(box, r, widgets)
            elif kind == "tplink":
                self._render_tplink(box, r, widgets)
            else:
                self._render_router(r, widgets, box)
        if self.terminal_windows:
            self._update_terminal_windows(routers)

    def _show_terminals(self, box):
        data = box.router_data
        ident = data["id"]
        win = self.terminal_windows.get(ident)
        if win is None:
            win = self.terminal_windows[ident] = TerminalWindow(self, data, box.device_name)
            def forget(event):
                if event.widget is win:
                    self.terminal_windows.pop(ident, None)
            win.bind("<Destroy>", forget)
        else:
            win.deiconify()
            win.lift()
            win.focus_set()

    def _update_terminal_windows(self, routers):
        devices = {r["id"]: r for r in routers if r.get("type") == "tplink"}
        for ident, win in list(self.terminal_windows.items()):
            if ident not in devices:
                win.destroy()
                continue
            data = devices[ident]
            pref = self.settings["display"].get("router:" + ident, {})
            win.refresh(data, pref.get("name") or data.get("name") or "路由器")

    def _render_remote(self, box, data, widgets):
        state, rates, vals = widgets
        self._set_header_state(box, "未连接" if data["offline"] else "", RED, data["offline"])
        self._render_rates(rates, data)
        rows = []
        for key, label in (("cpu_temp", "CPU 温度"), ("cpu_load", "CPU 利用率"),
                           ("gpu_temp", "显卡温度"), ("gpu_load", "显卡利用率"),
                           ("mem_load", "内存"), ("gpu_mem_load", "显存"),
                           ("cpu_fan", "CPU 风扇"), ("gpu_fan", "显卡风扇")):
            value = data[key]
            unit = "°C" if key.endswith("temp") else "RPM" if key.endswith("fan") else "%"
            text = "--" if value is None else f"{value:.0f} {unit}"
            if key in ("mem_load", "gpu_mem_load") and value is not None:
                prefix = "mem" if key == "mem_load" else "gpu_mem"
                gb = fmt_gb(data[prefix + "_used"], data[prefix + "_total"])
                text = (gb + "  " if gb else "") + text
            rows.append((key, label, text, temp_color(value) if unit == "°C" else MUTED if value is None else FG,
                         value if unit == "°C" else None))
        net = self._rate_text(data, "net_down", "net_up")
        rows.append(("net", "网速", net, MUTED if net == "--" else FG, None))
        for group in ("case_fans", "pumps"):
            for index, (name, rpm) in enumerate(data[group]):
                identities = data["sensor_ids"][group]
                identity = identities[index] if index < len(identities) else name
                rows.append((group + ":" + identity, name, f"{rpm:.0f} RPM", FG, None))
        for index, (kind, name, temp) in enumerate(data["extra_temps"]):
            identities = data["sensor_ids"]["extra_temps"]
            identity = identities[index] if index < len(identities) else kind + ":" + name
            rows.append(("temp:" + identity, name, f"{temp:.0f} °C", temp_color(temp), temp))
        self._rows(box, rows, "暂无传感器数据", self._value)
        vals.clear()
        vals.update(box._vals)

    def _render_tplink(self, box, data, widgets):
        _, rates, vals = widgets
        box.router_data = data
        self._render_rates(rates, data)
        connected = data.get("wan_connected")
        alert = data["offline"] or connected is False or data.get("wan_status") in ("0", "2", "3", "4")
        color = RED if alert else WAN_OK if connected else MUTED
        clients = data.get("clients")
        status = data.get("status") or ("未连接" if data["offline"] else "")
        seconds = data.get("wan_uptime")
        uptime = "--" if seconds is None else "不足 1 分" if seconds < 60 else fmt_duration(seconds).split("分")[0] + "分"
        rows = self._visible_rows(box, [
            ("status", "连接状态", status, RED if data["offline"] else SUB, None),
            ("wan_status", "联网状态", wan_label(data), color, None),
            ("clients", "在线设备", "--" if clients is None else str(clients), FG, None),
            ("net", "WAN 网速", "", FG, None),
            ("wan_ip", "WAN IP", data.get("wan_ip") or "--", SUB, None),
            ("wan_uptime", "WAN 在线时长", uptime, SUB, None)])
        # 显式改名或排序的字段保留在正文，以免固定的标题徽标覆盖用户设置。
        box.header_fields = {key for key, name, *_ in rows
                             if (key, name) in (("clients", "在线设备"), ("wan_status", "联网状态"))
                             and "order" not in self.settings["display"].get(f"sensor:{box.pref_group}:{key}", {})}
        count = "--" if clients is None else str(clients)
        self._set(box.cpu_usage, f"{count} 台", MUTED if clients is None else SUB)
        self._set(box.status_dot, "●", color)
        self._set_header_state(box, wan_label(data), RED if alert else SUB, alert)
        box.sync_header()
        if not hasattr(box, "tplink_info"):
            box.tplink_info = tk.Frame(box, bg=CARD)
            box.tplink_info.pack(fill="x")
        fields = [(key, name) for key, name, *_ in rows if key not in box.header_fields
                  and (key != "status" or status) and not (key == "wan_status" and alert)]
        if getattr(box, "info_fields", None) != fields:
            box.info_fields = fields
            self._layout_tplink_info(box, vals)
        for key, name, text, fg in rows:
            if key in vals:
                self._set(vals[key], text, fg)
        self._render_rates(box.wan_rates, data)
        self._render_terminal_ranking(box, None if data["offline"] else data.get("terminals"))

    @staticmethod
    def _layout_tplink_info(box, vals):
        info = box.tplink_info
        for child in info.winfo_children():
            child.destroy()
        vals.clear()
        box.wan_rates = {}
        info.columnconfigure((0, 1), weight=1, uniform="wan")
        slot = 0
        for key, name in box.info_fields:
            wide = key in ("net", "status")
            if wide and slot % 2:
                slot += 1
            line = tk.Frame(info, bg=CARD)
            line.grid(row=slot // 2, column=slot % 2, columnspan=2 if wide else 1, sticky="ew", pady=(0, "4p"))
            slot += 2 if wide else 1
            if key == "net":
                line.columnconfigure((0, 1), weight=1, uniform="rates")
                if name != "WAN 网速":
                    tk.Label(line, text=name, bg=CARD, fg=SUB, font=ui_font(8)).grid(row=0, columnspan=2, sticky="w")
                for column, (metric, title) in enumerate((("up", "↑ 上传"), ("down_rate", "↓ 下载"))):
                    tk.Label(line, text=title, bg=CARD, fg=MUTED, font=ui_font(9)).grid(row=1, column=column, sticky="w")
                    reading = tk.Frame(line, bg=CARD)
                    reading.grid(row=2, column=column, sticky="w")
                    num = tk.Label(reading, bg=CARD, fg=FG, font=ui_font(12, "bold", numeric=True))
                    unit = tk.Label(reading, bg=CARD, fg=MUTED, font=ui_font(8, "bold", numeric=True))
                    num.pack(side="left")
                    unit.pack(side="left", anchor="s", padx=("2p", 0), pady=(0, "1p"))
                    box.wan_rates[metric] = num, unit
                continue
            if key != "status" or name != "连接状态":
                title = "在线" if name == "WAN 在线时长" else name
                tk.Label(line, text=title, bg=CARD, fg=MUTED, font=ui_font(8)).pack(side="left", padx=(0, "3p"))
            label = vals[key] = tk.Label(line, bg=CARD, fg=SUB, font=ui_font(8), anchor="w", justify="left", width=1)
            label.pack(fill="x", expand=True)
            label.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width - 4)))

    def _render_terminal_ranking(self, box, terminals):
        if not hasattr(box, "terminal_panel"):
            tk.Frame(box, bg=BORDER, height=1).pack(fill="x")
            heading = tk.Frame(box, bg=CARD)
            heading.pack(fill="x", pady="3p")
            tk.Label(heading, text="终端流量 TOP 5", bg=CARD, fg=MUTED, font=ui_font(9, "bold")).pack(side="left")
            box.show_terminals = ttk.Button(heading, text="查看全部 ›", style="CardLink.TButton", cursor="hand2",
                                            command=lambda: self._show_terminals(box))
            box.show_terminals.pack(side="right")
            box.terminal_panel = TerminalPreview(box, self._elide)
            box.terminal_panel.pack(fill="x")
        box.terminal_panel.refresh(terminals)

    @staticmethod
    def _rate_text(d, down, up):
        """展开内容里的网速行: "↑ 5.1 KB/s  ↓ 52 KB/s", 都没有数据时为 "--"。"""
        if d.get(down) is None and d.get(up) is None:
            return "--"
        parts = []
        for key, arrow in ((up, "↑"), (down, "↓")):
            num, unit, _ = fmt_rate(d.get(key))
            parts.append(f"{arrow} {num} {unit}".rstrip())
        return "  ".join(parts)

    def _render_router(self, r, widgets, box):
        state, rates, vals = widgets
        text = "未连接" if r["offline"] else r["nic"] or ""
        # 徽标固定宽度, 各设备的列保持对齐; pppoe-wan 等较长的网卡名截断显示。
        fnt = state.text_font
        text = self._elide(fnt, text, fnt.measure("0") * int(state.cget("width")))
        self._set_header_state(box, text, RED if r["offline"] else MUTED, r["offline"])
        self._render_rates(rates, r)
        nic = None if r["offline"] else r["nic"]
        self._set(vals["nic"], nic or "--", MUTED if nic is None else FG)
        net = self._rate_text(r, "down_rate", "up")
        self._set(vals["net"], net, MUTED if net == "--" else FG)
        self._set(vals["temp"], "--" if r["temp"] is None else f"{r['temp']:.0f} °C", temp_color(r["temp"]))
        cpu = r["cpu_load"]
        self._set(vals["cpu_load"], "--" if cpu is None else f"{cpu:.0f} %", MUTED if cpu is None else FG)
        mem = r["mem_load"]
        gb = fmt_gb(r["mem_used"], r["mem_total"])
        self._set(vals["mem_load"], "--" if mem is None else (gb + "  " if gb else "") + f"{mem:.0f} %",
                  MUTED if mem is None else FG)
        load = r["load1"]
        self._set(vals["load1"], "--" if load is None else f"{load:.2f}", MUTED if load is None else FG)
        up = r["uptime"]
        text = "--" if up is None else f"{int(up // 86400)}天{int(up % 86400 // 3600)}小时{int(up % 3600 // 60)}分"
        self._set(vals["uptime"], text, MUTED if up is None else FG)
