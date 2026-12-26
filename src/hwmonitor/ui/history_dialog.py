"""历史曲线窗口: 温度、利用率和网速分图显示, 支持范围、显示间隔、显卡选择、悬停读数与 CSV 导出。"""
from bisect import bisect_left
from math import ceil, floor, log10
import time
import tkinter as tk
from tkinter import filedialog, ttk

from hwmonitor.core import history
from hwmonitor.ui.dialogs import place_window, scroll_canvas, segments, window_header
from hwmonitor.ui.display import short_gpu
from hwmonitor.ui.theme import (BG, BORDER, CARD, CHART_CPU, CHART_GPU, CHART_MEM, CHART_VRAM,
                                FG, MUTED, SUB, TRACK, set_icon, font as ui_font)


CHARTS = {"温度": (("cpu_temp", "CPU", CHART_CPU), ("gpu_temp", "显卡", CHART_GPU)),
          "利用率": (("cpu_load", "CPU", CHART_CPU), ("gpu_load", "显卡", CHART_GPU),
                    ("mem_load", "内存", CHART_MEM), ("gpu_mem_load", "显存", CHART_VRAM)),
          "网络": (("net_up", "上传", CHART_CPU), ("net_down", "下载", CHART_GPU))}


def chart_scale(metric, peak):
    if metric == "利用率":
        return "%", 1, 100
    if metric == "温度":
        return "°C", 1, max(10, ceil(peak / 10) * 10)
    factor, unit = 1, "B/s"
    for larger in ("KB/s", "MB/s", "GB/s"):
        if peak < factor * 1024:
            break
        factor *= 1024
        unit = larger
    maximum = max(1, peak / factor)
    step = 10 ** floor(log10(maximum)) / 2
    return unit, factor, ceil(maximum / step) * step


