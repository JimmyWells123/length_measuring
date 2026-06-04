import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import serial
import serial.tools.list_ports


FRAME_HEADER = 0xAA
FRAME_LENGTH = 195
DISTANCE_BAUDRATE = 230400
LASER_BAUD_DEFAULT = 115200
DISTANCE_TIMEOUT_SECONDS = 1.0

LASER_ON_CMD = bytes([0xAA, 0x00, 0x11, 0xCC, 0x33, 0xC3, 0x3C])
LASER_OFF_CMD = bytes([0xAA, 0x00, 0x10, 0xCC, 0x33, 0xC3, 0x3C])


def parse_distance_frame(data):
    if len(data) < FRAME_LENGTH or data[0] != FRAME_HEADER:
        return None
    measurements = []
    for i in range(10, FRAME_LENGTH, 15):
        if i + 15 < len(data):
            distance = (data[i + 1] << 8) | data[i]
            measurements.append(distance)
    return measurements if measurements else None


class DistanceLaserInterlockGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("距离-激光联锁控制")
        self.root.geometry("780x620")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.distance_ser = None
        self.laser_ser = None
        self.serial_lock = threading.Lock()

        self.reader_thread = None
        self.stop_event = threading.Event()

        self.interlock_running = False
        self.last_laser_state = None
        self.last_frame_time = None
        self.timeout_job = None

        self.create_widgets()
        self.refresh_ports()
        self.schedule_timeout_check()

    def create_widgets(self):
        # --- 串口设置 ---
        serial_frame = ttk.LabelFrame(self.root, text="串口设置")
        serial_frame.pack(fill="x", padx=10, pady=8)
        serial_frame.columnconfigure(1, weight=1)
        serial_frame.columnconfigure(5, weight=1)

        ttk.Label(serial_frame, text="距离串口").grid(row=0, column=0, padx=5, pady=5)
        self.distance_port_combo = ttk.Combobox(serial_frame, width=12)
        self.distance_port_combo.grid(row=0, column=1, sticky="ew", padx=5, pady=5)
        ttk.Label(serial_frame, text="波特率").grid(row=0, column=2, padx=5, pady=5)
        self.distance_baud_var = tk.StringVar(value=str(DISTANCE_BAUDRATE))
        ttk.Entry(serial_frame, textvariable=self.distance_baud_var, width=10).grid(
            row=0, column=3, padx=5, pady=5
        )
        ttk.Button(serial_frame, text="连接", command=self.connect_distance).grid(
            row=0, column=4, padx=5, pady=5
        )

        ttk.Label(serial_frame, text="激光器串口").grid(row=1, column=0, padx=5, pady=5)
        self.laser_port_combo = ttk.Combobox(serial_frame, width=12)
        self.laser_port_combo.grid(row=1, column=1, sticky="ew", padx=5, pady=5)
        ttk.Label(serial_frame, text="波特率").grid(row=1, column=2, padx=5, pady=5)
        self.laser_baud_var = tk.StringVar(value=str(LASER_BAUD_DEFAULT))
        ttk.Entry(serial_frame, textvariable=self.laser_baud_var, width=10).grid(
            row=1, column=3, padx=5, pady=5
        )
        ttk.Button(serial_frame, text="连接", command=self.connect_laser).grid(
            row=1, column=4, padx=5, pady=5
        )

        ttk.Button(serial_frame, text="刷新", command=self.refresh_ports).grid(
            row=0, column=5, rowspan=2, sticky="ew", padx=5, pady=5
        )
        ttk.Button(serial_frame, text="断开全部", command=self.disconnect_all).grid(
            row=0, column=6, rowspan=2, sticky="ew", padx=5, pady=5
        )

        # --- 联锁控制 ---
        range_frame = ttk.LabelFrame(self.root, text="联锁控制")
        range_frame.pack(fill="x", padx=10, pady=5)

        ttk.Label(range_frame, text="最小距离 mm").grid(row=0, column=0, padx=5, pady=8)
        self.min_distance_var = tk.StringVar(value="100")
        ttk.Entry(range_frame, textvariable=self.min_distance_var, width=12).grid(
            row=0, column=1, padx=5, pady=8
        )
        ttk.Label(range_frame, text="最大距离 mm").grid(row=0, column=2, padx=5, pady=8)
        self.max_distance_var = tk.StringVar(value="1000")
        ttk.Entry(range_frame, textvariable=self.max_distance_var, width=12).grid(
            row=0, column=3, padx=5, pady=8
        )
        self.start_button = ttk.Button(range_frame, text="启动联锁", command=self.start_interlock)
        self.start_button.grid(row=0, column=4, padx=8, pady=8)
        self.stop_button = ttk.Button(
            range_frame, text="停止联锁", command=self.stop_interlock, state="disabled"
        )
        self.stop_button.grid(row=0, column=5, padx=8, pady=8)

        # --- 手动控制 ---
        manual_frame = ttk.LabelFrame(self.root, text="手动控制（联锁停止时可用）")
        manual_frame.pack(fill="x", padx=10, pady=5)

        self.manual_on_button = ttk.Button(
            manual_frame, text="手动打开激光", command=self.manual_laser_on
        )
        self.manual_on_button.grid(row=0, column=0, padx=12, pady=8)

        self.manual_off_button = ttk.Button(
            manual_frame, text="手动关闭激光", command=self.manual_laser_off
        )
        self.manual_off_button.grid(row=0, column=1, padx=12, pady=8)

        # --- 状态 ---
        status_frame = ttk.LabelFrame(self.root, text="状态")
        status_frame.pack(fill="x", padx=10, pady=5)
        status_frame.columnconfigure(0, weight=1)

        self.distance_status_var = tk.StringVar(value="平均距离：-- mm")
        ttk.Label(status_frame, textvariable=self.distance_status_var, font=("", 13, "bold")).grid(
            row=0, column=0, sticky="w", padx=8, pady=6
        )
        self.interlock_status_var = tk.StringVar(value="联锁状态：已停止")
        ttk.Label(status_frame, textvariable=self.interlock_status_var).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        self.laser_state_var = tk.StringVar(value="激光器状态：未知")
        ttk.Label(status_frame, textvariable=self.laser_state_var).grid(
            row=2, column=0, sticky="w", padx=8, pady=4
        )
        self.connection_status_var = tk.StringVar(value="距离串口：未连接 | 激光器串口：未连接")
        ttk.Label(status_frame, textvariable=self.connection_status_var).grid(
            row=3, column=0, sticky="w", padx=8, pady=4
        )

        # --- 日志 ---
        log_frame = ttk.LabelFrame(self.root, text="日志")
        log_frame.pack(fill="both", expand=True, padx=10, pady=8)
        self.log_text = tk.Text(log_frame, height=16)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scrollbar.set)

    # -------------------------------------------------------------------------
    # 串口管理
    # -------------------------------------------------------------------------

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.distance_port_combo["values"] = ports
        self.laser_port_combo["values"] = ports
        if ports:
            if not self.distance_port_combo.get():
                self.distance_port_combo.current(0)
            if not self.laser_port_combo.get():
                self.laser_port_combo.current(0)

    def connect_distance(self):
        port = self.distance_port_combo.get().strip()
        if not port:
            messagebox.showwarning("提示", "请选择距离串口。")
            return
        try:
            baudrate = int(self.distance_baud_var.get())
            self.close_distance()
            self.distance_ser = serial.Serial(port, baudrate, timeout=0.1)
            self.log(f"距离串口已连接：{port} @ {baudrate}")
            self.update_connection_status()
        except Exception as exc:
            self.distance_ser = None
            messagebox.showerror("距离串口错误", str(exc))
            self.update_connection_status()

    def connect_laser(self):
        port = self.laser_port_combo.get().strip()
        if not port:
            messagebox.showwarning("提示", "请选择激光器串口。")
            return
        try:
            baudrate = int(self.laser_baud_var.get())
            self.close_laser()
            self.laser_ser = serial.Serial(port, baudrate, timeout=0.2)
            self.log(f"激光器串口已连接：{port} @ {baudrate}")
            self.update_connection_status()
        except Exception as exc:
            self.laser_ser = None
            messagebox.showerror("激光器串口错误", str(exc))
            self.update_connection_status()

    def close_distance(self):
        if self.distance_ser and self.distance_ser.is_open:
            try:
                self.distance_ser.close()
                self.log("距离串口已断开")
            except Exception as exc:
                self.log(f"距离串口关闭失败：{exc}")
        self.distance_ser = None

    def close_laser(self):
        if self.laser_ser and self.laser_ser.is_open:
            try:
                self.laser_ser.close()
                self.log("激光器串口已断开")
            except Exception as exc:
                self.log(f"激光器串口关闭失败：{exc}")
        self.laser_ser = None

    def disconnect_all(self):
        self.stop_interlock()
        self.close_distance()
        self.close_laser()
        self.update_connection_status()

    def update_connection_status(self):
        d = "已连接" if self.distance_ser and self.distance_ser.is_open else "未连接"
        l = "已连接" if self.laser_ser and self.laser_ser.is_open else "未连接"
        self.connection_status_var.set(f"距离串口：{d} | 激光器串口：{l}")

    # -------------------------------------------------------------------------
    # 联锁控制
    # -------------------------------------------------------------------------

    def start_interlock(self):
        if self.interlock_running:
            return
        if not self.distance_ser or not self.distance_ser.is_open:
            messagebox.showwarning("提示", "请先连接距离串口。")
            return
        if not self.laser_ser or not self.laser_ser.is_open:
            messagebox.showwarning("提示", "请先连接激光器串口。")
            return
        try:
            min_d, max_d = self.get_distance_range()
        except ValueError as exc:
            messagebox.showerror("距离范围无效", str(exc))
            return

        self.interlock_running = True
        self.last_laser_state = None
        self.last_frame_time = time.monotonic()
        self.stop_event.clear()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.manual_on_button.configure(state="disabled")
        self.manual_off_button.configure(state="disabled")
        self.interlock_status_var.set("联锁状态：等待距离帧")
        self.log(f"联锁已启动：{min_d:g} mm ~ {max_d:g} mm")

        self.reader_thread = threading.Thread(target=self.distance_reader_loop, daemon=True)
        self.reader_thread.start()

    def stop_interlock(self):
        if not self.interlock_running:
            return
        self.interlock_running = False
        self.stop_event.set()
        self.send_laser_command(False, force=True, reason="联锁停止，强制关闭激光")
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.manual_on_button.configure(state="normal")
        self.manual_off_button.configure(state="normal")
        self.interlock_status_var.set("联锁状态：已停止")
        self.log("联锁已停止")

    def get_distance_range(self):
        min_d = float(self.min_distance_var.get())
        max_d = float(self.max_distance_var.get())
        if min_d > max_d:
            raise ValueError("最小值必须小于或等于最大值。")
        return min_d, max_d

    # -------------------------------------------------------------------------
    # 手动控制
    # -------------------------------------------------------------------------

    def manual_laser_on(self):
        if self.interlock_running:
            return
        self.send_laser_command(True, force=True, reason="手动打开")

    def manual_laser_off(self):
        if self.interlock_running:
            return
        self.send_laser_command(False, force=True, reason="手动关闭")

    # -------------------------------------------------------------------------
    # 激光器指令
    # -------------------------------------------------------------------------

    def send_laser_command(self, laser_on, force=False, reason=""):
        if not force and self.last_laser_state == laser_on:
            return

        cmd = LASER_ON_CMD if laser_on else LASER_OFF_CMD
        state_label = "打开" if laser_on else "关闭"

        if not self.laser_ser or not self.laser_ser.is_open:
            self.log(f"激光器串口未连接，命令跳过（{state_label}）")
            return

        try:
            with self.serial_lock:
                self.laser_ser.write(cmd)
            self.last_laser_state = laser_on
            cmd_hex = " ".join(f"{b:02x}" for b in cmd)
            msg = f"激光{state_label}"
            if reason:
                msg += f"：{reason}"
            msg += f"  [{cmd_hex}]"
            self.log(msg)
            self.laser_state_var.set(f"激光器状态：{'已打开' if laser_on else '已关闭'}")
        except Exception as exc:
            self.log(f"激光器命令失败（{state_label}）：{exc}")

    # -------------------------------------------------------------------------
    # 距离读取线程
    # -------------------------------------------------------------------------

    def distance_reader_loop(self):
        buffer = bytearray()
        while not self.stop_event.is_set():
            try:
                if not self.distance_ser or not self.distance_ser.is_open:
                    self.root.after(0, self.handle_reader_error, "距离串口已断开")
                    break

                waiting = self.distance_ser.in_waiting
                if waiting > 0:
                    buffer.extend(self.distance_ser.read(waiting))

                    while buffer and buffer[0] != FRAME_HEADER:
                        buffer.pop(0)

                    while len(buffer) >= FRAME_LENGTH:
                        frame = list(buffer[:FRAME_LENGTH])
                        buffer = buffer[FRAME_LENGTH:]
                        measurements = parse_distance_frame(frame)
                        if not measurements:
                            self.root.after(0, self.handle_invalid_frame)
                            continue
                        average = sum(measurements) / len(measurements)
                        self.root.after(0, self.handle_average_distance, average)

                if len(buffer) > 300:
                    buffer = buffer[-100:]

                time.sleep(0.01)
            except Exception as exc:
                self.root.after(0, self.handle_reader_error, str(exc))
                break

    def handle_average_distance(self, average):
        if not self.interlock_running:
            return

        self.last_frame_time = time.monotonic()
        self.distance_status_var.set(f"平均距离：{average:.2f} mm")

        try:
            min_d, max_d = self.get_distance_range()
        except ValueError as exc:
            self.interlock_status_var.set("联锁状态：距离范围无效，强制关闭激光")
            self.send_laser_command(False, force=True, reason=f"距离范围无效：{exc}")
            return

        if min_d <= average <= max_d:
            self.interlock_status_var.set(
                f"联锁状态：距离在范围内（{min_d:g}~{max_d:g} mm），激光打开"
            )
            self.send_laser_command(True, force=False, reason="距离在范围内")
        else:
            self.interlock_status_var.set(
                f"联锁状态：距离超出范围（{min_d:g}~{max_d:g} mm），激光关闭"
            )
            self.send_laser_command(False, force=False, reason="距离超出范围")

    def handle_invalid_frame(self):
        if not self.interlock_running:
            return
        self.interlock_status_var.set("联锁状态：无效距离帧，强制关闭激光")
        self.send_laser_command(False, force=True, reason="无效距离帧")

    def handle_reader_error(self, message):
        if not self.interlock_running:
            return
        self.log(f"距离读取错误：{message}")
        self.interlock_status_var.set("联锁状态：距离读取错误，强制关闭激光")
        self.send_laser_command(False, force=True, reason="距离读取错误")
        self.interlock_running = False
        self.stop_event.set()
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.manual_on_button.configure(state="normal")
        self.manual_off_button.configure(state="normal")

    # -------------------------------------------------------------------------
    # 距离超时检测
    # -------------------------------------------------------------------------

    def schedule_timeout_check(self):
        self.timeout_job = self.root.after(200, self.check_distance_timeout)

    def check_distance_timeout(self):
        if self.interlock_running and self.last_frame_time is not None:
            if time.monotonic() - self.last_frame_time > DISTANCE_TIMEOUT_SECONDS:
                self.interlock_status_var.set("联锁状态：距离超时，强制关闭激光")
                self.send_laser_command(False, force=True, reason="距离超时")
                self.last_frame_time = time.monotonic()
        self.schedule_timeout_check()

    # -------------------------------------------------------------------------
    # 日志 / 关闭
    # -------------------------------------------------------------------------

    def log(self, message):
        timestamp = time.strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {message}\n")
        self.log_text.see(tk.END)

    def on_close(self):
        if self.timeout_job is not None:
            self.root.after_cancel(self.timeout_job)
        self.disconnect_all()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = DistanceLaserInterlockGUI(root)
    root.mainloop()
