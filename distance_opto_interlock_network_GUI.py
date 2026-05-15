import json
import queue
import socket
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import serial
import serial.tools.list_ports


FRAME_HEADER = 0xAA
FRAME_LENGTH = 195
DISTANCE_BAUDRATE = 230400
OPTO_DEFAULT_BAUDRATE = 115200
DISTANCE_TIMEOUT_SECONDS = 1.0
DEFAULT_TCP_PORT = 5005

LASER_ON_COMMANDS = ("SET1ON", "SET3ON", "SET2OFF", "SET4OFF")
LASER_OFF_COMMANDS = ("SET1OFF", "SET3OFF", "SET2ON", "SET4ON")


def parse_distance_frame(data):
    if len(data) < FRAME_LENGTH or data[0] != FRAME_HEADER:
        return None

    measurements = []
    for i in range(10, FRAME_LENGTH, 15):
        if i + 15 < len(data):
            distance = (data[i + 1] << 8) | data[i]
            noise = (data[i + 3] << 8) | data[i + 2]
            peak = (
                (data[i + 7] << 24)
                | (data[i + 6] << 16)
                | (data[i + 5] << 8)
                | data[i + 4]
            )
            confidence = data[i + 8]
            intg = (
                (data[i + 12] << 24)
                | (data[i + 11] << 16)
                | (data[i + 10] << 8)
                | data[i + 9]
            )
            reftof = (data[i + 14] << 8) | data[i + 13]
            measurements.append((distance, noise, peak, confidence, intg, reftof))

    return measurements


class DistanceOptoInterlockNetworkGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("距离-光纤激光激光联锁（网络发送版）")
        self.root.geometry("840x680")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.distance_ser = None
        self.opto_ser = None
        self.reader_thread = None
        self.stop_event = threading.Event()
        self.serial_lock = threading.Lock()

        self.interlock_running = False
        self.last_laser_state = None
        self.last_frame_time = None
        self.timeout_job = None

        self.network_sock = None
        self.network_thread = None
        self.network_stop_event = threading.Event()
        self.network_queue = queue.Queue(maxsize=200)
        self.network_lock = threading.Lock()
        self.network_connected = False
        self.sequence = 0

        self.create_widgets()
        self.refresh_ports()
        self.schedule_timeout_check()

    def create_widgets(self):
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

        ttk.Label(serial_frame, text="光纤激光串口").grid(row=1, column=0, padx=5, pady=5)
        self.opto_port_combo = ttk.Combobox(serial_frame, width=12)
        self.opto_port_combo.grid(row=1, column=1, sticky="ew", padx=5, pady=5)

        ttk.Label(serial_frame, text="波特率").grid(row=1, column=2, padx=5, pady=5)
        self.opto_baud_var = tk.StringVar(value=str(OPTO_DEFAULT_BAUDRATE))
        ttk.Entry(serial_frame, textvariable=self.opto_baud_var, width=10).grid(
            row=1, column=3, padx=5, pady=5
        )

        ttk.Button(serial_frame, text="连接", command=self.connect_opto).grid(
            row=1, column=4, padx=5, pady=5
        )
        ttk.Button(serial_frame, text="刷新", command=self.refresh_ports).grid(
            row=0, column=5, rowspan=2, sticky="ew", padx=5, pady=5
        )
        ttk.Button(serial_frame, text="断开串口", command=self.disconnect_all_serial).grid(
            row=0, column=6, rowspan=2, sticky="ew", padx=5, pady=5
        )

        network_frame = ttk.LabelFrame(self.root, text="网络发送")
        network_frame.pack(fill="x", padx=10, pady=5)
        network_frame.columnconfigure(1, weight=1)

        ttk.Label(network_frame, text="接收端 IP").grid(row=0, column=0, padx=5, pady=8)
        self.target_host_var = tk.StringVar(value="127.0.0.1")
        ttk.Entry(network_frame, textvariable=self.target_host_var, width=18).grid(
            row=0, column=1, sticky="ew", padx=5, pady=8
        )

        ttk.Label(network_frame, text="端口").grid(row=0, column=2, padx=5, pady=8)
        self.target_port_var = tk.StringVar(value=str(DEFAULT_TCP_PORT))
        ttk.Entry(network_frame, textvariable=self.target_port_var, width=8).grid(
            row=0, column=3, padx=5, pady=8
        )

        self.network_connect_button = ttk.Button(
            network_frame, text="连接接收端", command=self.connect_network
        )
        self.network_connect_button.grid(row=0, column=4, padx=5, pady=8)

        self.network_disconnect_button = ttk.Button(
            network_frame, text="断开网络", command=self.disconnect_network, state="disabled"
        )
        self.network_disconnect_button.grid(row=0, column=5, padx=5, pady=8)

        self.network_status_var = tk.StringVar(value="网络：未连接")
        ttk.Label(network_frame, textvariable=self.network_status_var).grid(
            row=1, column=0, columnspan=6, sticky="w", padx=8, pady=4
        )

        range_frame = ttk.LabelFrame(self.root, text="距离范围")
        range_frame.pack(fill="x", padx=10, pady=5)

        ttk.Label(range_frame, text="最小值 mm").grid(row=0, column=0, padx=5, pady=8)
        self.min_distance_var = tk.StringVar(value="100")
        ttk.Entry(range_frame, textvariable=self.min_distance_var, width=12).grid(
            row=0, column=1, padx=5, pady=8
        )

        ttk.Label(range_frame, text="最大值 mm").grid(row=0, column=2, padx=5, pady=8)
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

        status_frame = ttk.LabelFrame(self.root, text="状态")
        status_frame.pack(fill="x", padx=10, pady=5)
        status_frame.columnconfigure(1, weight=1)

        self.distance_status_var = tk.StringVar(value="平均距离：-- mm")
        ttk.Label(status_frame, textvariable=self.distance_status_var).grid(
            row=0, column=0, sticky="w", padx=8, pady=6
        )

        self.judgement_status_var = tk.StringVar(value="联锁状态：已停止")
        ttk.Label(status_frame, textvariable=self.judgement_status_var).grid(
            row=1, column=0, sticky="w", padx=8, pady=6
        )

        self.connection_status_var = tk.StringVar(value="距离串口：未连接 | 光纤激光串口：未连接")
        ttk.Label(status_frame, textvariable=self.connection_status_var).grid(
            row=2, column=0, sticky="w", padx=8, pady=6
        )

        log_frame = ttk.LabelFrame(self.root, text="日志")
        log_frame.pack(fill="both", expand=True, padx=10, pady=8)

        self.log_text = tk.Text(log_frame, height=18)
        self.log_text.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scrollbar.set)

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.distance_port_combo["values"] = ports
        self.opto_port_combo["values"] = ports
        if ports:
            if not self.distance_port_combo.get():
                self.distance_port_combo.current(0)
            if not self.opto_port_combo.get():
                self.opto_port_combo.current(0)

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

    def connect_opto(self):
        port = self.opto_port_combo.get().strip()
        if not port:
            messagebox.showwarning("提示", "请选择光纤激光串口。")
            return

        try:
            baudrate = int(self.opto_baud_var.get())
            self.close_opto()
            self.opto_ser = serial.Serial(port, baudrate, timeout=0.2)
            self.log(f"光纤激光串口已连接：{port} @ {baudrate}")
            self.update_connection_status()
        except Exception as exc:
            self.opto_ser = None
            messagebox.showerror("光纤激光串口错误", str(exc))
            self.update_connection_status()

    def connect_network(self):
        if self.is_network_connected():
            return

        host = self.target_host_var.get().strip()
        if not host:
            messagebox.showwarning("提示", "请输入接收端 IP。")
            return

        try:
            port = int(self.target_port_var.get())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("端口错误", "端口必须是 1 到 65535 之间的整数。")
            return

        self.network_stop_event.clear()
        self.clear_network_queue()
        self.set_network_controls(connecting=True)
        self.set_network_status(f"网络：正在连接 {host}:{port} ...")
        self.network_thread = threading.Thread(
            target=self.network_sender_loop, args=(host, port), daemon=True
        )
        self.network_thread.start()

    def network_sender_loop(self, host, port):
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout=5.0)
            sock.settimeout(1.0)
            with self.network_lock:
                self.network_sock = sock
                self.network_connected = True

            self.root.after(0, self.on_network_connected, host, port)

            while not self.network_stop_event.is_set():
                try:
                    payload = self.network_queue.get(timeout=0.2)
                except queue.Empty:
                    continue

                line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
                sock.sendall(line.encode("utf-8"))

        except Exception as exc:
            if not self.network_stop_event.is_set():
                self.root.after(0, self.on_network_error, str(exc))
        finally:
            with self.network_lock:
                self.network_connected = False
                if self.network_sock is sock:
                    self.network_sock = None
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self.root.after(0, self.on_network_disconnected)

    def on_network_connected(self, host, port):
        self.network_connect_button.configure(state="disabled")
        self.network_disconnect_button.configure(state="normal")
        self.set_network_status(f"网络：已连接 {host}:{port}")
        self.log(f"网络已连接到接收端：{host}:{port}")

    def on_network_error(self, message):
        self.set_network_status(f"网络：错误 - {message}")
        self.log(f"网络发送错误：{message}（不影响本机联锁）")

    def on_network_disconnected(self):
        self.network_connect_button.configure(state="normal")
        self.network_disconnect_button.configure(state="disabled")
        if not self.is_network_connected():
            current = self.network_status_var.get()
            if current.startswith("网络：已连接") or current.startswith("网络：正在连接"):
                self.set_network_status("网络：未连接")

    def disconnect_network(self):
        self.network_stop_event.set()
        sock = None
        with self.network_lock:
            sock = self.network_sock
            self.network_sock = None
            self.network_connected = False
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self.set_network_status("网络：未连接")
        self.network_connect_button.configure(state="normal")
        self.network_disconnect_button.configure(state="disabled")
        self.log("网络已断开")

    def enqueue_distance_message(self, average_distance):
        if not self.is_network_connected():
            return

        self.sequence += 1
        payload = {
            "type": "distance_average",
            "sequence": self.sequence,
            "timestamp": time.time(),
            "average_distance_mm": round(float(average_distance), 3),
            "unit": "mm",
        }

        try:
            self.network_queue.put_nowait(payload)
        except queue.Full:
            try:
                self.network_queue.get_nowait()
                self.network_queue.put_nowait(payload)
            except queue.Empty:
                pass

    def is_network_connected(self):
        with self.network_lock:
            return self.network_connected

    def clear_network_queue(self):
        while True:
            try:
                self.network_queue.get_nowait()
            except queue.Empty:
                break

    def set_network_controls(self, connecting=False):
        self.network_connect_button.configure(state="disabled")
        self.network_disconnect_button.configure(state="normal" if connecting else "disabled")

    def set_network_status(self, text):
        self.network_status_var.set(text)

    def start_interlock(self):
        if self.interlock_running:
            return

        if not self.distance_ser or not self.distance_ser.is_open:
            messagebox.showwarning("提示", "请先连接距离串口。")
            return
        if not self.opto_ser or not self.opto_ser.is_open:
            messagebox.showwarning("提示", "请先连接光纤激光串口。")
            return

        try:
            min_distance, max_distance = self.get_distance_range()
        except ValueError as exc:
            messagebox.showerror("距离范围无效", str(exc))
            return

        self.log(f"联锁已启动：{min_distance:g} mm <= 平均距离 <= {max_distance:g} mm")
        self.stop_event.clear()
        self.interlock_running = True
        self.last_laser_state = None
        self.last_frame_time = time.monotonic()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.judgement_status_var.set("联锁状态：等待距离帧")

        self.reader_thread = threading.Thread(target=self.distance_reader_loop, daemon=True)
        self.reader_thread.start()

    def stop_interlock(self):
        if not self.interlock_running:
            return

        self.interlock_running = False
        self.stop_event.set()
        self.set_laser_state(False, force=True, reason="联锁停止")
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.judgement_status_var.set("联锁状态：已停止")
        self.log("联锁已停止")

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

                        average_distance = sum(item[0] for item in measurements) / len(measurements)
                        self.root.after(0, self.handle_average_distance, average_distance)

                if len(buffer) > 300:
                    buffer = buffer[-100:]

                time.sleep(0.01)
            except Exception as exc:
                self.root.after(0, self.handle_reader_error, str(exc))
                break

    def handle_average_distance(self, average_distance):
        if not self.interlock_running:
            return

        self.last_frame_time = time.monotonic()
        self.distance_status_var.set(f"平均距离：{average_distance:.2f} mm")
        self.enqueue_distance_message(average_distance)

        try:
            min_distance, max_distance = self.get_distance_range()
        except ValueError as exc:
            self.judgement_status_var.set("联锁状态：距离范围无效，强制关闭激光")
            self.set_laser_state(False, force=True, reason=f"距离范围无效：{exc}")
            return

        in_range = min_distance <= average_distance <= max_distance
        if in_range:
            self.judgement_status_var.set("联锁状态：距离在范围内，激光打开")
            self.set_laser_state(True, force=False, reason="距离在范围内")
        else:
            self.judgement_status_var.set("联锁状态：距离超出范围，激光关闭")
            self.set_laser_state(False, force=False, reason="距离超出范围")

    def handle_invalid_frame(self):
        if not self.interlock_running:
            return
        self.judgement_status_var.set("联锁状态：无效距离帧，强制关闭激光")
        self.set_laser_state(False, force=True, reason="无效距离帧")

    def handle_reader_error(self, message):
        if not self.interlock_running:
            return
        self.judgement_status_var.set("联锁状态：距离读取错误，强制关闭激光")
        self.log(f"距离读取错误：{message}")
        self.set_laser_state(False, force=True, reason="距离读取错误")
        self.stop_event.set()
        self.interlock_running = False
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")

    def schedule_timeout_check(self):
        self.timeout_job = self.root.after(200, self.check_distance_timeout)

    def check_distance_timeout(self):
        if self.interlock_running and self.last_frame_time is not None:
            elapsed = time.monotonic() - self.last_frame_time
            if elapsed > DISTANCE_TIMEOUT_SECONDS:
                self.judgement_status_var.set("联锁状态：距离超时，强制关闭激光")
                self.set_laser_state(False, force=True, reason="距离超时")
                self.last_frame_time = time.monotonic()

        self.schedule_timeout_check()

    def get_distance_range(self):
        min_distance = float(self.min_distance_var.get())
        max_distance = float(self.max_distance_var.get())
        if min_distance > max_distance:
            raise ValueError("最小值必须小于或等于最大值。")
        return min_distance, max_distance

    def set_laser_state(self, laser_on, force=False, reason=""):
        if not force and self.last_laser_state == laser_on:
            return

        commands = LASER_ON_COMMANDS if laser_on else LASER_OFF_COMMANDS
        state_label = "打开" if laser_on else "关闭"
        for cmd in commands:
            self.send_opto_command(cmd)
            time.sleep(0.02)

        self.last_laser_state = laser_on
        if reason:
            self.log(f"激光{state_label}：{reason}")
        else:
            self.log(f"激光{state_label}")

    def send_opto_command(self, cmd):
        if not self.opto_ser or not self.opto_ser.is_open:
            self.log(f"光纤激光串口未连接，命令跳过：{cmd}")
            return

        try:
            with self.serial_lock:
                self.opto_ser.write((cmd + "\r\n").encode("ascii"))
            self.log(">> " + cmd)
        except Exception as exc:
            self.log(f"光纤激光命令失败（{cmd}）：{exc}")

    def disconnect_all_serial(self):
        self.stop_interlock()
        self.close_distance()
        self.close_opto()
        self.update_connection_status()

    def close_distance(self):
        if self.distance_ser and self.distance_ser.is_open:
            try:
                self.distance_ser.close()
                self.log("距离串口已断开")
            except Exception as exc:
                self.log(f"距离串口关闭失败：{exc}")
        self.distance_ser = None

    def close_opto(self):
        if self.opto_ser and self.opto_ser.is_open:
            try:
                self.opto_ser.close()
                self.log("光纤激光串口已断开")
            except Exception as exc:
                self.log(f"光纤激光串口关闭失败：{exc}")
        self.opto_ser = None

    def update_connection_status(self):
        distance_status = "已连接" if self.distance_ser and self.distance_ser.is_open else "未连接"
        opto_status = "已连接" if self.opto_ser and self.opto_ser.is_open else "未连接"
        self.connection_status_var.set(f"距离串口：{distance_status} | 光纤激光串口：{opto_status}")

    def log(self, message):
        timestamp = time.strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {message}\n")
        self.log_text.see(tk.END)

    def on_close(self):
        if self.timeout_job is not None:
            self.root.after_cancel(self.timeout_job)
            self.timeout_job = None
        self.disconnect_network()
        if self.network_thread and self.network_thread.is_alive():
            self.network_thread.join(timeout=1.0)
        self.disconnect_all_serial()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = DistanceOptoInterlockNetworkGUI(root)
    root.mainloop()