class HistoryDialogMixin:
    def show_history(self, target=None):
        if getattr(self, "history_win", None) and self.history_win.winfo_exists():
            if target:
                self.history_win.select_metric(target)
            self.history_win.deiconify()
            self.history_win.lift()
            self.history_win.focus_set()
            return
        w = self.history_win = tk.Toplevel(self.root)
        w.title("历史数据")
        w.configure(bg=BG)
        place_window(w, "720p", "540p", "480p", "400p")
        w.attributes("-topmost", self.root.attributes("-topmost"))
        set_icon(w)
        w.bind("<Escape>", lambda _: w.destroy())
        header = window_header(w, "历史趋势")
        controls = ttk.Frame(w, padding=("14p", 0, "14p", "8p"))
        controls.pack(fill="x")
        controls.columnconfigure(0, weight=1)
        metric, span, gpu_var = tk.StringVar(value="温度"), tk.StringVar(value="1 小时"), tk.StringVar()
        focus_key = None

        def select_metric(key):
            nonlocal focus_key
            canvas.yview_moveto(0)
            focus_key = None if key == "network" else key
            if key and key.startswith("gpu_"):
                gpu_var.set("")
                chosen_id[0] = self.gpu_cur or (self.data or {}).get("gpu_id")
            if key:
                snapshot.clear()
                metric.set("网络" if key == "network" else "温度" if key.endswith("_temp") else "利用率")
            else:
                schedule()

        w.select_metric = select_metric
        segments(controls, metric, CHARTS, lambda: select_metric(None)).grid(row=0, column=0, sticky="w")
        segments(controls, span, ("1 小时", "24 小时")).grid(row=0, column=1, sticky="e")
        interval = tk.StringVar(value="自动")
        intervals = {"原始": 0, "30 秒": 30, "1 分钟": 60, "5 分钟": 300, "15 分钟": 900}
        resolution = ttk.Frame(controls)
        resolution.grid(row=1, column=1, sticky="e", pady=("7p", 0))
        ttk.Label(resolution, text="显示间隔", foreground=SUB).pack(side="left", padx=(0, "5p"))
        ttk.Combobox(resolution, textvariable=interval, values=("自动", *intervals), state="readonly", width=9).pack(side="left")
        def display_interval():
            return intervals.get(interval.get(), 300 if span.get() == "24 小时" else 30)
        gpu_group = ttk.Frame(controls)
        gpu_group.grid(row=1, column=0, sticky="ew", padx=(0, "8p"), pady=("7p", 0))
        gpu_label = ttk.Label(gpu_group, foreground=SUB)
        gpu_label.pack(side="left")
        gpu = ttk.Combobox(gpu_group, textvariable=gpu_var, state="readonly", width=30)
        gpu_map = {}
        gpu_groups = {}
        chosen_id = [None]  # 上次选中的显卡身份; 显示名会随同名卡增减变化, 身份不会
        footer = ttk.Frame(w, padding=("14p", 0, "14p", "9p"))
        footer.pack(side="bottom", fill="x")
        axis = tk.Canvas(footer, bg=BG, height="20p", width=1, highlightthickness=0)
        axis.pack(fill="x")
        canvas = scroll_canvas(w)
        canvas.pack_configure(pady=(0, "3p"))
        def hover_hint():
            seconds = display_interval()
            if not seconds:
                return "显示原始曲线；移动鼠标查看原始读数，断连处留空。"
            label = f"{seconds // 60} 分钟" if seconds >= 60 else f"{seconds} 秒"
            return f"每 {label}精简绘制，保留高低点；移动鼠标查看原始读数。"
        hover_text = tk.StringVar(value=hover_hint())
        hover_label = ttk.Label(footer, textvariable=hover_text, foreground=SUB, wraplength=400)
        hover_label.pack(fill="x")
        hover_label.bind("<Configure>", lambda e: hover_label.configure(wraplength=max(100, e.width - 20)))
        chart = {}
        snapshot, line_cache = {}, {}
        pending = [None]
        def selected_rows():
            if span.get() == snapshot.get("span"):
                return snapshot["start"], snapshot["end"], snapshot["rows"]
            end = time.time()
            start = end - (86400 if span.get() == "24 小时" else 3600)
            rows = sorted(((t, v) for t, v in self.history if start <= t <= end), key=lambda row: row[0])
            devices = {v["gpu_id"]: v.get("gpu_name") for _, v in self.history if v.get("gpu_id")}
            snapshot.update(span=span.get(), start=start, end=end, rows=rows, times=[t for t, _ in rows], devices=devices)
            line_cache.clear()
            return start, end, rows
        def export():
            path = filedialog.asksaveasfilename(parent=w, title="导出当前范围", defaultextension=".csv", filetypes=[("CSV", "*.csv")])
            if path:
                _, _, rows = selected_rows()
                selected = gpu_map.get(gpu_var.get())
                selected_ids = gpu_groups.get(selected, (None, frozenset((selected,))))[1]
                filtered = [(t, history.filter_sample(values, selected_ids, (self.data or {}).get("net_selection")))
                            for t, values in rows]
                self._background(w, lambda: (history.export_csv(path, filtered), True)[1],
                                 lambda ok: hover_text.set("CSV 已导出" if ok else "导出失败，详见本地日志"))
        ttk.Button(header, text="导出 CSV…", command=export).pack(side="right")
        def draw(*_):
            if not w.winfo_exists():
                return
            start, end, rows = selected_rows()
            old_id = gpu_map.get(gpu_var.get()) or chosen_id[0] or (self.data or {}).get("gpu_id")
            gpu_groups.clear()
            gpu_groups.update(history.gpu_groups([*snapshot["devices"].items(), *self.gpu_list]))
            old_id = next((identity for identity, (_, members) in gpu_groups.items() if old_id in members), old_id)
            if focus_key and focus_key.startswith("gpu_") and old_id and old_id not in gpu_groups:
                # 跳转到已拔出的指定显卡时，不能悄悄显示第一块可用显卡的数据。
                gpu_groups[old_id] = ("已选显卡（暂未连接）", frozenset((old_id,)))
            names = [" ".join(name.casefold().split()) for name, _ in gpu_groups.values()]
            gpu_map.clear()
            gpu_map.update({f"{i + 1} · {name}" if names.count(" ".join(name.casefold().split())) > 1 else name: identity
                            for i, (identity, (name, _)) in enumerate(gpu_groups.items())})
            gpu.configure(values=list(gpu_map))
            gpu_var.set(next((n for n, h in gpu_map.items() if h == old_id), next(iter(gpu_map), "无显卡数据")))
            chosen_id[0] = gpu_map.get(gpu_var.get())
            selected = gpu_map.get(gpu_var.get())
            selected_ids = gpu_groups.get(selected, (None, frozenset((selected,))))[1]
            seconds = display_interval()
            view = (metric.get(), span.get(), selected_ids, seconds, focus_key)
            if chart.get("view") != view:
                hover_text.set(hover_hint())
                canvas.yview_moveto(0)
            if metric.get() == "网络":
                gpu_group.grid_remove()
            else:
                gpu_group.grid()
                if len(gpu_map) > 1:
                    gpu_label.config(text="显卡")
                    gpu.pack(side="left", padx=("6p", 0))
                else:
                    gpu.pack_forget()
                    gpu_label.config(text="显卡 · " + (short_gpu(gpu_var.get()) if selected else "暂无数据"))
            specs = CHARTS[metric.get()]
            if focus_key:
                # 目标面板置顶，保留同组曲线、共同刻度和悬停比较。
                specs = sorted(specs, key=lambda spec: spec[0] != focus_key)
            width, height = max(canvas.winfo_width(), 200), max(canvas.winfo_height(), 150)
            px = lambda points: canvas.winfo_pixels(f"{points}p")
            left, right = px(42), width - px(12)
            net_selection = (self.data or {}).get("net_selection")
            cache_key = (metric.get(), focus_key, right - left, selected_ids, net_selection, seconds)
            if line_cache.get("key") != cache_key:
                lines, peaks = [], {}
                for key, name, color in specs:
                    runs = history.segments(rows, key, start, end, right - left, selected, net_selection,
                                            gpu_ids=selected_ids, interval=seconds)
                    lines.append((key, name, color, runs))
                    peaks[key] = max((v for run in runs for _, v in run), default=None)
                line_cache.update(key=cache_key, lines=lines, peaks=peaks)
            lines = line_cache["lines"]
            maximum = max((v for v in line_cache["peaks"].values() if v is not None), default=0)
            unit, factor, hi = chart_scale(metric.get(), maximum)
            def reading(value):
                return f"{value / factor:.1f} {unit}" if value is not None else "—"
            canvas.delete("all")
            axis.delete("all")
            gap = px(6)
            height = max(height, px(90) * len(lines) + gap * (len(lines) - 1))
            canvas.configure(scrollregion=(0, 0, width, height))
            panel_height = (height - gap * (len(lines) - 1)) / len(lines)
            current = history.filter_sample(self.data or {}, selected_ids, net_selection)
            panels = []
            hover_points = []
            for index, (key, name, color, runs) in enumerate(lines):
                panel_top = index * (panel_height + gap)
                top, bottom = panel_top + px(28), panel_top + panel_height - px(10)
                panels.append((top, bottom))
                canvas.create_rectangle(0, panel_top, width - 1, panel_top + panel_height - 1,
                                        fill=CARD, outline=color if key == focus_key else BORDER, tags=("panel", key))
                mid = panel_top + px(13)
                canvas.create_oval(px(10), mid - px(3), px(16), mid + px(3), fill=color, outline="")
                title = name if metric.get() == "网络" else name + " " + metric.get()
                canvas.create_text(px(21), mid, text=title, anchor="w", fill=FG, font=ui_font(10, "bold"))
                peak = line_cache["peaks"][key]
                canvas.create_text(right, mid, text=f"当前  {reading(current.get(key))}      最高  {reading(peak)}",
                                   anchor="e", fill=SUB, font=ui_font(9))
                ticks = (0, .5, 1) if bottom - top >= px(45) else (0, 1)
                for fraction in ticks:
                    value = hi * fraction
                    y = bottom - (bottom - top) * fraction
                    label = f"{value:g}"
                    canvas.create_text(left - px(6), y, text=label, anchor="e", fill=MUTED, font=ui_font(8, numeric=True))
                    canvas.create_line(left, y, right, y, fill=TRACK, dash=(3, 4) if fraction else ())
                canvas.create_line(left, top, left, bottom, fill=TRACK)
                if peak is None:
                    canvas.create_text((left + right) / 2, (top + bottom) / 2,
                                       text="当前范围暂无数据", fill=MUTED, font=ui_font(9))
                for run in runs:
                    pts = []
                    for t, v in run:
                        value = min(hi, max(0, v / factor))
                        x = left + (t - start) / (end - start) * (right - left)
                        y = bottom - value / hi * (bottom - top)
                        pts.extend((x, y))
                        hover_points.append((x, y, t, v, name))
                    if len(pts) >= 4:
                        canvas.create_line(*pts, fill=color, width=px(1.5), joinstyle="round", tags=("series", key))
                    elif pts:
                        x, y = pts
                        canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="", tags=("series", key))
            for i in range(5):
                t = start + (end - start) * i / 4
                label = span.get() + "前" if i == 0 else "现在" if i == 4 else time.strftime("%H:%M", time.localtime(t))
                axis.create_text(left + (right - left) * i / 4, px(7), text=label,
                                 anchor="w" if i == 0 else "e" if i == 4 else "center", fill=SUB, font=ui_font(9))
            hover_points.sort(key=lambda point: point[0])
            chart.update(view=view, rows=rows, times=snapshot["times"], start=start, end=end, left=left, right=right,
                         specs=specs, selected_ids=selected_ids, factor=factor, unit=unit, panels=panels, interval=seconds,
                         hover_points=hover_points, point_xs=[point[0] for point in hover_points], hit_radius=px(4),
                         hi=hi, net_selection=net_selection)
            mouse_x, mouse_y = canvas.winfo_pointerxy()
            mouse_x -= canvas.winfo_rootx()
            mouse_y -= canvas.winfo_rooty()
            if 0 <= mouse_x < canvas.winfo_width() and 0 <= mouse_y < canvas.winfo_height():
                hover_at(mouse_x, mouse_y)

        def hover_at(mouse_x, mouse_y):
            if not chart or not chart["rows"]:
                return
            c = chart
            mouse_y = canvas.canvasy(mouse_y)
            radius = c["hit_radius"]
            # 保留顶点吸附，避免 24 小时视图中短暂的峰值被同一像素内的其他采样遮住。
            first = bisect_left(c["point_xs"], mouse_x - radius)
            last = bisect_left(c["point_xs"], mouse_x + radius)
            nearby = [point for point in c["hover_points"][first:last] if abs(point[1] - mouse_y) <= radius]
            x = min(c["right"], max(c["left"], mouse_x))
            at = c["start"] + (x - c["left"]) / (c["right"] - c["left"]) * (c["end"] - c["start"])
            if nearby:
                def distance(point):
                    return (point[0] - mouse_x) ** 2 + (point[1] - mouse_y) ** 2, -point[3]
                at = min(nearby, key=distance)[2]
            index = bisect_left(c["times"], at)
            candidates = c["rows"][max(0, index - 1):index + 1]
            t, values = min(candidates, key=lambda row: abs(row[0] - at))
            if abs(t - at) <= 35:
                x = c["left"] + (t - c["start"]) / (c["end"] - c["start"]) * (c["right"] - c["left"])
            canvas.delete("crosshair")
            for top, bottom in c["panels"]:
                canvas.create_line(x, top, x, bottom, fill=MUTED, dash=(3, 4), tags="crosshair")
            if abs(t - at) > 35:
                hover_text.set(time.strftime("%m-%d %H:%M:%S", time.localtime(at)) + " · 此时无采样")
                return
            items = [time.strftime("%m-%d %H:%M:%S", time.localtime(t))]
            if c["interval"]:
                items.append("原始采样")
            values = history.filter_sample(values, c["selected_ids"], c["net_selection"])
            for (key, name, color), (top, bottom) in zip(c["specs"], c["panels"]):
                v = values.get(key)
                if v is not None:
                    y = bottom - min(1, max(0, v / c["factor"] / c["hi"])) * (bottom - top)
                    canvas.create_oval(x - radius, y - radius, x + radius, y + radius, fill=color,
                                       outline=CARD, width=2, tags=("crosshair", "sample", key))
                items.append(name + (f" {v / c['factor']:.1f}{c['unit']}" if v is not None else " --"))
            hover_text.set(" · ".join(items))
        self._redraw_history = draw
        def schedule(*_):
            if pending[0] is not None:
                w.after_cancel(pending[0])
            def redraw():
                pending[0] = None
                draw()
            pending[0] = w.after(80, redraw)
        for var in (metric, span, interval):
            var.trace_add("write", schedule)
        gpu.bind("<<ComboboxSelected>>", schedule)
        canvas.bind("<Configure>", schedule)
        canvas.bind("<Motion>", lambda event: hover_at(event.x, event.y))
        def leave(_):
            canvas.delete("crosshair")
            hover_text.set(hover_hint())
        canvas.bind("<Leave>", leave)
        refresh_id = [None]
        def refresh():
            if w.winfo_exists():
                snapshot.clear()
                schedule()
                refresh_id[0] = w.after(5000, refresh)
        def cleanup(event):
            if event.widget is w:
                self._redraw_history = None
                for timer in (pending[0], refresh_id[0]):
                    if timer is not None:
                        w.after_cancel(timer)
        w.bind("<Destroy>", cleanup, add="+")
        if target:
            select_metric(target)
        refresh()
