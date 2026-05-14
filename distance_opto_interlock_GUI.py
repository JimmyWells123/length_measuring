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


class DistanceOptoInterlockGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Distance-Opto Laser Interlock")
        self.root.geometry("760x560")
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

        self.create_widgets()
        self.refresh_ports()
        self.schedule_timeout_check()

    def create_widgets(self):
        serial_frame = ttk.LabelFrame(self.root, text="Serial ports")
        serial_frame.pack(fill="x", padx=10, pady=8)
        serial_frame.columnconfigure(1, weight=1)
        serial_frame.columnconfigure(5, weight=1)

        ttk.Label(serial_frame, text="Distance port").grid(row=0, column=0, padx=5, pady=5)
        self.distance_port_combo = ttk.Combobox(serial_frame, width=12)
        self.distance_port_combo.grid(row=0, column=1, sticky="ew", padx=5, pady=5)

        ttk.Label(serial_frame, text="Baud").grid(row=0, column=2, padx=5, pady=5)
        self.distance_baud_var = tk.StringVar(value=str(DISTANCE_BAUDRATE))
        ttk.Entry(serial_frame, textvariable=self.distance_baud_var, width=10).grid(
            row=0, column=3, padx=5, pady=5
        )

        ttk.Button(serial_frame, text="Connect", command=self.connect_distance).grid(
            row=0, column=4, padx=5, pady=5
        )

        ttk.Label(serial_frame, text="Opto port").grid(row=1, column=0, padx=5, pady=5)
        self.opto_port_combo = ttk.Combobox(serial_frame, width=12)
        self.opto_port_combo.grid(row=1, column=1, sticky="ew", padx=5, pady=5)

        ttk.Label(serial_frame, text="Baud").grid(row=1, column=2, padx=5, pady=5)
        self.opto_baud_var = tk.StringVar(value=str(OPTO_DEFAULT_BAUDRATE))
        ttk.Entry(serial_frame, textvariable=self.opto_baud_var, width=10).grid(
            row=1, column=3, padx=5, pady=5
        )

        ttk.Button(serial_frame, text="Connect", command=self.connect_opto).grid(
            row=1, column=4, padx=5, pady=5
        )
        ttk.Button(serial_frame, text="Refresh", command=self.refresh_ports).grid(
            row=0, column=5, rowspan=2, sticky="ew", padx=5, pady=5
        )
        ttk.Button(serial_frame, text="Disconnect all", command=self.disconnect_all).grid(
            row=0, column=6, rowspan=2, sticky="ew", padx=5, pady=5
        )

        range_frame = ttk.LabelFrame(self.root, text="Distance range")
        range_frame.pack(fill="x", padx=10, pady=5)

        ttk.Label(range_frame, text="Min mm").grid(row=0, column=0, padx=5, pady=8)
        self.min_distance_var = tk.StringVar(value="100")
        ttk.Entry(range_frame, textvariable=self.min_distance_var, width=12).grid(
            row=0, column=1, padx=5, pady=8
        )

        ttk.Label(range_frame, text="Max mm").grid(row=0, column=2, padx=5, pady=8)
        self.max_distance_var = tk.StringVar(value="1000")
        ttk.Entry(range_frame, textvariable=self.max_distance_var, width=12).grid(
            row=0, column=3, padx=5, pady=8
        )

        self.start_button = ttk.Button(range_frame, text="Start interlock", command=self.start_interlock)
        self.start_button.grid(row=0, column=4, padx=8, pady=8)

        self.stop_button = ttk.Button(
            range_frame, text="Stop interlock", command=self.stop_interlock, state="disabled"
        )
        self.stop_button.grid(row=0, column=5, padx=8, pady=8)

        status_frame = ttk.LabelFrame(self.root, text="Status")
        status_frame.pack(fill="x", padx=10, pady=5)
        status_frame.columnconfigure(1, weight=1)

        self.distance_status_var = tk.StringVar(value="Average distance: -- mm")
        ttk.Label(status_frame, textvariable=self.distance_status_var).grid(
            row=0, column=0, sticky="w", padx=8, pady=6
        )

        self.judgement_status_var = tk.StringVar(value="State: stopped")
        ttk.Label(status_frame, textvariable=self.judgement_status_var).grid(
            row=1, column=0, sticky="w", padx=8, pady=6
        )

        self.connection_status_var = tk.StringVar(value="Distance: disconnected | Opto: disconnected")
        ttk.Label(status_frame, textvariable=self.connection_status_var).grid(
            row=2, column=0, sticky="w", padx=8, pady=6
        )

        log_frame = ttk.LabelFrame(self.root, text="Command log")
        log_frame.pack(fill="both", expand=True, padx=10, pady=8)

        self.log_text = tk.Text(log_frame, height=16)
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
            messagebox.showwarning("Warning", "Please select the distance serial port.")
            return

        try:
            baudrate = int(self.distance_baud_var.get())
            self.close_distance()
            self.distance_ser = serial.Serial(port, baudrate, timeout=0.1)
            self.log(f"Distance serial connected: {port} @ {baudrate}")
            self.update_connection_status()
        except Exception as exc:
            self.distance_ser = None
            messagebox.showerror("Distance serial error", str(exc))
            self.update_connection_status()

    def connect_opto(self):
        port = self.opto_port_combo.get().strip()
        if not port:
            messagebox.showwarning("Warning", "Please select the opto serial port.")
            return

        try:
            baudrate = int(self.opto_baud_var.get())
            self.close_opto()
            self.opto_ser = serial.Serial(port, baudrate, timeout=0.2)
            self.log(f"Opto serial connected: {port} @ {baudrate}")
            self.update_connection_status()
        except Exception as exc:
            self.opto_ser = None
            messagebox.showerror("Opto serial error", str(exc))
            self.update_connection_status()

    def start_interlock(self):
        if self.interlock_running:
            return

        if not self.distance_ser or not self.distance_ser.is_open:
            messagebox.showwarning("Warning", "Please connect the distance serial port first.")
            return
        if not self.opto_ser or not self.opto_ser.is_open:
            messagebox.showwarning("Warning", "Please connect the opto serial port first.")
            return

        try:
            min_distance, max_distance = self.get_distance_range()
        except ValueError as exc:
            messagebox.showerror("Invalid range", str(exc))
            return

        self.log(f"Interlock started: {min_distance:g} mm <= average <= {max_distance:g} mm")
        self.stop_event.clear()
        self.interlock_running = True
        self.last_laser_state = None
        self.last_frame_time = time.monotonic()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.judgement_status_var.set("State: waiting for distance frame")

        self.reader_thread = threading.Thread(target=self.distance_reader_loop, daemon=True)
        self.reader_thread.start()

    def stop_interlock(self):
        if not self.interlock_running:
            return

        self.interlock_running = False
        self.stop_event.set()
        self.set_laser_state(False, force=True, reason="interlock stopped")
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.judgement_status_var.set("State: stopped")
        self.log("Interlock stopped")

    def distance_reader_loop(self):
        buffer = bytearray()

        while not self.stop_event.is_set():
            try:
                if not self.distance_ser or not self.distance_ser.is_open:
                    self.root.after(0, self.handle_reader_error, "distance serial disconnected")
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
        self.distance_status_var.set(f"Average distance: {average_distance:.2f} mm")

        try:
            min_distance, max_distance = self.get_distance_range()
        except ValueError as exc:
            self.judgement_status_var.set("State: invalid range, laser forced off")
            self.set_laser_state(False, force=True, reason=f"invalid range: {exc}")
            return

        in_range = min_distance <= average_distance <= max_distance
        if in_range:
            self.judgement_status_var.set("State: in range, laser on")
            self.set_laser_state(True, force=False, reason="distance in range")
        else:
            self.judgement_status_var.set("State: out of range, laser off")
            self.set_laser_state(False, force=False, reason="distance out of range")

    def handle_invalid_frame(self):
        if not self.interlock_running:
            return
        self.judgement_status_var.set("State: invalid frame, laser forced off")
        self.set_laser_state(False, force=True, reason="invalid distance frame")

    def handle_reader_error(self, message):
        if not self.interlock_running:
            return
        self.judgement_status_var.set("State: distance error, laser forced off")
        self.log(f"Distance reader error: {message}")
        self.set_laser_state(False, force=True, reason="distance reader error")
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
                self.judgement_status_var.set("State: distance timeout, laser forced off")
                self.set_laser_state(False, force=True, reason="distance timeout")
                self.last_frame_time = time.monotonic()

        self.schedule_timeout_check()

    def get_distance_range(self):
        min_distance = float(self.min_distance_var.get())
        max_distance = float(self.max_distance_var.get())
        if min_distance > max_distance:
            raise ValueError("Min distance must be less than or equal to max distance.")
        return min_distance, max_distance

    def set_laser_state(self, laser_on, force=False, reason=""):
        if not force and self.last_laser_state == laser_on:
            return

        commands = LASER_ON_COMMANDS if laser_on else LASER_OFF_COMMANDS
        state_label = "ON" if laser_on else "OFF"
        for cmd in commands:
            self.send_opto_command(cmd)
            time.sleep(0.02)

        self.last_laser_state = laser_on
        if reason:
            self.log(f"Laser {state_label}: {reason}")
        else:
            self.log(f"Laser {state_label}")

    def send_opto_command(self, cmd):
        if not self.opto_ser or not self.opto_ser.is_open:
            self.log(f"Opto serial not connected, command skipped: {cmd}")
            return

        try:
            with self.serial_lock:
                self.opto_ser.write((cmd + "\r\n").encode("ascii"))
            self.log(">> " + cmd)
        except Exception as exc:
            self.log(f"Opto command failed ({cmd}): {exc}")

    def disconnect_all(self):
        self.stop_interlock()
        self.close_distance()
        self.close_opto()
        self.update_connection_status()

    def close_distance(self):
        if self.distance_ser and self.distance_ser.is_open:
            try:
                self.distance_ser.close()
                self.log("Distance serial disconnected")
            except Exception as exc:
                self.log(f"Distance serial close failed: {exc}")
        self.distance_ser = None

    def close_opto(self):
        if self.opto_ser and self.opto_ser.is_open:
            try:
                self.opto_ser.close()
                self.log("Opto serial disconnected")
            except Exception as exc:
                self.log(f"Opto serial close failed: {exc}")
        self.opto_ser = None

    def update_connection_status(self):
        distance_status = "connected" if self.distance_ser and self.distance_ser.is_open else "disconnected"
        opto_status = "connected" if self.opto_ser and self.opto_ser.is_open else "disconnected"
        self.connection_status_var.set(f"Distance: {distance_status} | Opto: {opto_status}")

    def log(self, message):
        timestamp = time.strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {message}\n")
        self.log_text.see(tk.END)

    def on_close(self):
        if self.timeout_job is not None:
            self.root.after_cancel(self.timeout_job)
            self.timeout_job = None
        self.disconnect_all()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = DistanceOptoInterlockGUI(root)
    root.mainloop()
