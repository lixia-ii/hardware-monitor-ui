"""Isolated GUI integration check. --preview keeps the fixture UI open for visual QA."""
import json
import os
import queue
from pathlib import Path
import socket
import sys
import threading
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["HARDWARE_MONITOR_DATA_DIR"] = str(ROOT / ".build" / "test-data")
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from tests.support import sample_tree
from hwmonitor import paths, settings
from hwmonitor.core import diagnostics
from hwmonitor.sensors import openwrt, reading, remote, tplink
from hwmonitor.system import credentials
from hwmonitor.ui import floating as floating_mod, main_window
from tkinter import ttk

diagnostics.setup_logging()
failures = []
tree = sample_tree()
CPU_NAME = "AMD Ryzen 7 7800X3D 8-Core Processor"
tree["Children"][0]["Text"] = CPU_NAME
tree["Children"].append({"HardwareId": "/lpc/0", "Text": "Board", "Children": [
    {"Text": "CPU Fan", "Value": "1200 RPM", "Type": "Fan"},
    {"Text": "Case Fan", "Value": "800 RPM", "Type": "Fan"}]})


def read(gpu_id=None, nic_ids=None, source=None):
    with patch("hwmonitor.sensors.reading._lhm") as lhm, patch("hwmonitor.sensors.nvidia.cards", return_value=[]):
        out = {"temps": [], "fans": [], "loads": [], "data": [], "extra": {}, "hw": [], "by_id": True}
        reading._walk(tree, None, out)
        lhm.return_value = out
        return original_read(gpu_id, nic_ids)


def record_error(*args):
    failures.append("".join(traceback.format_exception(*args)))


original_read = reading.read
with socket.socket() as probe:  # 传感器数据接口用空闲端口, 不与本机已有服务冲突
    probe.bind(("127.0.0.1", 0))
    WEB_PORT = probe.getsockname()[1]
