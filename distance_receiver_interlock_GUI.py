import json
import socket
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import serial
import serial.tools.list_ports


DEFAULT_LISTEN_HOST = "0.0.0.0"
DEFAULT_TCP_PORT = 5005
LASER_BAUD_DEFAULT = 115200

LASER_ON_CMD = bytes([0xAA, 0x00, 0x11, 0xCC, 0x33, 0xC3, 0x3C])
LASER_OFF_CMD = bytes([0xAA, 0x00, 0x10, 0xCC, 0x33, 0xC3, 0x3C])


class DistanceReceiverInterlockGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("距离数据接收端（激光联锁控制）")
        self.root.geometry("780x700")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.server_socket = None
        self.client_socket = None
        self.listener_thread = None
        self.stop_event = threading.Event()
        self.socket_lock = threading.Lock()
        self.listening = False
        self.message_count = 0

        self.laser_ser = None
        self.serial_lock = threading.Lock()
        self.last_laser_state = None

        self.interlock_running = False

        self.create_widgets()
        self.refresh_ports()

    def create_widgets(self):
        # --- 网络监听 ---
        listen_frame = ttk.LabelFrame(self.root, text="网络监听设置")
        listen_frame.pack(fill="x", padx=10, pady=8)
        listen_frame.columnconfigure(1, weight=1)

        ttk.Label(listen_frame, text="监听地址").grid(row=0, column=0, padx=5, pady=8)
        self.listen_host_var = tk.StringVar(value=DEFAULT_LISTEN_HOST)
        ttk.Entry(listen_frame, textvariable=self.listen_host_var, width=16).grid(
            row=0, column=1, sticky="ew", padx=5, pady=8
        )
        ttk.Label(listen_frame, text="端口").grid(row=0, column=2, padx=5, pady=8)
        self.listen_port_var = tk.StringVar(value=str(DEFAULT_TCP_PORT))
        ttk.Entry(listen_frame, textvariable=self.listen_port_var, width=8).grid(
            row=0, column=3, padx=5, pady=8
        )
        self.start_listen_button = ttk.Button(
            listen_frame, text="启动监听", command=self.start_listening
        )
        self.start_listen_button.grid(row=0, column=4, padx=5, pady=8)
        self.stop_listen_button = ttk.Button(
            listen_frame, text="停止监听", command=self.stop_listening, state="disabled"
        )
        self.stop_listen_button.grid(row=0, column=5, padx=5, pady=8)

        # --- 激光器串口 ---
        laser_frame = ttk.LabelFrame(self.root, text="激光器串口设置")
        laser_frame.pack(fill="x", padx=10, pady=5)
        laser_frame.columnconfigure(1, weight=1)

        ttk.Label(laser_frame, text="串口").grid(row=0, column=0, padx=5, pady=8)
        self.laser_port_combo = ttk.Combobox(laser_frame, width=12)
        self.laser_port_combo.grid(row=0, column=1, sticky="ew", padx=5, pady=8)

        ttk.Label(laser_frame, text="波特率").grid(row=0, column=2, padx=5, pady=8)
        self.laser_baud_var = tk.StringVar(value=str(LASER_BAUD_DEFAULT))
        ttk.Entry(laser_frame, textvariable=self.laser_baud_var, width=10).grid(
            row=0, column=3, padx=5, pady=8
        )
        ttk.Button(laser_frame, text="连接", command=self.connect_laser_serial).grid(
            row=0, column=4, padx=5, pady=8
        )
        ttk.Button(laser_frame, text="断开", command=self.disconnect_laser_serial).grid(
            row=0, column=5, padx=5, pady=8
        )
        ttk.Button(laser_frame, text="刷新", command=self.refresh_ports).grid(
            row=0, column=6, padx=5, pady=8
        )
        self.laser_serial_status_var = tk.StringVar(value="激光器串口：未连接")
        ttk.Label(laser_frame, textvariable=self.laser_serial_status_var).grid(
            row=1, column=0, columnspan=7, sticky="w", padx=8, pady=4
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
        self.start_interlock_button = ttk.Button(
            range_frame, text="启动联锁", command=self.start_interlock
        )
        self.start_interlock_button.grid(row=0, column=4, padx=8, pady=8)
        self.stop_interlock_button = ttk.Button(
            range_frame, text="停止联锁", command=self.stop_interlock, state="disabled"
        )
        self.stop_interlock_button.grid(row=0, column=5, padx=8, pady=8)

        # --- 手动控制（联锁停止时可用）---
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

        # --- 状态显示 ---
        status_frame = ttk.LabelFrame(self.root, text="状态")
        status_frame.pack(fill="x", padx=10, pady=5)
        status_frame.columnconfigure(0, weight=1)

        self.listen_status_var = tk.StringVar(value="监听状态：未启动")
        ttk.Label(status_frame, textvariable=self.listen_status_var).grid(
            row=0, column=0, sticky="w", padx=8, pady=4
        )
        self.client_status_var = tk.StringVar(value="发送端：未连接")
        ttk.Label(status_frame, textvariable=self.client_status_var).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        self.distance_var = tk.StringVar(value="最新平均距离：-- mm")
        ttk.Label(status_frame, textvariable=self.distance_var, font=("", 14, "bold")).grid(
            row=2, column=0, sticky="w", padx=8, pady=6
        )
        self.interlock_status_var = tk.StringVar(value="联锁状态：已停止")
        ttk.Label(status_frame, textvariable=self.interlock_status_var).grid(
            row=3, column=0, sticky="w", padx=8, pady=4
        )
        self.laser_state_var = tk.StringVar(value="激光器状态：未知")
        ttk.Label(status_frame, textvariable=self.laser_state_var).grid(
            row=4, column=0, sticky="w", padx=8, pady=4
        )
        self.count_var = tk.StringVar(value="接收数量：0")
        ttk.Label(status_frame, textvariable=self.count_var).grid(
            row=5, column=0, sticky="w", padx=8, pady=4
        )

        # --- 日志 ---
        log_frame = ttk.LabelFrame(self.root, text="日志")
        log_frame.pack(fill="both", expand=True, padx=10, pady=8)
        self.log_text = tk.Text(log_frame, height=12)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scrollbar.set)

    # -------------------------------------------------------------------------
    # 串口管理
    # -------------------------------------------------------------------------

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.laser_port_combo["values"] = ports
        if ports and not self.laser_port_combo.get():
            self.laser_port_combo.current(0)

    def connect_laser_serial(self):
        port = self.laser_port_combo.get().strip()
        if not port:
            messagebox.showwarning("提示", "请选择激光器串口。")
            return
        try:
            baudrate = int(self.laser_baud_var.get())
            self.close_laser_serial()
            self.laser_ser = serial.Serial(port, baudrate, timeout=0.2)
            self.laser_serial_status_var.set(f"激光器串口：已连接 {port} @ {baudrate}")
            self.log(f"激光器串口已连接：{port} @ {baudrate}")
        except Exception as exc:
            self.laser_ser = None
            self.laser_serial_status_var.set("激光器串口：未连接")
            messagebox.showerror("串口错误", str(exc))

    def disconnect_laser_serial(self):
        self.close_laser_serial()
        self.laser_serial_status_var.set("激光器串口：未连接")

    def close_laser_serial(self):
        if self.laser_ser and self.laser_ser.is_open:
            try:
                self.laser_ser.close()
                self.log("激光器串口已断开")
            except Exception as exc:
                self.log(f"激光器串口关闭失败：{exc}")
        self.laser_ser = None

    # -------------------------------------------------------------------------
    # 联锁控制
    # -------------------------------------------------------------------------

    def start_interlock(self):
        if self.interlock_running:
            return
        if not self.laser_ser or not self.laser_ser.is_open:
            messagebox.showwarning("提示", "请先连接激光器串口。")
            return
        try:
            self.get_distance_range()
        except ValueError as exc:
            messagebox.showerror("距离范围无效", str(exc))
            return

        self.interlock_running = True
        self.last_laser_state = None
        self.start_interlock_button.configure(state="disabled")
        self.stop_interlock_button.configure(state="normal")
        self.manual_on_button.configure(state="disabled")
        self.manual_off_button.configure(state="disabled")
        self.interlock_status_var.set("联锁状态：运行中，等待距离数据")
        self.log("联锁已启动")

    def stop_interlock(self):
        if not self.interlock_running:
            return
        self.interlock_running = False
        self.send_laser_command(False, force=True, reason="联锁停止，强制关闭激光")
        self.start_interlock_button.configure(state="normal")
        self.stop_interlock_button.configure(state="disabled")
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
    # 激光器指令发送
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
    # 网络监听（与 distance_receiver_GUI.py 相同）
    # -------------------------------------------------------------------------

    def start_listening(self):
        if self.listening:
            return
        host = self.listen_host_var.get().strip() or DEFAULT_LISTEN_HOST
        try:
            port = int(self.listen_port_var.get())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("端口错误", "端口必须是 1 到 65535 之间的整数。")
            return

        self.stop_event.clear()
        self.listening = True
        self.start_listen_button.configure(state="disabled")
        self.stop_listen_button.configure(state="normal")
        self.listen_status_var.set(f"监听状态：正在启动 {host}:{port}")
        self.listener_thread = threading.Thread(
            target=self.listen_loop, args=(host, port), daemon=True
        )
        self.listener_thread.start()

    def listen_loop(self, host, port):
        server = None
        try:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((host, port))
            server.listen(1)
            server.settimeout(0.5)
            with self.socket_lock:
                self.server_socket = server
            self.root.after(0, self.on_listening_started, host, port)

            while not self.stop_event.is_set():
                try:
                    client, address = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                self.handle_client(client, address)

        except Exception as exc:
            if not self.stop_event.is_set():
                self.root.after(0, self.on_listening_error, str(exc))
        finally:
            with self.socket_lock:
                if self.server_socket is server:
                    self.server_socket = None
            if server is not None:
                try:
                    server.close()
                except OSError:
                    pass
            self.root.after(0, self.on_listening_stopped)

    def handle_client(self, client, address):
        with self.socket_lock:
            self.client_socket = client
        client.settimeout(0.5)
        self.root.after(0, self.on_client_connected, address)

        buffer = bytearray()
        try:
            while not self.stop_event.is_set():
                try:
                    data = client.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    break
                buffer.extend(data)
                while b"\n" in buffer:
                    raw_line, _, rest = buffer.partition(b"\n")
                    buffer = bytearray(rest)
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line:
                        self.process_line(line, address)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.root.after(0, self.log, f"接收错误：{exc}")
        finally:
            with self.socket_lock:
                if self.client_socket is client:
                    self.client_socket = None
            try:
                client.close()
            except OSError:
                pass
            self.root.after(0, self.on_client_disconnected, address)

    def process_line(self, line, address):
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            self.root.after(0, self.log, f"收到无效 JSON：{exc}")
            return

        if message.get("type") != "distance_average":
            self.root.after(0, self.log, f"收到未知消息类型：{message.get('type')}")
            return

        try:
            distance = float(message["average_distance_mm"])
        except (KeyError, TypeError, ValueError):
            self.root.after(0, self.log, "收到的距离字段无效")
            return

        sequence = message.get("sequence", "--")
        send_timestamp = message.get("timestamp")
        self.root.after(0, self.update_distance, distance, sequence, send_timestamp, address)

    def on_listening_started(self, host, port):
        self.listen_status_var.set(f"监听状态：已启动 {host}:{port}")
        self.log(f"已启动监听：{host}:{port}")

    def on_listening_error(self, message):
        self.listen_status_var.set(f"监听状态：错误 - {message}")
        self.log(f"监听错误：{message}")

    def on_listening_stopped(self):
        self.listening = False
        self.start_listen_button.configure(state="normal")
        self.stop_listen_button.configure(state="disabled")
        if self.stop_event.is_set():
            self.listen_status_var.set("监听状态：未启动")
            self.client_status_var.set("发送端：未连接")

    def on_client_connected(self, address):
        host, port = address
        self.client_status_var.set(f"发送端：已连接 {host}:{port}")
        self.log(f"发送端已连接：{host}:{port}")

    def on_client_disconnected(self, address):
        host, port = address
        self.client_status_var.set("发送端：未连接，继续等待连接")
        self.log(f"发送端已断开：{host}:{port}")

    def update_distance(self, distance, sequence, send_timestamp, address):
        self.message_count += 1
        receive_time = time.strftime("%Y-%m-%d %H:%M:%S")
        self.distance_var.set(f"最新平均距离：{distance:.3f} mm")
        self.count_var.set(f"接收数量：{self.message_count}")

        delay_info = ""
        if isinstance(send_timestamp, (int, float)):
            delay_ms = max(0.0, (time.time() - float(send_timestamp)) * 1000)
            delay_info = f"  延迟 {delay_ms:.1f} ms"

        self.log(f"#{sequence} {address[0]} -> {distance:.3f} mm  {receive_time}{delay_info}")

        if not self.interlock_running:
            return

        try:
            min_d, max_d = self.get_distance_range()
        except ValueError as exc:
            self.interlock_status_var.set("联锁状态：距离范围无效，强制关闭激光")
            self.send_laser_command(False, force=True, reason=f"距离范围无效：{exc}")
            return

        if min_d <= distance <= max_d:
            self.interlock_status_var.set(
                f"联锁状态：距离在范围内（{min_d:g}~{max_d:g} mm），激光打开"
            )
            self.send_laser_command(True, force=False, reason="距离在范围内")
        else:
            self.interlock_status_var.set(
                f"联锁状态：距离超出范围（{min_d:g}~{max_d:g} mm），激光关闭"
            )
            self.send_laser_command(False, force=False, reason="距离超出范围")

    def stop_listening(self):
        self.stop_event.set()
        server = None
        client = None
        with self.socket_lock:
            server = self.server_socket
            client = self.client_socket
            self.server_socket = None
            self.client_socket = None

        for sock in (client, server):
            if sock is None:
                continue
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        self.listen_status_var.set("监听状态：未启动")
        self.client_status_var.set("发送端：未连接")
        self.log("监听已停止")

    def log(self, message):
        timestamp = time.strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {message}\n")
        self.log_text.see(tk.END)

    def on_close(self):
        if self.interlock_running:
            self.stop_interlock()
        self.stop_listening()
        if self.listener_thread and self.listener_thread.is_alive():
            self.listener_thread.join(timeout=1.0)
        self.close_laser_serial()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = DistanceReceiverInterlockGUI(root)
    root.mainloop()
