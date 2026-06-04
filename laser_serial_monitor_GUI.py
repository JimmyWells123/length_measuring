"""
虚拟激光器串口监视器
用途：配合 distance_laser_interlock_GUI.py 做离线测试。

使用方法：
  1. 安装 com0com，创建一对虚拟串口，例如 COM10 ↔ COM11
  2. distance_laser_interlock_GUI.py 的激光器串口选 COM10
  3. 本程序选 COM11，即可监视收到的指令
"""

import threading
import time
import tkinter as tk
from tkinter import ttk

import serial
import serial.tools.list_ports


LASER_ON_CMD = bytes([0xAA, 0x00, 0x11, 0xCC, 0x33, 0xC3, 0x3C])
LASER_OFF_CMD = bytes([0xAA, 0x00, 0x10, 0xCC, 0x33, 0xC3, 0x3C])
CMD_LEN = len(LASER_ON_CMD)  # 两条指令等长，均为 7 字节

# 颜色
COLOR_ON = "#00c853"   # 绿
COLOR_OFF = "#d50000"  # 红
COLOR_UNKNOWN = "#757575"  # 灰


class LaserSerialMonitorGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("激光器串口监视器（虚拟测试端）")
        self.root.geometry("620x560")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.ser = None
        self.reader_thread = None
        self.stop_event = threading.Event()
        self.cmd_count = 0

        self.create_widgets()
        self.refresh_ports()

    def create_widgets(self):
        # --- 串口设置 ---
        port_frame = ttk.LabelFrame(self.root, text="串口设置")
        port_frame.pack(fill="x", padx=10, pady=8)
        port_frame.columnconfigure(1, weight=1)

        ttk.Label(port_frame, text="串口").grid(row=0, column=0, padx=5, pady=8)
        self.port_combo = ttk.Combobox(port_frame, width=12)
        self.port_combo.grid(row=0, column=1, sticky="ew", padx=5, pady=8)

        ttk.Label(port_frame, text="波特率").grid(row=0, column=2, padx=5, pady=8)
        self.baud_var = tk.StringVar(value="115200")
        ttk.Entry(port_frame, textvariable=self.baud_var, width=10).grid(
            row=0, column=3, padx=5, pady=8
        )

        ttk.Button(port_frame, text="刷新", command=self.refresh_ports).grid(
            row=0, column=4, padx=5, pady=8
        )
        self.connect_button = ttk.Button(
            port_frame, text="开始监听", command=self.connect
        )
        self.connect_button.grid(row=0, column=5, padx=5, pady=8)
        self.disconnect_button = ttk.Button(
            port_frame, text="停止监听", command=self.disconnect, state="disabled"
        )
        self.disconnect_button.grid(row=0, column=6, padx=5, pady=8)

        self.port_status_var = tk.StringVar(value="串口状态：未连接")
        ttk.Label(port_frame, textvariable=self.port_status_var).grid(
            row=1, column=0, columnspan=7, sticky="w", padx=8, pady=4
        )

        # --- 激光器状态大显示 ---
        state_outer = ttk.LabelFrame(self.root, text="当前激光器状态")
        state_outer.pack(fill="x", padx=10, pady=5)

        self.state_canvas = tk.Canvas(state_outer, height=80, bg=COLOR_UNKNOWN,
                                      highlightthickness=0)
        self.state_canvas.pack(fill="x", padx=6, pady=6)

        self.state_text_id = self.state_canvas.create_text(
            0, 40, text="未知", fill="white",
            font=("Arial", 28, "bold"), anchor="w"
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

        self.log_text = tk.Text(log_frame, height=16, font=("Consolas", 10))
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scrollbar.set)

        # 给开/关指令行设置颜色标签
        self.log_text.tag_configure("on", foreground=COLOR_ON)
        self.log_text.tag_configure("off", foreground=COLOR_OFF)
        self.log_text.tag_configure("unknown", foreground="orange")

    def _on_canvas_resize(self, event):
        self.state_canvas.coords(self.state_text_id, event.width / 2, 40)
        self.state_canvas.itemconfigure(self.state_text_id, anchor="center")

    # -------------------------------------------------------------------------
    # 串口管理
    # -------------------------------------------------------------------------

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_combo["values"] = ports
        if ports and not self.port_combo.get():
            self.port_combo.current(0)

    def connect(self):
        port = self.port_combo.get().strip()
        if not port:
            return
        try:
            baudrate = int(self.baud_var.get())
            self.ser = serial.Serial(port, baudrate, timeout=0.1)
            self.port_status_var.set(f"串口状态：已连接 {port} @ {baudrate}")
            self.connect_button.configure(state="disabled")
            self.disconnect_button.configure(state="normal")
            self.log(f"开始监听 {port} @ {baudrate}", tag=None)
            self.stop_event.clear()
            self.reader_thread = threading.Thread(
                target=self.reader_loop, daemon=True
            )
            self.reader_thread.start()
        except Exception as exc:
            self.ser = None
            self.port_status_var.set(f"串口状态：连接失败 - {exc}")
            self.log(f"连接失败：{exc}", tag="unknown")

    def disconnect(self):
        self.stop_event.set()
        if self.ser and self.ser.is_open:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None
        self.port_status_var.set("串口状态：未连接")
        self.connect_button.configure(state="normal")
        self.disconnect_button.configure(state="disabled")
        self.log("监听已停止", tag=None)

    # -------------------------------------------------------------------------
    # 读取线程
    # -------------------------------------------------------------------------

    def reader_loop(self):
        buffer = bytearray()
        while not self.stop_event.is_set():
            try:
                if not self.ser or not self.ser.is_open:
                    self.root.after(0, self._on_port_lost)
                    break

                waiting = self.ser.in_waiting
                if waiting > 0:
                    buffer.extend(self.ser.read(waiting))

                    # 扫描缓冲区中的已知指令
                    while len(buffer) >= CMD_LEN:
                        chunk = bytes(buffer[:CMD_LEN])
                        if chunk == LASER_ON_CMD:
                            self.root.after(0, self._on_laser_on, chunk)
                            buffer = buffer[CMD_LEN:]
                        elif chunk == LASER_OFF_CMD:
                            self.root.after(0, self._on_laser_off, chunk)
                            buffer = buffer[CMD_LEN:]
                        elif buffer[0] == 0xAA:
                            # 以 0xAA 开头但还不足 CMD_LEN 字节，等待更多数据
                            break
                        else:
                            # 未知字节，记录并跳过
                            unknown_byte = buffer.pop(0)
                            self.root.after(
                                0, self._on_unknown_byte, bytes([unknown_byte])
                            )

                if len(buffer) > 256:
                    buffer = buffer[-64:]

                time.sleep(0.005)
            except Exception as exc:
                if not self.stop_event.is_set():
                    self.root.after(0, self.log, f"读取异常：{exc}", "unknown")
                break

    # -------------------------------------------------------------------------
    # 主线程回调
    # -------------------------------------------------------------------------

    def _on_port_lost(self):
        self.port_status_var.set("串口状态：连接丢失")
        self.connect_button.configure(state="normal")
        self.disconnect_button.configure(state="disabled")
        self.log("串口连接丢失", tag="unknown")

    def _on_laser_on(self, raw: bytes):
        self.cmd_count += 1
        self._set_state("激光 ON", COLOR_ON)
        hex_str = " ".join(f"{b:02X}" for b in raw)
        self.log(f"[开启激光]  {hex_str}", tag="on")
        self.count_var.set(f"收到指令总数：{self.cmd_count}")

    def _on_laser_off(self, raw: bytes):
        self.cmd_count += 1
        self._set_state("激光 OFF", COLOR_OFF)
        hex_str = " ".join(f"{b:02X}" for b in raw)
        self.log(f"[关闭激光]  {hex_str}", tag="off")
        self.count_var.set(f"收到指令总数：{self.cmd_count}")

    def _on_unknown_byte(self, raw: bytes):
        hex_str = " ".join(f"{b:02X}" for b in raw)
        self.log(f"[未知字节]  {hex_str}", tag="unknown")

    def _set_state(self, text, color):
        self.state_canvas.configure(bg=color)
        self.state_canvas.itemconfigure(self.state_text_id, text=text)

    # -------------------------------------------------------------------------
    # 日志
    # -------------------------------------------------------------------------

    def log(self, message, tag=None):
        timestamp = time.strftime("%H:%M:%S")
        line = f"[{timestamp}] {message}\n"
        if tag:
            self.log_text.insert(tk.END, line, tag)
        else:
            self.log_text.insert(tk.END, line)
        self.log_text.see(tk.END)

    def clear_log(self):
        self.log_text.delete("1.0", tk.END)

    # -------------------------------------------------------------------------
    # 关闭
    # -------------------------------------------------------------------------

    def on_close(self):
        self.disconnect()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = LaserSerialMonitorGUI(root)
    root.mainloop()
