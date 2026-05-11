import tkinter as tk
from tkinter import ttk, messagebox
import serial
import serial.tools.list_ports
import threading
import re

class OptoControlGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("STM32 光耦串口控制（状态联动版）")
        self.root.geometry("600x450")

        self.ser = None
        self.opto_state = [0, 0, 0, 0]  # 0=OFF, 1=ON
        self.status_labels = []

        self.create_widgets()
        self.refresh_ports()

    # ================= 串口 =================
    def refresh_ports(self):
        ports = serial.tools.list_ports.comports()
        self.combo_port["values"] = [p.device for p in ports]
        if ports:
            self.combo_port.current(0)

    def connect_serial(self):
        try:
            self.ser = serial.Serial(
                self.combo_port.get(),
                int(self.combo_baud.get()),
                timeout=0.5
            )
            self.log("串口已连接")
            self.send_cmd("STATUS")
        except Exception as e:
            messagebox.showerror("错误", str(e))

    def disconnect_serial(self):
        if self.ser and self.ser.is_open:
            self.ser.close()
            self.log("串口已断开")

    def send_cmd(self, cmd):
        if not self.ser or not self.ser.is_open:
            messagebox.showwarning("提示", "请先连接串口")
            return

        self.ser.write((cmd + "\r\n").encode())
        self.log(">> " + cmd)
        threading.Thread(target=self.read_response, daemon=True).start()

    def read_response(self):
        try:
            data = self.ser.readline().decode(errors="ignore").strip()
            if data:
                self.log("<< " + data)
                self.parse_status(data)
        except:
            pass

    # ================= 状态解析 =================
    def parse_status(self, text):
        """
        解析：
        Status: 1:ON, 2:OFF, 3:ON, 4:OFF
        """
        if not text.startswith("Status"):
            return

        matches = re.findall(r"(\d):(\w+)", text)
        for num, state in matches:
            idx = int(num) - 1
            self.opto_state[idx] = 1 if state == "ON" else 0
            self.update_status_led(idx)

    def update_status_led(self, idx):
        color = "green" if self.opto_state[idx] else "red"
        self.status_labels[idx].config(background=color)

    # ================= GUI =================
    def create_widgets(self):
        # 串口区
        frame_serial = ttk.LabelFrame(self.root, text="串口设置")
        frame_serial.pack(fill="x", padx=10, pady=5)

        ttk.Label(frame_serial, text="端口").grid(row=0, column=0)
        self.combo_port = ttk.Combobox(frame_serial, width=10)
        self.combo_port.grid(row=0, column=1)

        ttk.Label(frame_serial, text="波特率").grid(row=0, column=2)
        self.combo_baud = ttk.Combobox(
            frame_serial, values=["9600", "115200"], width=10
        )
        self.combo_baud.current(1)
        self.combo_baud.grid(row=0, column=3)

        ttk.Button(frame_serial, text="刷新", command=self.refresh_ports).grid(row=0, column=4)
        ttk.Button(frame_serial, text="连接", command=self.connect_serial).grid(row=0, column=5)
        ttk.Button(frame_serial, text="断开", command=self.disconnect_serial).grid(row=0, column=6)

        # 光耦控制
        frame_ctrl = ttk.LabelFrame(self.root, text="光耦控制")
        frame_ctrl.pack(fill="x", padx=10, pady=5)

        for i in range(4):
            ttk.Label(frame_ctrl, text=f"光耦 {i+1}").grid(row=i, column=0, pady=5)

            ttk.Button(
                frame_ctrl, text="ON",
                command=lambda n=i+1: self.send_cmd(f"SET{n}ON")
            ).grid(row=i, column=1, padx=5)

            ttk.Button(
                frame_ctrl, text="OFF",
                command=lambda n=i+1: self.send_cmd(f"SET{n}OFF")
            ).grid(row=i, column=2, padx=5)

            led = tk.Label(frame_ctrl, width=4, background="red")
            led.grid(row=i, column=3, padx=10)
            self.status_labels.append(led)

        ttk.Button(
            frame_ctrl, text="查询状态",
            command=lambda: self.send_cmd("STATUS")
        ).grid(row=4, column=0, columnspan=4, pady=10)

        # 日志
        frame_log = ttk.LabelFrame(self.root, text="串口日志")
        frame_log.pack(fill="both", expand=True, padx=10, pady=5)

        self.text_log = tk.Text(frame_log)
        self.text_log.pack(fill="both", expand=True)

    def log(self, msg):
        self.text_log.insert(tk.END, msg + "\n")
        self.text_log.see(tk.END)


if __name__ == "__main__":
    root = tk.Tk()
    app = OptoControlGUI(root)
    root.mainloop()
