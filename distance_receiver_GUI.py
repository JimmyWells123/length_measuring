import json
import socket
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk


DEFAULT_LISTEN_HOST = "0.0.0.0"
DEFAULT_TCP_PORT = 5005


class DistanceReceiverGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("距离数据接收端")
        self.root.geometry("720x520")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.server_socket = None
        self.client_socket = None
        self.listener_thread = None
        self.stop_event = threading.Event()
        self.socket_lock = threading.Lock()
        self.listening = False
        self.message_count = 0

        self.create_widgets()

    def create_widgets(self):
        listen_frame = ttk.LabelFrame(self.root, text="监听设置")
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

        self.start_button = ttk.Button(listen_frame, text="启动监听", command=self.start_listening)
        self.start_button.grid(row=0, column=4, padx=5, pady=8)

        self.stop_button = ttk.Button(
            listen_frame, text="停止监听", command=self.stop_listening, state="disabled"
        )
        self.stop_button.grid(row=0, column=5, padx=5, pady=8)

        status_frame = ttk.LabelFrame(self.root, text="接收状态")
        status_frame.pack(fill="x", padx=10, pady=5)
        status_frame.columnconfigure(0, weight=1)

        self.listen_status_var = tk.StringVar(value="监听状态：未启动")
        ttk.Label(status_frame, textvariable=self.listen_status_var).grid(
            row=0, column=0, sticky="w", padx=8, pady=6
        )

        self.client_status_var = tk.StringVar(value="发送端：未连接")
        ttk.Label(status_frame, textvariable=self.client_status_var).grid(
            row=1, column=0, sticky="w", padx=8, pady=6
        )

        self.distance_var = tk.StringVar(value="最新平均距离：-- mm")
        ttk.Label(status_frame, textvariable=self.distance_var, font=("", 16, "bold")).grid(
            row=2, column=0, sticky="w", padx=8, pady=8
        )

        self.time_var = tk.StringVar(value="接收时间：--")
        ttk.Label(status_frame, textvariable=self.time_var).grid(
            row=3, column=0, sticky="w", padx=8, pady=6
        )

        self.count_var = tk.StringVar(value="接收数量：0")
        ttk.Label(status_frame, textvariable=self.count_var).grid(
            row=4, column=0, sticky="w", padx=8, pady=6
        )

        log_frame = ttk.LabelFrame(self.root, text="日志")
        log_frame.pack(fill="both", expand=True, padx=10, pady=8)

        self.log_text = tk.Text(log_frame, height=16)
        self.log_text.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scrollbar.set)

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
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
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
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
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
        self.time_var.set(f"接收时间：{receive_time}")
        self.count_var.set(f"接收数量：{self.message_count}")
        self.log(f"#{sequence} {address[0]} -> 平均距离 {distance:.3f} mm")

        if isinstance(send_timestamp, (int, float)):
            delay_ms = max(0.0, (time.time() - float(send_timestamp)) * 1000)
            self.time_var.set(f"接收时间：{receive_time}，估算延迟：{delay_ms:.1f} ms")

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
        self.stop_listening()
        if self.listener_thread and self.listener_thread.is_alive():
            self.listener_thread.join(timeout=1.0)
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = DistanceReceiverGUI(root)
    root.mainloop()
