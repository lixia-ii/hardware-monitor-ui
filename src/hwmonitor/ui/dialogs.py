"""通用对话框: 深色模态小窗、居中显示、后台任务, 以及关闭询问和 PawnIO 安装提示。"""
import logging
import queue
import threading
import tkinter as tk
from tkinter import ttk

from hwmonitor.ui.theme import BG, BORDER, FG, FIELD, set_icon, font as ui_font


def place_window(window, width, height, min_width, min_height):
    """按父窗口所在显示器的可用工作区设置首次显示尺寸，避免依赖未映射窗口的实际宽高。"""
    from hwmonitor.ui.floating import work_area
    parent = window.master
    cx = parent.winfo_rootx() + parent.winfo_width() // 2
    cy = parent.winfo_rooty() + parent.winfo_height() // 2
    left, top, right, bottom = work_area(window, cx, cy)
    pixels = window.winfo_pixels
    width = min(pixels(width), max(200, right - left - 24))
    height = min(pixels(height), max(160, bottom - top - pixels("45p")))
    window.minsize(min(width, pixels(min_width)), min(height, pixels(min_height)))
    x = max(left, min(cx - width // 2, right - width - 12))
    y = max(top, min(cy - height // 2, bottom - height - pixels("40p")))
    window.geometry(f"{width}x{height}+{x}+{y}")


def window_header(window, title):
    header = ttk.Frame(window, padding=("14p", "11p", "14p", "9p"))
    header.pack(fill="x")
    ttk.Label(header, text=title, font=ui_font(16, "bold")).pack(side="left")
    return header


def segments(parent, var, labels, command=None):
    buttons = ttk.Frame(parent)
    for label in labels:
        ttk.Radiobutton(buttons, text=label, variable=var, value=label, style="Segment.TRadiobutton",
                        command=command).pack(side="left", padx=1)
    return buttons


def scroll_canvas(window):
    canvas = tk.Canvas(window, bg=BG, highlightthickness=0, borderwidth=0, height=1, width=1,
                       yscrollincrement=1)
    canvas.pack(fill="both", expand=True, padx="14p", pady=(0, "8p"))
    scroll = ttk.Scrollbar(window, style="Thin.Vertical.TScrollbar", command=canvas.yview)
    def sync(first, last):
        scroll.set(first, last)
        if float(first) == 0 and float(last) == 1:
            scroll.place_forget()
        elif not scroll.winfo_manager():
            scroll.place(in_=canvas, relx=1, x=window.winfo_pixels("3p"), rely=0, relheight=1)
    canvas.configure(yscrollcommand=sync)
    def wheel(event):
        if scroll.winfo_manager():
            canvas.yview_scroll(-round(event.delta * window.winfo_pixels("36p") / 120), "units")
    window.bind("<MouseWheel>", wheel, add="+")
    return canvas


def copy_text(owner, text):
    try:
        owner.clipboard_clear()
        owner.clipboard_append(text)
        return "已复制"
    except tk.TclError:
        return "复制失败"


def show_tip(owner, text):
    from hwmonitor.ui.floating import work_area
    x, y = owner.winfo_pointerxy()
    left, top, right, bottom = work_area(owner, x, y)
    tip = tk.Toplevel(owner)
    tip.withdraw()
    tip.overrideredirect(True)
    tip.attributes("-topmost", True)
    tk.Label(tip, text=text, bg=FIELD, fg=FG, justify="left", font=ui_font(9), wraplength="220p",
             padx="7p", pady="5p", highlightthickness=1, highlightbackground=BORDER).pack()
    tip.update_idletasks()
    x = max(left, min(x, right - tip.winfo_reqwidth()))
    y = y + 20 if y + 20 + tip.winfo_reqheight() <= bottom else max(top, y - tip.winfo_reqheight() - 6)
    tip.geometry(f"+{x}+{y}")
    tip.deiconify()
    return tip


class DialogMixin:
    @staticmethod
    def _hover_hint(widget, text):
        tip = job = None

        def show():
            nonlocal tip, job
            job = None
            message = text()
            if message and widget.winfo_viewable():
                tip = show_tip(widget, message)

        def hide(_=None):
            nonlocal tip, job
            if job is not None:
                widget.after_cancel(job)
                job = None
            if tip is not None:
                tip.destroy()
                tip = None

        def enter(_):
            nonlocal job
            hide()
            job = widget.after(350, show)

        widget.bind("<Enter>", enter, add="+")
        for event in ("<Leave>", "<Unmap>", "<ButtonPress>", "<Destroy>"):
            widget.bind(event, hide, add="+")
        return hide

    @staticmethod
    def _hint(parent, text):
        label = ttk.Label(parent, text=text, style="Hint.TLabel", justify="left", wraplength=300)
        label.pack(fill="x", pady=("4p", 0))
        label.bind("<Configure>", lambda e: label.configure(wraplength=max(80, e.width)))
        return label

    @staticmethod
    def _size_dialog(w, width, height):
        # Leave room for the title bar/taskbar, also at 150–200% DPI.
        max_w, max_h = w.winfo_screenwidth() - 60, w.winfo_screenheight() - 100
        w.geometry(f"{min(w.winfo_pixels(width), max_w)}x{min(w.winfo_pixels(height), max_h)}")
        w.minsize(min(w.winfo_pixels("360p"), max_w), min(w.winfo_pixels("300p"), max_h))

    def _background(self, window, job, done):
        result = queue.SimpleQueue()
        def work():
            try:
                result.put((True, job()))
            except Exception as e:
                logging.getLogger(__name__).exception("Background action failed")
                result.put((False, str(e)))
        threading.Thread(target=work, daemon=True).start()
        def wait():
            if not window.winfo_exists():
                return
            try:
                ok, value = result.get_nowait()
            except queue.Empty:
                window.after(100, wait)
                return
            if ok:
                done(value)
            else:
                self._flash("操作失败：" + value, "error")
                done(None)
        wait()

    def center_on_main(self, w):
        """把 w 放到主窗口所在显示器的工作区内，并尽量居中到主窗口。"""
        from hwmonitor.ui.floating import work_area
        w.update_idletasks()
        cx = self.root.winfo_rootx() + max(self.root.winfo_width(), 1) // 2
        cy = self.root.winfo_rooty() + max(self.root.winfo_height(), 1) // 2
        left, top, right, bottom = work_area(w, cx, cy)
        max_w = max(200, right - left - 24)
        max_h = max(160, bottom - top - 24)
        mw = min(max(w.winfo_width(), w.minsize()[0]), max_w)
        mh = min(max(w.winfo_height(), w.minsize()[1]), max_h)
        x = self.root.winfo_x() + (self.root.winfo_width() - mw) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - mh) // 2
        x = max(left, min(x, right - mw))
        y = max(top, min(y, bottom - mh))
        w.geometry(f"{mw}x{mh}+{x}+{y}")

    def _dialog(self, title, parent=None, resizable=False):
        """深色模态小窗。返回 (窗口, 内容框架); 内容填好后调用 _show_dialog。"""
        parent = parent or self.root
        w = tk.Toplevel(parent)
        w.withdraw()  # 摆好位置再显示, 免得先在左上角闪一下
        w.title(title)
        w.configure(bg=BG)
        w.resizable(resizable, resizable)
        w.transient(parent)
        w.attributes("-topmost", self.root.attributes("-topmost"))
        set_icon(w)
        body = ttk.Frame(w, padding=("16p", "14p", "16p", "12p"))
        body.pack(fill="both", expand=True)
        w.bind("<Escape>", lambda _: w.destroy())
        return w, body

    def _show_dialog(self, w):
        previous = self.root.grab_current()
        def restore_grab(event):
            if event.widget is w and previous and previous.winfo_exists():
                previous.grab_set()
                previous.focus_set()
        w.bind("<Destroy>", restore_grab, add="+")
        self.center_on_main(w)
        w.deiconify()
        set_icon(w)  # Mapping a resizable/transient dialog can recreate its native frame.
        w.grab_set()
        w.focus_set()

    def _confirm_delete_device(self, name):
        w, body = self._dialog("删除设备", parent=self.settings_win)
        result = []
        ttk.Label(body, text=f"确定要删除设备“{name}”吗？", font=ui_font(10),
                  wraplength="280p", justify="left").pack(anchor="w")
        self._hint(body, "删除后将停止监控该设备。")
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=("12p", 0))
        def confirm():
            result.append(True)
            w.destroy()
        ttk.Button(buttons, text="删除", style="Accent.TButton", command=confirm).pack(side="right")
        cancel = ttk.Button(buttons, text="取消", command=w.destroy)
        cancel.pack(side="right", padx=(0, "6p"))
        self._show_dialog(w)
        cancel.focus_set()
        w.wait_window()
        return bool(result)

    def _ask_close(self):
        """询问退出还是最小化到托盘。返回 "tray" / "exit", 取消返回 None。"""
        w, body = self._dialog("关闭硬件监控")
        result = []
        remember = tk.BooleanVar(value=False)
        ttk.Label(body, text="要退出程序, 还是最小化到托盘?", font=ui_font(10)).pack(anchor="w")
        ttk.Label(body, text="最小化后点击右下角托盘图标可恢复窗口。", style="Hint.TLabel").pack(
            anchor="w", pady=("4p", "10p"))
        ttk.Checkbutton(body, text="记住我的选择 (可在「设置」中修改)", variable=remember,
                        cursor="hand2").pack(anchor="w", pady=(0, "12p"))
        btns = ttk.Frame(body)
        btns.pack(fill="x")

        def choose(action):
            result.append(action)
            if remember.get():
                self.settings["close_action"] = action
                self._save_settings()
            w.destroy()
        ttk.Button(btns, text="退出", style="Accent.TButton", command=lambda: choose("exit"),
                   cursor="hand2").pack(side="right")
        ttk.Button(btns, text="最小化到托盘", command=lambda: choose("tray"),
                   cursor="hand2").pack(side="right", padx=(0, "6p"))
        self._show_dialog(w)
        w.wait_window()
        return result[0] if result else None

    def _ask_pawnio(self, state):
        w, body = self._dialog("安装 PawnIO 驱动" if state == "missing" else "更新 PawnIO 驱动")
        result = []
        ttk.Label(body, text="需要安装 PawnIO 驱动才能读取 CPU 温度和主板风扇转速。" if state == "missing"
                  else "PawnIO 驱动版本过旧，更新后才能读取 CPU 温度和主板风扇转速。",
                  font=ui_font(10), wraplength="280p", justify="left").pack(anchor="w")
        ttk.Label(body, text="PawnIO 是 LibreHardwareMonitor 使用的开源驱动，只需安装一次。\n"
                  "安装程序是英文界面，按提示点击确定即可。", style="Hint.TLabel", justify="left").pack(
            anchor="w", pady=("4p", "12p"))
        btns = ttk.Frame(body)
        btns.pack(fill="x")

        def choose(ok):
            result.append(ok)
            w.destroy()
        ttk.Button(btns, text="安装", style="Accent.TButton", command=lambda: choose(True),
                   cursor="hand2").pack(side="right")
        ttk.Button(btns, text="暂不安装", command=lambda: choose(False), cursor="hand2").pack(side="right", padx=(0, "6p"))
        self._show_dialog(w)
        w.wait_window()
        return bool(result and result[0])
