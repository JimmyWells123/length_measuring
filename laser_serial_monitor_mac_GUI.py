"""
激光器串口监视器 - macOS 版
自动调用 socat 创建虚拟串口对，无需手动操作终端。

依赖：
  brew install socat
  pip install pyserial
"""

import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import serial
import serial.tools.list_ports


LASER_ON_CMD = bytes([0xAA, 0x00, 0x11, 0xCC, 0x33, 0xC3, 0x3C])
LASER_OFF_CMD = bytes([0xAA, 0x00, 0x10, 0xCC, 0x33, 0xC3, 0x3C])
CMD_LEN = len(LASER_ON_CMD)

COLOR_ON = "#00c853"
COLOR_OFF = "#d50000"
COLOR_UNKNOWN = "#757575"

PTY_PATTERN = re.compile(r"PTY is (/dev/\S+)")


class LaserMonitorMacGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("激光器串口监视器（macOS 虚拟串口）")
        self.root.geometry("660x600")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.socat_proc = None
        self.pty_monitor = None   # 本程序监听端
        self.pty_control = None   # 给 distance_laser_interlock_GUI.py 用的端

        self.ser = None
        self.reader_thread = None
        self.stop_event = threading.Event()
        self.cmd_count = 0

        self.create_widgets()

    def create_widgets(self):
        # --- 虚拟串口管理 ---
        vport_frame = ttk.LabelFrame(self.root, text="虚拟串口（socat）")
        vport_frame.pack(fill="x", padx=10, pady=8)
        vport_frame.columnconfigure(1, weight=1)

        self.create_button = ttk.Button(
            vport_frame, text="创建虚拟串口对", command=self.create_vports
        )
        self.create_button.grid(row=0, column=0, padx=8, pady=8)

        self.destroy_button = ttk.Button(
            vport_frame, text="销毁虚拟串口", command=self.destroy_vports, state="disabled"
        )
        self.destroy_button.grid(row=0, column=1, sticky="w", padx=5, pady=8)

        self.socat_status_var = tk.StringVar(value="socat：未运行")
        ttk.Label(vport_frame, textvariable=self.socat_status_var).grid(
            row=1, column=0, columnspan=3, sticky="w", padx=8, pady=2
        )

        # 监听端路径（只读展示）
        ttk.Label(vport_frame, text="监视器串口：").grid(row=2, column=0, sticky="w", padx=8, pady=4)
        self.monitor_pty_var = tk.StringVar(value="—")
        ttk.Label(vport_frame, textvariable=self.monitor_pty_var,
                  foreground="#1565c0", font=("Menlo", 11)).grid(
            row=2, column=1, sticky="w", padx=4, pady=4
        )

        # 控制端路径（带复制按钮）
        ttk.Label(vport_frame, text="填入联锁程序：").grid(row=3, column=0, sticky="w", padx=8, pady=4)
        self.control_pty_var = tk.StringVar(value="—")
        ttk.Label(vport_frame, textvariable=self.control_pty_var,
                  foreground="#558b2f", font=("Menlo", 11, "bold")).grid(
            row=3, column=1, sticky="w", padx=4, pady=4
        )
        ttk.Button(vport_frame, text="复制", command=self.copy_control_pty).grid(
            row=3, column=2, padx=6, pady=4
        )

        # --- 手动串口（备用）---
        manual_frame = ttk.LabelFrame(self.root, text="手动指定串口（备用）")
        manual_frame.pack(fill="x", padx=10, pady=5)
        manual_frame.columnconfigure(1, weight=1)

        ttk.Label(manual_frame, text="串口路径").grid(row=0, column=0, padx=5, pady=6)
        self.manual_port_var = tk.StringVar()
        ttk.Entry(manual_frame, textvariable=self.manual_port_var, width=22).grid(
            row=0, column=1, sticky="ew", padx=5, pady=6
        )
        ttk.Label(manual_frame, text="波特率").grid(row=0, column=2, padx=5, pady=6)
        self.baud_var = tk.StringVar(value="115200")
        ttk.Entry(manual_frame, textvariable=self.baud_var, width=10).grid(
            row=0, column=3, padx=5, pady=6
        )
        self.manual_connect_btn = ttk.Button(
            manual_frame, text="连接", command=self.manual_connect
        )
        self.manual_connect_btn.grid(row=0, column=4, padx=5, pady=6)
        self.manual_disconnect_btn = ttk.Button(
            manual_frame, text="断开", command=self.disconnect_serial, state="disabled"
        )
        self.manual_disconnect_btn.grid(row=0, column=5, padx=5, pady=6)

        self.serial_status_var = tk.StringVar(value="串口：未连接")
        ttk.Label(manual_frame, textvariable=self.serial_status_var).grid(
            row=1, column=0, columnspan=6, sticky="w", padx=8, pady=2
        )

        # --- 激光状态大显示 ---
        state_outer = ttk.LabelFrame(self.root, text="当前激光器状态")
        state_outer.pack(fill="x", padx=10, pady=5)

        self.state_canvas = tk.Canvas(
            state_outer, height=80, bg=COLOR_UNKNOWN, highlightthickness=0
        )
        self.state_canvas.pack(fill="x", padx=6, pady=6)
        self.state_text_id = self.state_canvas.create_text(
            300, 40, text="未知", fill="white", font=("Helvetica", 28, "bold")
        )
        self.state_canvas.bind("<Configure>", self._on_canvas_resize)

        # --- 统计 ---
        stats_frame = ttk.Frame(self.root)
        stats_frame.pack(fill="x", padx=14, pady=2)
        self.count_var = tk.StringVar(value="收到指令总数：0")
        ttk.Label(stats_frame, textvariable=self.count_var).pack(side="left")
        ttk.Button(stats_frame, text="清空日志", command=self.clear_log).pack(side="right")

        # --- 日志 ---
        log_frame = ttk.LabelFrame(self.root, text="指令日志")
        log_frame.pack(fill="both", expand=True, padx=10, pady=8)
        self.log_text = tk.Text(log_frame, height=14, font=("Menlo", 10))
        self.log_text.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        sb.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.tag_configure("on", foreground=COLOR_ON)
        self.log_text.tag_configure("off", foreground=COLOR_OFF)
        self.log_text.tag_configure("warn", foreground="orange")

    def _on_canvas_resize(self, event):
        self.state_canvas.coords(self.state_text_id, event.width / 2, 40)

    # -------------------------------------------------------------------------
    # socat 虚拟串口管理
    # -------------------------------------------------------------------------

    def create_vports(self):
        if self.socat_proc and self.socat_proc.poll() is None:
            return

        self.create_button.configure(state="disabled")
        self.socat_status_var.set("socat：正在创建虚拟串口...")
        self.log("正在启动 socat...")

        t = threading.Thread(target=self._start_socat, daemon=True)
        t.start()

    def _start_socat(self):
        try:
            proc = subprocess.Popen(
                ["socat", "-d", "-d", "pty,raw,echo=0", "pty,raw,echo=0"],
                stderr=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
            )
            self.socat_proc = proc

            # 从 stderr 读出两条 "PTY is /dev/ttysXXX" 行
            ptys = []
            while len(ptys) < 2:
                line = proc.stderr.readline().decode("utf-8", errors="replace")
                if not line:
                    break
                m = PTY_PATTERN.search(line)
                if m:
                    ptys.append(m.group(1))

            if len(ptys) < 2:
                self.root.after(0, self._on_socat_failed, "未能解析到串口路径，请确认已安装 socat")
                return

            self.pty_monitor = ptys[0]
            self.pty_control = ptys[1]
            self.root.after(0, self._on_socat_ready)

        except FileNotFoundError:
            self.root.after(0, self._on_socat_failed,
                            "找不到 socat，请先运行：brew install socat")
        except Exception as exc:
            self.root.after(0, self._on_socat_failed, str(exc))

    def _on_socat_ready(self):
        self.monitor_pty_var.set(self.pty_monitor)
        self.control_pty_var.set(self.pty_control)
        self.socat_status_var.set("socat：运行中")
        self.destroy_button.configure(state="normal")
        self.log(f"虚拟串口已创建")
        self.log(f"  监视器端：{self.pty_monitor}")
        self.log(f"  联锁程序端：{self.pty_control}")

        # 自动连接监视端
        self.manual_port_var.set(self.pty_monitor)
        self._open_serial(self.pty_monitor, int(self.baud_var.get()))

    def _on_socat_failed(self, reason):
        self.socat_status_var.set(f"socat：失败 - {reason}")
        self.create_button.configure(state="normal")
        self.log(f"socat 启动失败：{reason}", "warn")
        messagebox.showerror("socat 错误", reason)

    def destroy_vports(self):
        self.disconnect_serial()
        if self.socat_proc and self.socat_proc.poll() is None:
            self.socat_proc.terminate()
            self.socat_proc = None
        self.pty_monitor = None
        self.pty_control = None
        self.monitor_pty_var.set("—")
        self.control_pty_var.set("—")
        self.socat_status_var.set("socat：未运行")
        self.destroy_button.configure(state="disabled")
        self.create_button.configure(state="normal")
        self.log("虚拟串口已销毁")

    def copy_control_pty(self):
        path = self.pty_control or ""
        if path and path != "—":
            self.root.clipboard_clear()
            self.root.clipboard_append(path)
            self.log(f"已复制到剪贴板：{path}")

    # -------------------------------------------------------------------------
    # 串口连接
    # -------------------------------------------------------------------------

    def manual_connect(self):
        port = self.manual_port_var.get().strip()
        if not port:
            messagebox.showwarning("提示", "请输入串口路径。")
            return
        try:
            baudrate = int(self.baud_var.get())
        except ValueError:
            messagebox.showerror("波特率错误", "波特率必须是整数。")
            return
        self._open_serial(port, baudrate)

    def _open_serial(self, port, baudrate):
        self.disconnect_serial()
        try:
            self.ser = serial.Serial(port, baudrate, timeout=0.1)
            self.serial_status_var.set(f"串口：已连接 {port} @ {baudrate}")
            self.manual_connect_btn.configure(state="disabled")
            self.manual_disconnect_btn.configure(state="normal")
            self.log(f"开始监听 {port} @ {baudrate}")
            self.stop_event.clear()
            self.reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
            self.reader_thread.start()
        except Exception as exc:
            self.ser = None
            self.serial_status_var.set(f"串口：连接失败")
            self.manual_connect_btn.configure(state="normal")
            self.log(f"串口连接失败：{exc}", "warn")
            messagebox.showerror("串口错误", str(exc))

    def disconnect_serial(self):
        self.stop_event.set()
        if self.ser and self.ser.is_open:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None
        self.serial_status_var.set("串口：未连接")
        self.manual_connect_btn.configure(state="normal")
        self.manual_disconnect_btn.configure(state="disabled")

    # -------------------------------------------------------------------------
    # 读取线程
    # -------------------------------------------------------------------------

    def _reader_loop(self):
        buffer = bytearray()
        while not self.stop_event.is_set():
            try:
                if not self.ser or not self.ser.is_open:
                    self.root.after(0, self._on_port_lost)
                    break

                waiting = self.ser.in_waiting
                if waiting > 0:
                    buffer.extend(self.ser.read(waiting))

                    while len(buffer) >= CMD_LEN:
                        chunk = bytes(buffer[:CMD_LEN])
                        if chunk == LASER_ON_CMD:
                            self.root.after(0, self._on_laser_on, chunk)
                            buffer = buffer[CMD_LEN:]
                        elif chunk == LASER_OFF_CMD:
                            self.root.after(0, self._on_laser_off, chunk)
                            buffer = buffer[CMD_LEN:]
                        elif buffer[0] == 0xAA:
                            break  # 等待完整帧
                        else:
                            unknown = buffer.pop(0)
                            self.root.after(
                                0, self.log, f"[未知字节]  {unknown:02X}", "warn"
                            )

                if len(buffer) > 256:
                    buffer = buffer[-64:]

                time.sleep(0.005)
            except Exception as exc:
                if not self.stop_event.is_set():
                    self.root.after(0, self.log, f"读取异常：{exc}", "warn")
                break

    # -------------------------------------------------------------------------
    # 主线程回调
    # -------------------------------------------------------------------------

    def _on_port_lost(self):
        self.serial_status_var.set("串口：连接丢失")
        self.manual_connect_btn.configure(state="normal")
        self.manual_disconnect_btn.configure(state="disabled")
        self.log("串口连接丢失", "warn")

    def _on_laser_on(self, raw: bytes):
        self.cmd_count += 1
        self.state_canvas.configure(bg=COLOR_ON)
        self.state_canvas.itemconfigure(self.state_text_id, text="激光 ON")
        hex_str = " ".join(f"{b:02X}" for b in raw)
        self.log(f"[开启激光]  {hex_str}", "on")
        self.count_var.set(f"收到指令总数：{self.cmd_count}")

    def _on_laser_off(self, raw: bytes):
        self.cmd_count += 1
        self.state_canvas.configure(bg=COLOR_OFF)
        self.state_canvas.itemconfigure(self.state_text_id, text="激光 OFF")
        hex_str = " ".join(f"{b:02X}" for b in raw)
        self.log(f"[关闭激光]  {hex_str}", "off")
        self.count_var.set(f"收到指令总数：{self.cmd_count}")

    # -------------------------------------------------------------------------
    # 日志
    # -------------------------------------------------------------------------

    def log(self, message, tag=None):
        timestamp = time.strftime("%H:%M:%S")
        line = f"[{timestamp}] {message}\n"
        self.log_text.insert(tk.END, line, tag or "")
        self.log_text.see(tk.END)

    def clear_log(self):
        self.log_text.delete("1.0", tk.END)

    def on_close(self):
        self.destroy_vports()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = LaserMonitorMacGUI(root)
    root.mainloop()