with patch("hwmonitor.sensors.remote.Device.read", side_effect=lambda *args, **kwargs: remote.empty_reading()), patch("hwmonitor.core.collector.reading.read", side_effect=read), patch("hwmonitor.system.autostart.sync"), patch("hwmonitor.system.autostart.is_enabled", return_value=False), patch("hwmonitor.system.pawnio.status", return_value="ok"), patch("hwmonitor.settings.load", side_effect=lambda: settings.validate({"web": {"port": WEB_PORT}})):
    app = main_window.MainWindow()
    app.root.title("硬件监控 · 开发验证")
    app.root.report_callback_exception = record_error
    now = time.time()
    app.history.extend((now - (17280 - i) * 5, {"cpu_temp": 96 if i % 499 == 0 else 50 + i % 20,
                        "gpu_temp": 60 + i % 15, "cpu_load": i % 100, "gpu_load": i % 80,
                        "mem_load": 50, "gpu_mem_load": 20, "net_up": (i % 10) * 1024 ** 2,
                        "net_down": (i % 20) * 1024 ** 2,
                        "gpu_id": "/gpu-nvidia/0" if i < 8640 else "nvidia:UUID-FIXTURE", "gpu_name": "NVIDIA one",
                        "net_selection": None}) for i in range(17280))

    def check_display_changes():
        root = app.root
        display = main_window.DesktopDisplay
        bounds = main_window.WindowBounds
        assert main_window.fit_window(bounds(600, 400, -1600, 100), (0, 0, 1000, 700),
                                      (400, 267), (16, 40)) == bounds(600, 400, 192, 130)
        assert main_window.fit_window(bounds(1500, 900, -1910, 10), (-1920, 0, -640, 760),
                                      (400, 267), (16, 40)) == bounds(1264, 720, -1920, 0)
        collector, web, tray = app.collector, app.web, app.tray
        original_display, original_scale = app._display, app._ui_scale
        local = display(96, (0, 0, 1000, 700))
        remote = display(144, (0, 0, 3840, 2120))
        small = display(96, (0, 0, 480, 300))
        now = time.monotonic() + 1

        with patch.object(main_window, "desktop_display") as probe:
            def detect(target):
                nonlocal now
                now += 1
                probe.return_value = target
                previous = app._display
                app._check_desktop_display(now)
                app._check_desktop_display(now + 0.3)
                assert app._display == previous, "Transient display values were applied immediately"
                app._check_desktop_display(now + 0.6)
                assert app._display == target
                root.update_idletasks()

            app._ui_scale = 125
            app._adapt_desktop_display(remote)
            app._adapt_desktop_display(local)
            root.geometry("540x340+100+100")
            root.update_idletasks()
            app._save_geometry()
            local_bounds = app._normal_bounds
            local_font = app.values["cpu_temp"].winfo_reqheight()
            app.show_floating()
            original_float = app.float_win
            detect(remote)
            assert abs(float(root.tk.call("tk", "scaling")) - 144 / 72 * 1.25) < 0.01
            assert app._window_bounds().width == round(local_bounds.width * 1.5)
            assert app.float_win is not original_float and not original_float.winfo_exists()
            large_label = app.values["cpu_temp"]
            assert large_label.winfo_reqheight() > local_font

            # A dialog can keep the old font alive. It must not be closed or keep the main window large.
            dialog = main_window.tk.Toplevel(root)
            old_font = main_window.tk.Label(dialog, font=large_label.cget("font"), text="70")
            old_font.pack()
            root.update_idletasks()
            detect(local)
            assert dialog.winfo_exists() and not large_label.winfo_exists()
            assert app.values["cpu_temp"].winfo_reqheight() == local_font
            assert app.values["cpu_temp"].cget("text") == "70"
            assert app._window_bounds().width == local_bounds.width
            assert abs(float(root.tk.call("tk", "scaling")) - 96 / 72 * 1.25) < 0.01
            dialog.destroy()
            app.hide_floating()

            # Resolution alone only fits the top-level window; do not rebuild or shrink the text.
            local_label = app.values["cpu_temp"]
            detect(small)
            fitted = app._window_bounds()
            frame_w, frame_h = main_window._frame_space(96)
            assert fitted.x + fitted.width + frame_w <= small.work[2]
            assert fitted.y + fitted.height + frame_h <= small.work[3]
            assert app.values["cpu_temp"] is local_label

            root.withdraw()
            detect(remote)
            assert root.state() == "withdrawn"
            app.show_window()
            root.update()
            assert root.state() == "normal" and app._window_bounds().width > fitted.width
            root.state("zoomed")
            root.update()
            detect(local)
            assert root.state() == "zoomed"
            normal = app._normal_bounds
            root.state("normal")
            root.update()
            assert app._window_bounds() == normal
            assert app.collector is collector and app.web is web and app.tray is tray

        app._ui_scale = original_scale
        app._adapt_desktop_display(remote if original_display.dpi != remote.dpi else local)
        app._adapt_desktop_display(original_display)
        app._next_display_check = 0.0

    def check_floating_items(fw):
        assert fw._shown == ("cpu", "gpu", "mem", "net")
        assert "近 1 小时最高" in fw._hint("cpu") and CPU_NAME in fw._hint("cpu")
        assert "显存" in fw._hint("gpu") and "Ethernet" in fw._hint("net")
        before = dict(fw.options, router_ids=list(fw.options["router_ids"]))
        devices = [dict(id="tp", name="书房主路由器名称很长", enabled=True, type="tplink"),
                   dict(id="open", name="旁路由", enabled=True), dict(id="pc", name="电脑", enabled=True, type="hwmonitor")]
        sample = dict(app.data, routers=[dict(id="tp", type="tplink", offline=False, wan_status="1", clients=5,
                                             up=1024, down_rate=2048), dict(id="open", offline=True)])

        def choose(*path, disabled=False):
            selected = None
            def popup(menu, x, y):
                nonlocal selected
                for label in path[:-1]:
                    menu = menu.nametowidget(menu.entrycget(label, "menu"))
                assert (menu.entrycget(path[-1], "state") == "disabled") == disabled, path
                selected = menu
            with patch.object(main_window.tk.Menu, "tk_popup", popup):
                event = main_window.tk.Event()
                event.x_root = event.y_root = 0
                fw._menu(event)
            # Windows 在 tk_popup 返回后才派发菜单命令。
            if not disabled:
                selected.invoke(path[-1])
            app.root.update()

        def columns(row):
            return [(cell.arrow.winfo_rootx(), cell.num.winfo_rootx() + cell.num.winfo_width(),
                     cell.unit_label.winfo_rootx()) for cell in (row.up, row.down)]

        with patch.dict(app.settings, routers=devices), patch.object(fw, "on_save"):
            fw.refresh(sample)
            choose("显示项目", "显存")
            capacity = fw.rows["vram"].capacity
            assert capacity.num.cget("text") == "1.0" and capacity.unit_label.cget("text") == "/ 8.0 GB"
            assert fw.rows["vram"].bar.frac == .125
            choose("显示项目", "路由器网速", devices[0]["name"])
            choose("显示项目", "路由器网速", "旁路由")
            assert "router:pc" not in fw._routers()
            tp, other = fw.rows["router:tp"], fw.rows["router:open"]
            assert tp.up.num.cget("text") == "1.0" and tp.down.num.cget("text") == "2.0"
            assert tp.frame.title.cget("text").endswith("…") and devices[0]["name"] in fw._hint("router:tp")
            assert other.state.cget("text") == "离线" and not other.cells.winfo_manager()
            fw._settle(fw.work[2] - fw.winfo_width(), fw.work[1] + 40, save=False)
            app.root.update()
            assert fw.edge == "right" and fw.divider.winfo_ismapped()
            width, height = fw.winfo_width(), fw.winfo_height()
            shown, pos = fw._shown, fw.pos
            aligned = columns(tp)
            assert columns(fw.rows["net"]) == aligned
            net = fw.rows["net"]
            for rate, value, unit in ((999 * 1024 ** 2, "999", "MB/s"), (9.99 * 1024, "10", "KB/s"),
                                      (999.9 * 1024, "1.0", "MB/s"), (12 * 1024 ** 3, "12", "GB/s")):
                fw.refresh(dict(sample, net_up=rate, net_down=0))
                app.root.update()
                assert (net.up.num.cget("text"), net.up.unit_label.cget("text")) == (value, unit)
                assert columns(net) == columns(tp) == aligned
            choose("显示样式", "简约样式")
            assert fw.options["style"] == "simple" and fw.options["router_ids"] == ["tp", "open"]
            assert fw._shown == shown and fw.pos == pos and fw.winfo_width() == width and fw.winfo_height() < height
            assert not any(fw.rows[key].bar.winfo_ismapped() for key in ("cpu", "gpu"))
            assert all(fw.rows[key].bar.winfo_ismapped() for key in ("mem", "vram"))
            theme = main_window.theme
            mode = theme.resolved
            theme.apply_appearance("light" if mode == "dark" else "dark", app.root)
            for key in ("cpu", "gpu", "mem", "vram"):
                bar = fw.rows[key].bar
                assert bar.itemcget(bar.fill, "fill") == str(getattr(theme, "FLOAT_" + key.upper()))
                assert bar.itemcget(bar.track, "fill") == str(theme.FLOAT_TRACK)
            theme.apply_appearance(mode, app.root)
            choose("显示样式", "标准样式")
            assert fw.options["style"] == "standard" and fw.winfo_height() == height and fw.pos == pos
            assert all(fw.rows[key].bar.winfo_ismapped() for key in ("cpu", "gpu", "mem", "vram"))
            fw.refresh(dict(sample, routers=[dict(id="open", offline=False, up=0, down_rate=500)]))
            assert other.cells.winfo_manager() and not other.state.winfo_manager()
            assert tp.state.cget("text") == "等待采集" and not tp.cells.winfo_manager()
            choose("锁定位置")
            event = main_window.tk.Event()
            event.x_root, event.y_root = fw.pos
            fw._press(event)
            assert fw.options["locked"] and fw.drag is None
            choose("锁定位置")
            fw._press(event)
            assert fw.drag is not None
            fw._release(event)
            for label in ("CPU", "显卡", "内存", "显存", "本机网络"):
                choose("显示项目", label)
            assert fw._shown == ("router:tp", "router:open")
            choose("显示项目", "路由器网速", "旁路由")
            choose("显示项目", "路由器网速", devices[0]["name"], disabled=True)
            assert fw._shown == ("router:tp",) and not fw.divider.winfo_manager()
            height = fw.winfo_height()
            choose("显示样式", "简约样式")
            assert fw._shown == ("router:tp",) and fw.winfo_height() == height and not fw.divider.winfo_manager()
            fw.options.update(before)
        fw.refresh(app.data)
        assert fw._shown == ("cpu", "gpu", "mem", "net") and "router:tp" not in fw.rows

    def check_info():
        info = {"model": "测试主机", "os": "Windows", "error": None,
                "details": [("处理器", [CPU_NAME]), ("磁盘", [f"磁盘 {i}" for i in range(12)]),
                            ("网卡", ["长设备型号" * 35]), ("声卡", [])]}
        with patch("hwmonitor.sensors.hwinfo.load", side_effect=[info, {"error": "测试读取失败"}, info]), \
                patch.object(app, "_background", side_effect=lambda owner, job, done: done(job())):
            app.show_info()
            window = app.info_win
            window.geometry("%dx%d+40+60" % window.minsize())
            app.root.update()
            geometry = window.geometry()
            assert window.canvas.yview()[1] < 1
            window.canvas.event_generate("<MouseWheel>", delta=-120)
            app.root.update()
            assert window.canvas.canvasy(0) > 0
            network = window.listing.winfo_children()[-2]
            heading, group = network.winfo_children()
            assert not group.winfo_ismapped()
            heading.event_generate("<Button-1>", x=1, y=1)
            app.root.update()
            assert group.winfo_ismapped()
            with patch.object(window, "clipboard_clear"), patch.object(window, "clipboard_append") as copied:
                window.copy_all.invoke()
                assert CPU_NAME in copied.call_args.args[0] and "磁盘 11" in copied.call_args.args[0]
                row = group.winfo_children()[0]
                next(w for w in row.winfo_children() if isinstance(w, ttk.Button)).invoke()
                copied.assert_called_with("长设备型号" * 35)
            window.refresh.invoke()
            assert window.refresh.cget("text") == "重试" and window.copy_all.instate(["disabled"])
            window.refresh.invoke()
            app.root.update()
            assert window.geometry() == geometry and window.copy_all.instate(["!disabled"])
            window.destroy()

    def check_alerts():
        events = [{"time": "2026-01-02 12:00:00", "message": msg} for msg in
                  ("CPU 温度 91°C，持续超过 85°C", "显卡 高温 92°C，风扇仅 50 RPM", "路由器 · 上线：手机", "旧格式") * 6]
        with patch.object(app.runtime, "recent_alerts", events), patch.object(app.runtime, "alert_revision", 1):
            app.show_alerts()
            window = app.alerts_win
            app.root.update()
            window.text.yview_moveto(.35)
            app.root.update()
            position = window.text.yview()
            assert position[0] > 0
            events.append({"time": "2026-01-03 13:00:00", "message": "路由器 · 下线：笔记本"})
            app.runtime.alert_revision += 1
            window.after_cancel(window._job)
            window._poll()
            assert window.text.yview() == position and "有新告警" in window.latest.cget("text")
            window.latest.invoke()
            for kind in ("温度", "风扇", "其他"):
                window.category.set(kind)
                assert len(window.filtered) == 6
            window.category.set("设备")
            window.query.set("笔记本")
            app.root.update()
            assert window.filtered == events[-1:] and window.next.instate(["disabled"])
            x, y, _, _ = window.text.bbox("copy.first")
            with patch.object(window, "clipboard_clear"), patch.object(window, "clipboard_append") as copied:
                window.text.event_generate("<Motion>", x=x+2, y=y+2)
                window.text.event_generate("<Button-1>", x=x+2, y=y+2)
                window.text.event_generate("<ButtonRelease-1>", x=x+2, y=y+2)
                assert "下线：笔记本" in copied.call_args.args[0]
            window.query.set("不匹配")
            assert "没有匹配" in window.text.get("1.0", "end")
            window.destroy()

    def check_main():
        # 采集线程在后台照常出数, 下面每次 root.update() 都可能让 tick 渲染一份真实读数 (没有路由器、没有错误),
        # 盖掉刚 render 的测试数据; 检查期间界面不收新结果 (采集线程换掉旧结果时也调 get_nowait, 照常放行)
        take = app.collector.results.get_nowait
        def ui_frozen():
            if threading.current_thread() is threading.main_thread():
                raise queue.Empty
            return take()
        frozen = patch.object(app.collector.results, "get_nowait", side_effect=ui_frozen)
        frozen.start()
        try:
            app.root.update_idletasks()
            assert app.data and app.data["cpu_temp"] == 70
            assert not app.data["error"], app.data["error"]
            assert app.cpu_chip.cget("text").startswith("R7") and app.cpu_name == CPU_NAME
            assert app.values["cpu_temp_peak"].cget("text") == "最高 96°"
            assert "最近 1 小时最高 96.0 °C" in app._peak_hints["cpu_temp"]
            assert app.values["gpu_temp_peak"].cget("text") == "最高 74°"
            for key in ("cpu_temp", "gpu_temp"):
                peak, unit = app.values[key + "_peak"], app.values[key + "_unit"]
                if peak.winfo_ismapped():
                    assert peak.winfo_x() >= unit.winfo_x() + unit.winfo_width()

            check_info()
            check_alerts()
            # 点击读数首次打开窗口，再跨分组和同分组切换，不论点击文字还是进度条都定位到目标。
            for widget, target in ((app.values["gpu_temp"], "gpu_temp"), (app.values["cpu_temp_unit"], "cpu_temp"),
                                   (app.bars["cpu_load"], "cpu_load"), (app.values["gpu_load"], "gpu_load"),
                                   (app.metric_titles["mem_load"], "mem_load"), (app.values["gpu_mem_load_gb"], "gpu_mem_load"),
                                   (app.net_vals["net_down"][0], "net_up")):
                app.root.lift()
                app.root.update()
                assert widget.cget("cursor") == "hand2" and widget.winfo_ismapped(), target
                widget.event_generate("<Button-1>")
                widget.event_generate("<ButtonRelease-1>")
                app.root.update()
                if target == "gpu_temp":
                    history_window = app.history_win
                assert app.history_win is history_window
                app._redraw_history()
                canvas = next(w for w in history_window.winfo_children() if isinstance(w, main_window.tk.Canvas))
                panels = [canvas.gettags(item)[1] for item in canvas.find_withtag("panel")]
                assert panels[0] == target, (target, panels)
                if target == "net_up":
                    assert panels == ["net_up", "net_down"]
            # 跳转跟随主界面选卡；断开的指定显卡没有数据时也不能自动切到另一块。
            original_id = app.gpu_cur
            app.gpu_cur = "missing-card"
            app.show_history("gpu_temp")
            app._redraw_history()
            assert not canvas.find_withtag("series&&gpu_temp")
            app.gpu_cur = original_id
            app.show_history("gpu_temp")
            app._redraw_history()
            assert canvas.find_withtag("series&&gpu_temp")
            def children(parent):
                for child in parent.winfo_children():
                    yield child
                    yield from children(child)
            def segment(title):
                return next(widget for widget in children(history_window)
                            if isinstance(widget, ttk.Radiobutton) and widget.cget("text") == title)
            segment("利用率").invoke()
            segment("24 小时").invoke()
            history_window.geometry("%dx%d" % history_window.minsize())
            app.root.update()
            app._redraw_history()
            panels = [canvas.gettags(item)[1] for item in canvas.find_withtag("panel")]
            assert panels == ["cpu_load", "gpu_load", "mem_load", "gpu_mem_load"]
            assert canvas.yview()[1] < 1
            for item in canvas.find_withtag("panel"):
                _, top, _, bottom = canvas.coords(item)
                assert bottom - top + 1 >= canvas.winfo_pixels("90p")
            canvas.event_generate("<MouseWheel>", delta=-120)
            app.root.update()
            assert canvas.canvasy(0) > 0
            canvas.yview_moveto(1)
            points = canvas.coords(canvas.find_withtag("series&&mem_load")[0])
            canvas.event_generate("<Motion>", x=round(points[0]), y=round(points[1] - canvas.canvasy(0)))
            assert canvas.find_withtag("sample&&mem_load")
            segment("网络").invoke()
            app._redraw_history()
            assert canvas.yview()[0] == 0
            history_window.destroy()
            app.history_btn.invoke()
            history_window = app.history_win
            history_window.iconify()
            app.root.update()
            app.show_history()
            assert app.history_win is history_window and history_window.state() == "normal", "History window did not restore"
            app.show_settings()
            app.root.update()
            settings_window = app.settings_win
            left, top, right, bottom = floating_mod.work_area(settings_window, app.root.winfo_rootx() + app.root.winfo_width() // 2,
                                                              app.root.winfo_rooty() + app.root.winfo_height() // 2)
            assert settings_window.winfo_width() >= min(settings_window.winfo_pixels("660p"), right - left - 24) - 1
            assert settings_window.winfo_height() >= min(settings_window.winfo_pixels("495p"), bottom - top - 64) - 1
            def find(widget, kind, test=lambda w: True):
                for child in widget.winfo_children():
                    if isinstance(child, kind) and test(child):
                        return child
                    found = find(child, kind, test)
                    if found is not None:
                        return found
            def row_titled(page, title):
                label = find(app.settings_pages[page], main_window.tk.Label, lambda w: w.cget("text") == title)
                assert label is not None, f"Missing settings row: {title}"
                return label.master.master
            # Sidebar navigation shows exactly one page; Ctrl+Tab cycles pages.
            for key in app.settings_pages:
                app.settings_select(key)
                app.root.update()
                assert [k for k, page in app.settings_pages.items() if page.winfo_ismapped()] == [key]
            app.settings_select("general")
            settings_window.focus_force()
            app.root.update()
            settings_window.event_generate("<Control-Tab>")
            assert app._settings_page == "appearance"
            original_theme = app.settings["appearance"]
            for mode, title in (("light", "浅色"), ("dark", "深色"), ("system", "跟随系统")):
                find(app.settings_pages["appearance"], ttk.Radiobutton, lambda w: w.cget("text") == title).invoke()
                app.root.update()
                assert app.settings["appearance"] == mode
            app._set_appearance(original_theme)
            app.settings_select("floating")
            app.root.update()
            preview = settings_window.floating_preview
            style_row = row_titled("floating", "显示样式")
            find(style_row, ttk.Radiobutton, lambda w: w.cget("text") == "简约").invoke()
            assert app.float_win is None and "cpu" not in preview._bars
            row_titled("floating", "桌面悬浮窗").switch.invoke()
            app.root.update()
            assert app._float_var.get() and app.float_win._bars == preview._bars
            find(style_row, ttk.Radiobutton, lambda w: w.cget("text") == "标准").invoke()
            assert "cpu" in app.float_win._bars
            cpu = find(app.settings_pages["floating"], ttk.Checkbutton, lambda w: w.cget("text") == "CPU")
            cpu.invoke()
            assert "cpu" not in app.float_win._shown and preview._shown == app.float_win._shown
            app.float_win._vars = {"show_cpu": main_window.tk.BooleanVar(value=True)}
            app.float_win._toggle("show_cpu")
            assert cpu.instate(["selected"]) and "cpu" in preview._shown
            others = [find(app.settings_pages["floating"], ttk.Checkbutton,
                           lambda w: w.cget("text") == floating_mod.ITEMS[key]) for key in preview._shown if key != "cpu"]
            for check in others:
                check.invoke()
            assert preview._shown == ("cpu",) and cpu.instate(["disabled"])
            for check in others:
                check.invoke()
            assert cpu.instate(["!disabled"])
            scale = find(row_titled("floating", "不透明度"), ttk.Scale)
            x, y = scale.coords(100)
            target, _ = scale.coords(68)
            scale.event_generate("<ButtonPress-1>", x=x, y=y)
            with patch.object(app.float_win, "apply_opacity", wraps=app.float_win.apply_opacity) as live:
                scale.event_generate("<B1-Motion>", x=target, y=y)
                live.assert_called_with(round(scale.get()) / 100)
                assert app.settings["floating"]["opacity"] == 1.0
            scale.event_generate("<ButtonRelease-1>", x=target, y=y)
            assert abs(app.settings["floating"]["opacity"] - .68) < .02
            app.float_win._set_opacity(1.0)
            assert scale.get() == 100
            row_titled("general", "桌面悬浮窗").switch.invoke()
            assert app.float_win is None and not app._float_var.get()
            settings_window.event_generate("<Control-Tab>")
            assert app._settings_page == "monitor"
            peak_switch = row_titled("monitor", "显示最近 1 小时最高温度").switch
            peak_switch.invoke()
            assert not app.settings["show_temp_peak"] and not app.values["cpu_temp_peak"].winfo_manager()
            assert not app._peak_hints
            peak_switch.invoke()
            assert app.settings["show_temp_peak"] and app.values["cpu_temp_peak"].cget("text") == "最高 96°"
            # Wheel over a closed dropdown scrolls the settings page without changing or saving its value.
            original_size = settings_window.geometry()
            settings_window.geometry("%dx%d" % settings_window.minsize())
            app.root.update()
            gpu_combo = find(row_titled("monitor", "默认显卡").control, ttk.Combobox)
            canvas = gpu_combo.master
            while not isinstance(canvas, main_window.tk.Canvas):
                canvas = canvas.master
            canvas.yview_moveto(0)
            settings_window.focus_force()
            app.root.update()
            gpu_index = gpu_combo.current()
            gpu_combo.event_generate("<MouseWheel>", delta=-120)
            app.root.update()
            assert gpu_combo.current() == gpu_index
            assert canvas.yview()[0] > 0, "Wheel over dropdown did not scroll settings"
            canvas.yview_moveto(0)
            settings_window.geometry(original_size)
            app.settings_select("general")
            app.root.update()
            close_combo = find(row_titled("general", "关闭主窗口时").control, ttk.Combobox)
            close_index, close_action = close_combo.current(), app.settings["close_action"]
            close_combo.focus_force()
            app.root.update()
            for delta in (-120, 120):
                close_combo.event_generate("<MouseWheel>", delta=delta)
            assert close_combo.current() == close_index and app.settings["close_action"] == close_action
            close_combo.current(1)
            close_combo.event_generate("<<ComboboxSelected>>")
            assert app.settings["close_action"] == "tray", "Explicit dropdown selection stopped working"
            close_combo.current(close_index)
            close_combo.event_generate("<<ComboboxSelected>>")
            canvas.yview_moveto(0)
            # Dependent rows follow their master switch and save immediately.
            fan_switch = row_titled("alerts", "高温时风扇低转速提醒").switch
            fan_min = find(row_titled("alerts", "最低转速").control, ttk.Spinbox)
            assert fan_min.instate(["disabled"]), "Fan options enabled while fan alert is off"
            fan_switch.invoke()
            assert app.settings["alerts"]["fan_enabled"] and fan_min.instate(["!disabled"])
            fan_switch.invoke()
            assert not app.settings["alerts"]["fan_enabled"] and fan_min.instate(["disabled"])
            app.settings_select("alerts")
            app.root.update()
            cooldown = find(row_titled("alerts", "提醒间隔").control, ttk.Spinbox)
            cooldown.delete(0, "end")
            cooldown.insert(0, "99999")
            cooldown.event_generate("<FocusOut>")
            assert app.settings["alerts"]["cooldown"] == 7200 and cooldown.get() == "7200", "Out-of-range value not clamped"
            settings_window.focus_force()
            cooldown.focus_force()  # 按键事件发往焦点控件
            app.root.update()
            cooldown.delete(0, "end")
            cooldown.insert(0, "600")
            cooldown.event_generate("<space>")
            assert app.settings["alerts"]["cooldown"] == 600 and cooldown.get() == "600", "Space did not commit"
            # Clicking blank space moves focus off the input, so its <FocusOut> saves the value.
            cooldown.focus_force()
            app.root.update()
            cooldown.delete(0, "end")
            cooldown.insert(0, "900")
            blank = row_titled("alerts", "提醒间隔")
            blank.event_generate("<Button-1>", x=2, y=2)
            app.root.update()
            assert settings_window.focus_get() is not cooldown, "Click on blank space kept input focus"
            cooldown.event_generate("<FocusOut>")  # focus events need a foreground window; deliver it explicitly
            assert app.settings["alerts"]["cooldown"] == 900
            app.settings_select("router")
            app.root.update()
            url_row = row_titled("router", "指标地址")
            url_entry = find(url_row.control, ttk.Entry)
            assert url_entry.instate(["disabled"]), "Router options enabled while router is off"
            row_titled("router", "显示设备状态").switch.invoke()
            assert app.settings["router"]["enabled"] and url_entry.instate(["!disabled"])
            app.settings_select("floating")
            app.root.update()
            router_check = find(row_titled("floating", "路由器网速"), ttk.Checkbutton)
            assert router_check.winfo_ismapped()
            router_check.invoke()
            assert "router:" + app.settings["routers"][0]["id"] in preview._shown
            router_check.invoke()
            assert not app.settings["floating"]["router_ids"]
            app.settings_select("router")
            app.root.update()
            url_entry.delete(0, "end")
            url_entry.insert(0, "ftp://router")
            url_entry.event_generate("<FocusOut>")
            assert url_entry.get() == settings.DEFAULTS["router"]["url"] and url_row.desc.cget("fg") == main_window.RED, "Invalid URL accepted"
            row_titled("router", "显示设备状态").switch.invoke()
            assert not app.settings["router"]["enabled"]
            row_titled("router", "加入设备").control.winfo_children()[0].invoke()
            assert len(app.settings["routers"]) == 2
            def router_rows(title):
                def walk(widget):
                    yield widget
                    for child in widget.winfo_children():
                        yield from walk(child)
                return [w for w in walk(app.settings_pages["router"])
                        if hasattr(w, "title") and hasattr(w.title, "cget") and w.title.cget("text") == title]
            names = router_rows("设备名称")
            def router_headers():
                stack, heads = [app.settings_pages["router"]], []
                while stack:  # 广度优先, 按页面顺序返回各设备的标题行
                    widget = stack.pop(0)
                    if hasattr(widget, "router_id"):
                        heads.append(widget)
                    stack.extend(widget.winfo_children())
                return heads
            first_head, second_head = router_headers()
            app.root.update_idletasks()
            first_head.event_generate("<Button-1>")
            app.root.update_idletasks()
            assert not first_head.router_body.winfo_manager()
            assert second_head.router_body.winfo_manager() == "pack", "Collapsing one router hid another"
            collapse_key = "router-settings:" + first_head.router_id
            # 配置帮助同样可折叠, 折叠状态单独保存, 不受设备增删影响。
            help_head = next(w for w in router_headers()[0].master.master.master.winfo_children()
                             if getattr(getattr(w, "label", None), "cget", None) and w.label.cget("text") == "配置帮助")
            help_head.toggle()
            assert "settings:router-help" in app.settings["collapsed"]
            assert all(not w.winfo_ismapped() for w in router_rows("接入远程电脑"))
            help_head.toggle()
            assert "settings:router-help" not in app.settings["collapsed"]
            assert collapse_key in json.loads((paths.DATA / "settings.json").read_text(encoding="utf-8"))["collapsed"], "Router fold state was not saved"
            second_name = find(names[1].control, ttk.Entry)
            second_name.delete(0, "end")
            second_name.insert(0, "旁路由")
            second_name.event_generate("<FocusOut>")
            assert app.settings["routers"][1]["name"] == "旁路由"
            router_rows("显示设备状态")[1].switch.invoke()
            second_url = find(router_rows("指标地址")[1].control, ttk.Entry)
            second_url.delete(0, "end")
            second_url.insert(0, "http://192.168.2.1:9100/metrics")
            second_url.event_generate("<FocusOut>")
            assert app.settings["routers"][1]["url"] == second_url.get()
            assert app.settings["routers"][0]["url"] == settings.DEFAULT_ROUTER["url"]
            # One mouse click opens a real confirmation; cancel/close preserve the device.
            delete_button = find(second_head.router_body, ttk.Button, lambda w: w.cget("text") == "删除设备")
            def click_delete(answer):
                replies = []
                def respond():
                    dialogs = [w for w in settings_window.winfo_children()
                               if isinstance(w, main_window.tk.Toplevel) and w.title() == "删除设备"]
                    assert len(dialogs) == 1, "Delete confirmation did not open"
                    dialog = dialogs[0]
                    label = find(dialog, ttk.Label, lambda w: "旁路由" in w.cget("text"))
                    assert label is not None, "Confirmation omitted device name"
                    assert app.root.grab_current() is dialog
                    replies.append(answer)
                    if answer == "close":
                        dialog.destroy()
                    else:
                        find(dialog, ttk.Button, lambda w: w.cget("text") == answer).invoke()
                delete_button.event_generate("<Enter>")
                delete_button.event_generate("<ButtonPress-1>", x=2, y=2)
                app.root.update()
                app.root.after(50, respond)
                delete_button.event_generate("<ButtonRelease-1>", x=2, y=2)
                assert replies == [answer], "Delete required a second click"
                assert app.root.grab_current() is settings_window, "Confirmation lost settings modal grab"
            second_name.focus_force()
            app.root.update()
            click_delete("取消")
            assert len(app.settings["routers"]) == 2
            click_delete("close")
            assert len(app.settings["routers"]) == 2
            # Confirming deletes only the selected device.
            click_delete("删除")
            assert len(app.settings["routers"]) == 1
            assert not app.settings["routers"][0]["enabled"]
            names = router_rows("设备名称")
            first_head = router_headers()[0]
            assert not first_head.router_body.winfo_manager(), "Rebuilding router settings lost fold state"
            first_head.focus_force()
            app.root.update()
            first_head.event_generate("<Return>")
            assert first_head.router_body.winfo_manager() == "pack"
            assert collapse_key not in json.loads((paths.DATA / "settings.json").read_text(encoding="utf-8"))["collapsed"]
            # The same device manager adds either OpenWrt or a remote instance of this app.
            row_titled("router", "加入设备").control.winfo_children()[0].invoke()
            type_rows = router_rows("设备类型")
            assert len(type_rows) == len(app.settings["routers"]), "Device type remained outside device panels"
            assert all(row.master is router_rows("设备名称")[i].master for i, row in enumerate(type_rows))
            device_type = find(type_rows[1].control, ttk.Combobox)
            assert list(device_type.cget("values")) == ["OpenWrt", "远程电脑", "TP-Link（原厂固件）"]
            device_id = app.settings["routers"][-1]["id"]
            device_type.current(1)
            device_type.event_generate("<<ComboboxSelected>>")
            assert app.settings["routers"][-1]["id"] == device_id
            assert app.settings["routers"][-1]["type"] == "hwmonitor"
            assert app.settings["routers"][-1]["url"].endswith(":8085/data.json")
            assert len(router_rows("WAN 网卡")) == 1, "Remote computer incorrectly offered WAN selection"
            router_rows("显示设备状态")[1].switch.invoke()
            remote_url = find(router_rows("指标地址")[1].control, ttk.Entry)
            remote_url.delete(0, "end")
            remote_url.insert(0, "http://192.168.1.8:8085")
            remote_url.event_generate("<FocusOut>")
            assert remote_url.get() == "http://192.168.1.8:8085/data.json"
            # Switching only this device preserves its identity, enabled state and edited address.
            device_type = find(router_rows("设备类型")[1].control, ttk.Combobox)
            device_type.current(0)
            device_type.event_generate("<<ComboboxSelected>>")
            assert app.settings["routers"][1]["id"] == device_id
            assert app.settings["routers"][1]["enabled"]
            assert app.settings["routers"][1]["url"] == "http://192.168.1.8:8085/data.json"
            assert len(router_rows("WAN 网卡")) == 2
            assert app.settings["routers"][0].get("type", "openwrt") == "openwrt"
            # TP-Link credentials can be entered while monitoring is off; save enables it.
            app.settings["routers"][1]["url"] = settings.DEFAULT_ROUTER["url"]
            device_type = find(router_rows("设备类型")[1].control, ttk.Combobox)
            device_type.current(2)
            device_type.event_generate("<<ComboboxSelected>>")
            assert app.settings["routers"][1]["type"] == "tplink"
            assert app.settings["routers"][1]["url"] == "http://192.168.0.1"
            assert len(router_rows("WAN 网卡")) == 1
            notify_switch = router_rows("设备在线状态变更提醒")[0].switch
            assert app.settings["routers"][1].get("notify_clients", True)
            notify_switch.invoke()
            assert not app.settings["routers"][1]["notify_clients"]
            notify_switch.invoke()
            assert app.settings["routers"][1]["notify_clients"]
            router_rows("显示设备状态")[1].switch.invoke()
            password_row = router_rows("管理员密码")[0]
            password_entry = find(password_row.control, ttk.Entry)
            assert password_entry.instate(["!disabled"]) and password_entry.cget("show")
            test_password = "UI test 密码 with spaces"
            password_entry.insert(0, test_password)
            # Never contact a real router during a GUI test.
            with patch.object(tplink.Router, "read", return_value=tplink.empty_reading("测试连接")):
                find(password_row.control, ttk.Button).invoke()
                assert password_entry.get() == ""
                cfg = app.settings["routers"][1]
                assert cfg["enabled"]
                assert credentials.unprotect(cfg["password_protected"]) == test_password
                saved = (paths.DATA / "settings.json").read_text(encoding="utf-8")
                assert test_password not in saved
                first_secret = cfg["password_protected"]
                find(password_row.control, ttk.Button).invoke()
                assert app.settings["routers"][1]["password_protected"] != first_secret
                data = dict(app.data, routers=[dict(tplink.empty_reading("登录失败，请重新输入密码后连接"),
                                                  id=device_id, name="TP-Link", type="tplink")])
                app.render(data)
                box, (_, _, vals) = app.router_widgets[device_id]
                assert "登录失败" in vals["status"].cget("text")
                assert "cpu_load" not in vals and "temp" not in vals
                online = dict(tplink.parse_wan({"network": {"wan_status": {"up_speed": "1024", "down_speed": "2048", "ipaddr": "192.0.2.1"}}}),
                              id=device_id, name="TP-Link", type="tplink", clients=5)
                app.render(dict(data, routers=[online]))
                assert box.cpu_usage.cget("text") == "5 台" and vals["wan_ip"].cget("text") == "192.0.2.1"
                terminals = tplink.parse_terminals({"hosts_info": {"online_host": [
                    {"host_1": {"mac": "AA-BB-CC-DD-EE-01", "hostname": "%E4%B9%A6%E6%88%BF%E7%94%B5%E8%84%91", "ip": "192.0.2.10", "up_speed": "1024", "down_speed": "2048"}},
                    {"host_2": {"mac": "AA-BB-CC-DD-EE-02", "hostname": "客厅手机", "ip": "192.0.2.11", "up_speed": "8192", "down_speed": "4096"}}]}})
                online.update(terminals=terminals, wan_status="1", wan_connected=True, wan_uptime=39114)
                app.render(dict(data, routers=[online]))
                app.root.update_idletasks()
                panel = box.terminal_panel
                assert panel.rows[1][0].cget("text") == "书房电脑"
                assert [cell.cget("text") for cell in panel.rows[1][1:]] == ["1.0", "KB/s", "2.0", "KB/s"]
                assert box.master.cget("highlightcolor") == box.master.cget("highlightbackground")
                assert box.status_dot.cget("fg") == str(main_window.theme.WAN_OK)
                assert box.show_terminals.cget("style") == "CardLink.TButton"
                assert vals["wan_uptime"].cget("text") == "10小时51分"
                assert box.header_state.cget("text") == "已联网" and box.header_state.winfo_manager()
                assert "status" not in vals and box.wan_rates["up"][1].cget("text") == "MB/s"
                panel._show_tip(1)
                assert "192.0.2.10" in panel.tip.winfo_children()[0].cget("text")
                assert terminals[1]["id"] in panel.tip.winfo_children()[0].cget("text")
                panel._hide_tip()
                box.show_terminals.invoke()
                app.root.update()
                detail = app.terminal_windows[device_id]
                box.show_terminals.invoke()
                assert app.terminal_windows[device_id] is detail
                tree = detail.tree
                assert tree.get_children() == tuple(t["id"] for t in terminals)
                for query in ("书房", "192.0.2.10", "aa-bb-cc-dd-ee-01"):
                    detail.query.set(query)
                    assert tree.get_children() == (terminals[1]["id"],)
                detail.query.set("没有这台终端")
                assert not tree.get_children() and "没有匹配" in detail.note.cget("text")
                detail.query.set("")
                # 设置窗口的模态抓取会拦截其他窗口的鼠标事件。
                settings_window.grab_release()
                app.root.update()
                try:
                    panel.rows[1][0].event_generate("<Enter>")
                    assert all(cell.cget("bg") == str(main_window.theme.BUTTON_HOVER) for cell in panel.rows[1])
                    panel.rows[1][0].event_generate("<Leave>")
                    assert all(cell.cget("bg") == str(main_window.theme.CARD) for cell in panel.rows[1])
                    _, y, _, height = tree.bbox(terminals[0]["id"])
                    with patch.object(main_window.tk.Menu, "tk_popup", lambda menu, *_: menu.invoke(1)), \
                            patch.object(detail, "clipboard_clear"), patch.object(detail, "clipboard_append") as copied:
                        tree.event_generate("<Button-3>", x=10, y=y + height // 2)
                        tree.event_generate("<ButtonRelease-3>", x=10, y=y + height // 2)
                        copied.assert_called_once_with(terminals[0]["ip"])
                finally:
                    settings_window.grab_set()
                detail.sort("up")
                assert tree.get_children()[0] == terminals[0]["id"]
                detail.sort("up")
                assert tree.get_children()[0] == terminals[1]["id"]
                detail.sort(None)
                tree.selection_set(terminals[1]["id"])
                # Rank changes retain selection by terminal identity, not row position.
                online["terminals"] = list(reversed(terminals))
                app.render(dict(data, routers=[online]))
                assert tree.get_children() == tuple(t["id"] for t in reversed(terminals))
                assert tree.selection() == (terminals[1]["id"],)
                app.render(dict(data, routers=[dict(online, wan_status="0", wan_connected=False, wan_uptime=None)]))
                assert vals["wan_uptime"].cget("text") == "--"
                assert box.header_state.cget("text") == "WAN断开" and box.header_state.winfo_manager()
                geometry = app.root.geometry()
                app.root.geometry(f"{app.root.minsize()[0]}x{app.root.minsize()[1]}")
                many = [dict(terminals[0], id=f"host-{i}", name=f"设备 {i}") for i in range(32)]
                app.render(dict(data, routers=[dict(online, terminals=many, clients=32)]))
                app.root.update()
                assert box.tplink_info.winfo_width() <= box.winfo_width()
                assert panel.terminals == many[:5] and len(tree.get_children()) == 32
                assert not find(panel, ttk.Treeview) and not find(panel, ttk.Scrollbar)
                last = panel.rows[-1][-1]
                assert last.winfo_x() + last.winfo_width() <= panel.winfo_width()
                app.main_canvas.yview_moveto(0.5)
                app.root.update_idletasks()
                outer_view = app.main_canvas.yview()
                height = box.master.winfo_height()
                last.event_generate("<MouseWheel>", delta=-120)
                app.root.update_idletasks()
                assert app.main_canvas.yview()[0] > outer_view[0] and height == box.master.winfo_height()
                outer_view = app.main_canvas.yview()
                tree.event_generate("<MouseWheel>", delta=-120)
                app.root.update_idletasks()
                assert tree.yview()[0] > 0 and app.main_canvas.yview() == outer_view
                position = tree.yview()
                app.render(dict(data, routers=[dict(online, terminals=many[::-1])]))
                app.root.update_idletasks()
                assert tree.yview() == position and panel.terminals == many[::-1][:5]
                theme = main_window.theme
                mode = theme.resolved
                theme.apply_appearance("light" if mode == "dark" else "dark", app.root)
                assert str(tree.tag_configure("even", "background")) == str(theme.FIELD)
                theme.apply_appearance(mode, app.root)
                app.root.geometry(geometry)
                app.render(data)
                assert vals["wan_ip"].cget("text") == "--", "Disconnect retained stale WAN address"
                assert not tree.get_children() and not panel.terminals, "Disconnect retained stale terminal ranking"
                app.render(dict(data, routers=[]))
                assert not detail.winfo_exists() and device_id not in app.terminal_windows
            with patch.object(app, "_confirm_delete_device", return_value=True) as confirmation:
                find(router_headers()[1].router_body, ttk.Button, lambda w: w.cget("text") == "删除设备").invoke()
                confirmation.assert_called_once()
            assert len(app.settings["routers"]) == 1

            app.settings_select("network")
            app.root.update()
            lan_switch = row_titled("network", "允许局域网访问").switch
            assert not lan_switch.winfo_ismapped() and app.web.server is None, "Web service should start collapsed"
            row_titled("network", "启用传感器数据接口").switch.invoke()
            app.root.update()
            assert app.settings["web"]["enabled"] and lan_switch.winfo_ismapped() and app.web.server is not None
            url = row_titled("network", "访问地址")
            assert f"127.0.0.1:{WEB_PORT}/data.json" in url.desc.cget("text")
            with patch.object(url, "clipboard_clear"), patch.object(url, "clipboard_append") as copied:
                find(url, ttk.Button).invoke()
                copied.assert_called_once_with(url.desc.cget("text"))
            port = find(row_titled("network", "端口"), ttk.Spinbox)
            port.set(str(app.settings["management"]["port"]))
            port.event_generate("<FocusOut>")
            assert port.get() == str(WEB_PORT) and app.settings["web"]["port"] == WEB_PORT
            row_titled("network", "启用传感器数据接口").switch.invoke()
            app.root.update()
            assert not lan_switch.winfo_ismapped() and app.web.server is None
            app.settings_select("general")
            app.root.update()
            topmost_switch = row_titled("general", "主窗口置顶").switch
            topmost_switch.invoke()
            assert app.settings["topmost"] and app.root.attributes("-topmost"), "Topmost switch not applied"
            assert settings_window.attributes("-topmost"), "Settings window fell behind the topmost main window"
            with patch.object(app.tray, "menu", return_value="topmost") as tray_menu:
                app.tray.events.append("menu")
                assert app._tray_events()
            assert tray_menu.call_args.kwargs == {"floating": False, "topmost": True}
            assert not app.settings["topmost"] and not app.root.attributes("-topmost")
            assert not app._topmost_var.get(), "Settings switch did not follow the tray menu"
            assert not settings_window.attributes("-topmost")
            assert not any(b.cget("text") in ("置顶", "悬浮窗") for b in app.btn_bar.winfo_children()
                           if isinstance(b, ttk.Button)), "Toolbar still has topmost/floating buttons"
            app.settings_select("general")
            app.show_customization()
            app.root.update_idletasks()
            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)
            custom = app.customization_win
            widgets = list(descendants(custom))
            custom.geometry("%dx%d" % custom.minsize())
            app.root.update()
            for button in (w for w in widgets if isinstance(w, ttk.Button)):
                assert button.winfo_ismapped() and button.winfo_rooty() + button.winfo_height() <= custom.winfo_rooty() + custom.winfo_height(), f"Action clipped: {button.cget('text')} at {button.winfo_rooty() + button.winfo_height()}, window bottom {custom.winfo_rooty() + custom.winfo_height()}"
            app._size_dialog(custom, "460p", "420p")
            tree = next(w for w in widgets if isinstance(w, ttk.Treeview))
            entry = next(w for w in widgets if isinstance(w, ttk.Entry) and not isinstance(w, ttk.Combobox))
            assert set(tree.get_children()) == {"cpu_temp", "cpu_load", "mem_load", "cpu_fan"}
            entry.delete(0, "end")
            entry.insert(0, "处理器温度测试")
            tree.selection_set("cpu_load")
            tree.event_generate("<<TreeviewSelect>>")
            tree.selection_set("cpu_temp")
            tree.event_generate("<<TreeviewSelect>>")
            assert entry.get() == "处理器温度测试", "Draft name lost when selection changed"
            # Space toggles visibility and greys the row; "恢复默认" restores the current group.
            tree.focus_set()
            tree.event_generate("<space>")
            assert "hidden" in tree.item("cpu_temp", "tags") and tree.set("cpu_temp", "shown") == "已隐藏"
            next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "恢复默认").invoke()
            assert tree.item("cpu_temp", "tags") == "" and tree.set("cpu_temp", "name") == "CPU 温度", "Reset kept draft edits"
            next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "取消").invoke()
            assert not app.settings["display"], "Cancel applied draft settings"
            assert app.root.grab_current() is app.settings_win, "Parent modal grab not restored"
            app.show_customization()
            app.root.update_idletasks()
            # Stable identity also keeps a hidden sensor hidden after reordering.
            key = "sensor:storage:/nvme/0"
            app.settings["display"][key] = {"visible": False}
            app.render(app.data)
            assert app.extra_boxes["storage"]._keys == []
            changed = dict(app.data, extra_temps=[("storage", "Other", 35), *app.data["extra_temps"]],
                           sensor_ids={**app.data["sensor_ids"], "extra_temps": ["/nvme/other", "/nvme/0"]})
            app.render(changed)
            assert app.extra_boxes["storage"]._keys == [("/nvme/other", "Other")]
            app.settings["display"] = {}
            app.render(app.data)
            # Customization applies without losing the metric's value or pack geometry.
            app.settings["display"]["cpu_load"] = {"visible": False, "name": "负载", "order": 0}
            app.settings["display"]["storage"] = {"visible": True, "name": "磁盘温度", "order": 0}
            app._apply_display()
            app.render(app.data)
            assert not app.metric_blocks["cpu_load"][0].winfo_manager()
            assert app.extra_boxes["storage"].title_label.cget("text") == "磁盘温度"
            app.settings["display"]["cpu_load"]["visible"] = True
            app._apply_display()
            assert app.metric_blocks["cpu_load"][0].winfo_manager() == "pack"
            # Hiding a device temperature keeps the card labelled without implying a temperature.
            app.settings["display"]["cpu_temp"] = {"visible": False}
            app._apply_display()
            assert not app.metric_blocks["cpu_temp"][0].winfo_manager()
            assert app.metric_titles["cpu_temp"].cget("text") == "CPU"
            app.settings["display"]["cpu_temp"] = {"visible": True}
            app._apply_display()
            assert app.metric_titles["cpu_temp"].cget("text") == "CPU 温度"
            # Hiding every sensor of a group hides the card instead of reporting "未检测到".
            app.render(app.data)
            hidden = {f"sensor:case:{key}": {"visible": False} for key, _ in app.case_box._keys}
            assert hidden, "Fixture has no case fan rows"
            app.settings["display"].update(hidden)
            app._apply_display()
            app.render(app.data)
            assert not app.case_box.master.winfo_manager(), "Empty group card stayed visible"
            app.settings["display"] = {}
            # Router card appears only with router data and keeps working while offline.
            router = dict(openwrt.empty_reading(), offline=False, nic="eth0", nics=["eth0"], temp=39, cpu_load=12,
                          mem_used=4e8, mem_total=1.8e9, mem_load=22, load1=.39, up=2048, down_rate=3e6, uptime=465253)
            app.render(dict(app.data, router=router, routers=[dict(router, id="primary", name="主路由")]))
            router_box, (_, _, router_vals) = app.router_widgets["primary"]
            assert router_box.master.winfo_manager() == "pack"
            assert router_vals["uptime"].cget("text") == "5天9小时14分"
            # The window size belongs to the user: content changes never resize it.
            # Cards scroll under a fixed toolbar; the overlay scrollbar never changes card width.
            app.root.update()
            width, minimum = app.root.minsize()
            device_row = app.metric_blocks["cpu_temp"][0].master.master
            device_height = device_row.winfo_height()
            assert minimum == app.root.winfo_pixels("200p")
            tall = app.root.winfo_pixels("900p")
            if tall <= app.root.winfo_screenheight() - 100:  # CI 运行器屏幕很小, 窗口会被系统限高, 这一段只在屏幕够高时检查
                app.root.geometry(f"{width}x{tall}")
                app.root.update()
                assert app.root.winfo_height() == tall, "Window height is capped"
                assert not app.main_scrollbar.winfo_ismapped(), "Scrollbar shown although content fits"
            card_width = router_box.master.winfo_width()
            for height in (minimum, minimum + app.root.winfo_pixels("80p")):
                app.root.geometry(f"{width}x{height}")
                app.root.update()
                assert app.main_scrollbar.winfo_ismapped(), "Expanded router should overflow a short window"
                assert router_box.master.winfo_width() == card_width, "Scrollbar changed card width"
                assert app.btn_bar.winfo_ismapped() and app.btn_bar.winfo_rooty() + app.btn_bar.winfo_height() <= app.root.winfo_rooty() + app.root.winfo_height(), "Toolbar not pinned inside the window"
                card_height = router_box.master.winfo_height()
                app.main_canvas.yview_moveto(0)
                app.values["cpu_temp"].event_generate("<MouseWheel>", delta=-120)
                app.root.update()
                assert app.main_canvas.yview()[0] > 0, "Wheel over a label did not scroll"
                router_box.toggle()
                app.root.update()
                assert not router_box.winfo_manager() and "router:primary" in app.settings["collapsed"]
                assert router_box.master.winfo_height() < card_height
                assert app.root.winfo_height() == height, "Collapse resized the window"
                assert device_row.winfo_height() == device_height, "Collapse stretched device cards"
                assert app.root.minsize()[1] == minimum, "Expanded content changed minimum height"
                router_box.toggle()
                app.root.update()
                assert router_box.winfo_manager() == "pack" and "router:primary" not in app.settings["collapsed"]
                assert app.root.winfo_height() == height
                assert device_row.winfo_height() == device_height
            # A collapsed group keeps its key reading in the header.
            app.case_box.toggle()
            app.render(app.data)
            assert app.case_box.summary.winfo_manager() == "pack" and app.case_box.summary.unit.cget("text") == "RPM"
            app.case_box.toggle()
            assert not app.case_box.summary.winfo_manager()
            # The user's window geometry is remembered.
            app._save_geometry()
            assert app.settings["window"]["height"] == app.root.winfo_height()
            app.render(dict(app.data, routers=[dict(openwrt.empty_reading(), id="primary", name="主路由")]))
            assert app.router_widgets["primary"][1][0].cget("text") == "未连接"
            app.render(dict(app.data, router=None, routers=[]))
            assert not app.router_group.winfo_manager()
            # Multiple routers render independent values and offline state; removed devices disappear.
            primary = dict(router, id="primary", name="主路由")
            second = dict(openwrt.empty_reading(), id="second", name="旁路由")
            app.render(dict(app.data, routers=[primary, second]))
            assert app.router_widgets["primary"][1][2]["temp"].cget("text") == "39 °C"
            first_box, first_widgets = app.router_widgets["primary"]
            second_box, second_widgets = app.router_widgets["second"]
            app.root.update_idletasks()
            assert first_box.master is not second_box.master
            assert first_box.master.winfo_manager() == second_box.master.winfo_manager() == "pack"
            assert second_widgets[0].cget("text") == "未连接"
            assert second_box.title_label.cget("text") == "旁路由"
            first_box.toggle()
            assert not first_box.winfo_manager() and second_box.winfo_manager() == "pack"
            second_box.toggle()
            assert not second_box.winfo_manager()
            assert "router:primary" in app.settings["collapsed"] and "router:second" in app.settings["collapsed"]
            first_box.toggle()
            assert first_box.winfo_manager() == "pack" and not second_box.winfo_manager()
            # Reordering and removing the first device keep the second device's fold state.
            app.render(dict(app.data, routers=[second, primary]))
            assert [w for w in app.main_content.pack_slaves() if w in (second_box.master, first_box.master)] == [second_box.master, first_box.master]
            assert not second_box.winfo_manager()
            app.render(dict(app.data, routers=[second]))
            assert set(app.router_widgets) == {"second"}
            assert app.router_widgets["second"][0] is second_box and not second_box.winfo_manager()
            assert app.router_widgets["second"][1][0].cget("text") == "未连接"
            app.render(dict(app.data, routers=[]))
            assert not app.router_widgets
            app.render(dict(app.data, routers=[second]))
            assert not app.router_widgets["second"][0].winfo_manager(), "Recreating a router card lost fold state"
            app.router_widgets["second"][0].toggle()
            app.render(dict(app.data, routers=[]))
            # OpenWrt and remote software have independent cards and sensor values.
            pc = dict(remote.empty_reading(), id="pc", name="书房电脑", type="hwmonitor", offline=False,
                      cpu_temp=55, cpu_load=25, mem_load=50, mem_used=8 * 1024 ** 3, mem_total=16 * 1024 ** 3,
                      net_up=1024, net_down=2048)
            app.render(dict(app.data, routers=[primary, pc]))
            pc_box, pc_widgets = app.router_widgets["pc"]
            assert app.router_widgets["primary"][0].master.winfo_manager() == "pack"
            assert pc_box.master.winfo_manager() == "pack"
            assert not pc_widgets[0].winfo_manager(), "Connected computer displayed redundant status"
            assert pc_box.cpu_usage.cget("text") == "C 25%"
            assert pc_box.gpu_usage.cget("text") == "G --%"
            assert app.router_widgets["primary"][0].cpu_usage.cget("text") == "C 12%"
            assert pc_box._vals["cpu_temp"].cget("text") == "55 °C"
            assert pc_box._vals["gpu_temp"].cget("text") == "--", "Remote computer used local GPU data"
            assert pc_box._vals["mem_load"].cget("text") == "8.0/16.0 GB  50 %"
            # 展开时标题行只留名称, 读数 (含网速) 都在下方; 收起后才显示徽标和网速摘要。
            for widget in (pc_box.cpu_usage, pc_box.gpu_usage, pc_box.header_rates, pc_widgets[0]):
                assert not widget.winfo_manager(), "Expanded device header still shows readings"
            assert pc_box._vals["net"].cget("text") == "↑ 1.0 KB/s  ↓ 2.0 KB/s"
            primary_box = app.router_widgets["primary"][0]
            assert app.router_widgets["primary"][1][2]["nic"].cget("text") == "eth0"
            pc_box.toggle()
            assert not pc_box.winfo_manager() and "router:pc" in app.settings["collapsed"]
            assert pc_box.cpu_usage.winfo_manager() == "grid" and pc_box.header_rates.winfo_manager() == "grid"
            if primary_box.winfo_manager():
                primary_box.toggle()  # 两张卡片都收起, 才能比较标题行各列是否对齐
            # Device headers share aligned metric/rate columns on a single row.
            # Offline badges and 100% values must remain readable at both supported widths.
            geometry = app.root.geometry()
            narrow_pc = dict(pc, extra_temps=[("storage", "SSD", 36)])
            app.render(dict(app.data, routers=[primary, narrow_pc]))
            for card_width in (app.root.minsize()[0], app.root.winfo_pixels("400p")):
                app.root.geometry(f"{card_width}x{app.root.winfo_height()}")
                app.root.update()
                for cpu in (0, 100):
                    app.render(dict(app.data, routers=[primary, dict(narrow_pc, cpu_load=cpu, gpu_load=cpu)]))
                    app.root.update_idletasks()
                    assert pc_box.cpu_usage.cget("text") == f"C {cpu}%"
                    assert pc_box.gpu_usage.cget("text") == f"G {cpu}%"
                assert not pc_box.summary.winfo_manager(), "Collapsed remote card showed temperature"
                assert pc_box.master.pack_slaves() == [pc_box.head], "Collapsed remote card showed its body"
                def check_header(box):
                    labels = [w for w in descendants(box.head) if isinstance(w, main_window.tk.Label)
                              and w.winfo_ismapped() and w is not box.title_label]
                    for label in labels:
                        assert label.winfo_width() >= label.winfo_reqwidth(), f"Device header clipped {label.cget('text')}"
                        assert label.winfo_rootx() >= box.head.winfo_rootx()
                        assert label.winfo_rootx() + label.winfo_width() <= box.head.winfo_rootx() + box.head.winfo_width()
                check_header(pc_box)
                # 标题行始终单行: 名称、徽标和网速垂直居中在同一行, 名称至少保留几个字的宽度。
                head_mid = pc_box.head.winfo_rooty() + pc_box.head.winfo_height() // 2
                for widget in (pc_box.title_label, pc_box.cpu_usage, pc_box.header_rates):
                    assert abs(widget.winfo_rooty() + widget.winfo_height() // 2 - head_mid) <= 2, "Device header wrapped"
                assert pc_box.title_label.winfo_width() >= app.root.winfo_pixels("36p"), "Device name squeezed out"
                cpu_left = pc_box.cpu_usage.winfo_rootx()
                cpu_right = cpu_left + pc_box.cpu_usage.winfo_width()
                assert cpu_right <= pc_box.gpu_usage.winfo_rootx()
                assert pc_box.gpu_usage.winfo_rootx() + pc_box.gpu_usage.winfo_width() <= pc_box.header_rates.winfo_rootx()
                router_box, router_widgets = app.router_widgets["primary"]
                badge = router_widgets[0]
                assert badge.cget("text") == "eth0"
                check_header(router_box)
                assert router_box.cpu_usage.winfo_rootx() == cpu_left
                assert router_box.header_rates.winfo_rootx() == pc_box.header_rates.winfo_rootx()
                offline = dict(remote.empty_reading(), id="pc", name="办公室电脑", type="hwmonitor")
                app.render(dict(app.data, routers=[primary, offline]))
                app.root.update_idletasks()
                check_header(pc_box)
                assert pc_widgets[0].winfo_manager() == "grid"
                # Nested badges and speed labels still toggle the complete card.
                # 合成点击在 Windows 上按屏幕位置投递: 关掉上面重新打开的"自定义显示",
                # 临时释放设置窗口的模态抓取并把主窗口提到最前, 验证后再恢复。
                # 每次按下都补上松开, 否则 Tk 认为按键仍按着, 后续点击会送到同一控件。
                existing_custom = getattr(app, "customization_win", None)
                if existing_custom and existing_custom.winfo_exists():
                    existing_custom.destroy()
                grab = app.root.grab_current()
                if grab:
                    grab.grab_release()
                app.root.lift()
                app.root.update()
                for expanded in (True, False):
                    pc_box.cpu_usage.event_generate("<Button-1>")
                    pc_box.cpu_usage.event_generate("<ButtonRelease-1>")
                    assert bool(pc_box.winfo_manager()) == expanded
                if grab:
                    grab.lift()
                    grab.grab_set()
            app.root.geometry(geometry)
            offline_pc = dict(remote.empty_reading(), id="pc", name="书房电脑", type="hwmonitor")
            app.render(dict(app.data, routers=[primary, offline_pc]))
            assert pc_widgets[0].cget("text") == "未连接"
            assert pc_box.cpu_usage.cget("text") == "C --%"
            assert pc_box.gpu_usage.cget("text") == "G --%"
            assert pc_widgets[0].winfo_manager() == "grid"
            assert pc_box._vals["cpu_temp"].cget("text") == "--", "Offline computer retained stale readings"
            app.render(dict(app.data, routers=[primary, pc]))
            assert pc_box._vals["cpu_temp"].cget("text") == "55 °C" and not pc_box.winfo_manager()
            pc_box.toggle()
            app.settings["display"]["router:pc"] = {"visible": False, "name": "书房", "order": 0}
            app.render(dict(app.data, routers=[primary, pc]))
            assert not pc_box.master.winfo_manager() and pc_box.title_label.cget("text") == "书房"
            app.settings["display"] = {}
            app.render(dict(app.data, routers=[]))
            # Customisation lists each configured router, including disabled devices.
            original_configs, original_data = app.settings["routers"], app.data
            app.settings["routers"] = [dict(settings.DEFAULT_ROUTER, id="primary", name="主路由"),
                                       dict(settings.DEFAULT_ROUTER, id="second", name="旁路由")]
            app.data = dict(original_data, routers=[primary, second])
            existing_custom = getattr(app, "customization_win", None)
            if existing_custom and existing_custom.winfo_exists():
                existing_custom.destroy()
            def open_router_customisation():
                app.show_customization()
                app.root.update_idletasks()
                widgets = list(descendants(app.customization_win))
                selector = next(w for w in widgets if isinstance(w, ttk.Combobox))
                selector.set("可选分组")
                selector.event_generate("<<ComboboxSelected>>")
                return widgets, next(w for w in widgets if isinstance(w, ttk.Treeview))
            widgets, custom_tree = open_router_customisation()
            assert "router" not in custom_tree.get_children()
            assert {"router:primary", "router:second"} <= set(custom_tree.get_children())
            custom_tree.selection_set("router:second")
            custom_tree.event_generate("<<TreeviewSelect>>")
            custom_entry = next(w for w in widgets if isinstance(w, ttk.Entry) and not isinstance(w, ttk.Combobox))
            custom_entry.delete(0, "end")
            custom_entry.insert(0, "旁路由监控")
            next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "上移").invoke()
            custom_tree.selection_set("router:primary")
            custom_tree.event_generate("<<TreeviewSelect>>")
            next(w for w in widgets if isinstance(w, ttk.Checkbutton) and w.cget("text") == "显示").invoke()
            next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "保存").invoke()
            assert not app.router_widgets["primary"][0].master.winfo_manager()
            assert app.router_widgets["second"][0].master.winfo_manager() == "pack"
            assert app.router_widgets["second"][0].title_label.cget("text") == "旁路由监控"
            app.settings["display"]["router:primary"]["visible"] = True
            app.render(app.data)
            cards = [app.router_widgets[key][0].master for key in ("second", "primary")]
            assert [w for w in app.main_content.pack_slaves() if w in cards] == cards
            widgets, custom_tree = open_router_customisation()
            next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "恢复默认").invoke()
            next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "保存").invoke()
            assert app.router_widgets["second"][0].title_label.cget("text") == "旁路由"
            assert all(box.master.winfo_manager() == "pack" for box, _ in app.router_widgets.values())
            app.settings["routers"], app.data = original_configs, original_data
            app.settings["display"] = {}
            app.render(app.data)
            app.settings["display"] = {key: {"visible": False} for key in app.groups}
            app._apply_display()
            app.render(app.data)
            app.root.update()
            assert not app.main_scrollbar.winfo_ismapped(), "Scrollbar stayed visible when content fits"
            assert app.main_canvas.yview() == (0.0, 1.0), "View did not reset after content shrank"
            app.values["cpu_temp"].event_generate("<MouseWheel>", delta=-120)
            app.root.update()
            assert app.main_canvas.yview() == (0.0, 1.0), "Fitting content scrolled into empty space"
            app.settings["display"] = {}
            app._apply_display()
            app.render(app.data)
            app.render(dict(app.data, error=main_window.lhm.NO_PYTHONNET))
            app.root.update()
            assert app.action_btn.winfo_manager() and app._action == app.install_deps
            app.render(app.data)
            app.root.update()
            assert bool(app.action_btn.winfo_manager()) == app.pawnio_missing
            with patch.object(app.tray, "menu", return_value="floating"):
                app.tray.events.append("menu")
                app._tray_events()
            fw = app.float_win
            assert fw is not None, "Tray menu did not open the floating window"
            assert fw.winfo_exists()
            app.root.update()
            assert fw.rows["cpu"].value.unit_label.cget("text") == "°C"
            check_floating_items(fw)
            fw._vars = {"show_net": main_window.tk.BooleanVar(value=False)}
            fw._toggle("show_net")
            assert not fw.rows["net"].frame.winfo_manager() and not fw.divider.winfo_manager()
            fw._settle(fw.work[0] + 3, fw.work[1] + 100, save=False)
            assert fw.pos[0] == fw.work[0] and fw.edge in ("left", None)
            if fw.edge:
                fw.conceal()
                while fw.sliding:
                    app.root.update()
                assert fw.hidden and fw.winfo_width() == floating_mod.STRIP
                fw.reveal()
                while fw.sliding:
                    app.root.update()
                assert not fw.hidden and fw.winfo_rootx() == fw.pos[0]
            with patch.object(app.tray, "menu", return_value="floating") as tray_menu:
                app.tray.events.append("menu")
                app._tray_events()
            assert tray_menu.call_args.kwargs["floating"] and app.float_win is None, "Tray menu did not close the floating window"
            app.settings["display"] = {}
            app._apply_display()
            app.render(app.data)
            if "--preview" not in sys.argv:
                for window in app.root.winfo_children():
                    if isinstance(window, main_window.tk.Toplevel):
                        window.destroy()
                check_display_changes()
                from tkinter import filedialog
                payload = {"error": None, "model": "Fixture PC", "os": "Windows", "details": []}
                with patch.object(filedialog, "asksaveasfilename", return_value=str(paths.DATA / "report.json")), patch("hwmonitor.ui.settings_dialog.hwinfo.load", return_value=payload):
                    app.export_diagnostics()
                app.root.after(1200, finish)
        except Exception as e:
            failures.append(traceback.format_exc())
            app.quit()
        finally:
            frozen.stop()

    def finish():
        try:
            assert (paths.DATA / "report.json").exists()
            assert app.collector.is_alive()
        except Exception as e:
            failures.append(traceback.format_exc())
        app.quit()

    app.root.after(1200, check_main)
    app.root.mainloop()

if failures:
    print("\n".join(failures), file=sys.stderr)  # setup_logging 把 excepthook 改成写日志文件, CI 里看不到回溯, 这里直接打到控制台
    raise AssertionError("\n".join(failures))
print("GUI integration passed: main, charts (17,280 points), settings, customisation, floating window, display scaling, export and clean exit")
