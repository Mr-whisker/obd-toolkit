"""Nyx OBD Toolkit desktop application.

The window stays responsive while a background worker owns the OBD connection.
The console is part of the window and accepts safe toolkit commands; it never
executes shell commands.
"""

import csv
import json
import queue
import threading
import time
from datetime import datetime
from math import cos, radians, sin
from pathlib import Path
import tkinter as tk
from tkinter import scrolledtext, ttk

import obd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"
DATA_DIR = PROJECT_ROOT / "data"
VEHICLE_PROFILES_FILE = DATA_DIR / "vehicle_profiles.json"
SAMPLE_INTERVAL = 0.5
AUXILIARY_INTERVAL = 5.0

LIVE_SENSORS = {
    "RPM": obd.commands.RPM,
    "SPEED": obd.commands.SPEED,
    "COOLANT_TEMP": obd.commands.COOLANT_TEMP,
    "CONTROL_MODULE_VOLTAGE": obd.commands.CONTROL_MODULE_VOLTAGE,
}

AUXILIARY_SENSORS = {
    "FUEL_LEVEL": obd.commands.FUEL_LEVEL,
}

LOGGED_SENSOR_NAMES = tuple(LIVE_SENSORS) + tuple(AUXILIARY_SENSORS)

CONSOLE_COMMANDS = (
    "help",
    "connect",
    "disconnect",
    "diagnostics",
    "read dtcs",
    "vehicle",
    "start log",
    "stop log",
    "clear",
)


def format_value(sensor_name, value):
    """Convert OBD values into the display units used by the app."""

    if value is None:
        return "NA"

    try:
        if sensor_name == "RPM":
            return f"{value.magnitude:.0f}"
        if sensor_name == "SPEED":
            return f"{value.to('mph').magnitude:.1f}"
        if sensor_name == "COOLANT_TEMP":
            return f"{value.to('degF').magnitude:.1f}"
        if sensor_name == "CONTROL_MODULE_VOLTAGE":
            return f"{value.magnitude:.2f}"
        if sensor_name == "FUEL_LEVEL":
            return f"{value.magnitude:.1f}"
    except Exception:
        return str(value)

    return str(value)


def format_dtc(dtc):
    """Format python-obd's (code, description) DTC tuple."""

    code, description = dtc
    return f"{code}: {description or 'Description unavailable'}"


def format_vin(value):
    """Normalize an OBD-II VIN response for display and local storage."""

    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("ascii", errors="replace").strip("\x00 \t\r\n")

    return str(value).strip()


class OBDWorker(threading.Thread):
    """Own the OBD adapter and send application events through a queue."""

    def __init__(self, event_queue):
        super().__init__(daemon=True)
        self.events = event_queue
        self.actions = queue.Queue()
        self.connection = None
        self.running = True
        self.logging_file = None
        self.logging_writer = None
        self.next_sample_at = 0.0
        self.next_auxiliary_sample_at = 0.0
        self.auxiliary_readings = {name: "NA" for name in AUXILIARY_SENSORS}

    def submit(self, action):
        """Queue an action from the GUI thread."""

        self.actions.put(action)

    def emit(self, event_type, **details):
        """Send an event without touching Tkinter from this thread."""

        self.events.put((event_type, details))

    def run(self):
        while self.running:
            self.process_actions()

            if self.connection and time.monotonic() >= self.next_sample_at:
                self.read_live_data()
                self.next_sample_at = time.monotonic() + SAMPLE_INTERVAL

            time.sleep(0.05)

        self.disconnect()

    def process_actions(self):
        """Handle every waiting action before the next live-data sample."""

        while True:
            try:
                action = self.actions.get_nowait()
            except queue.Empty:
                return

            if action == "connect":
                self.connect()
            elif action == "disconnect":
                self.disconnect()
            elif action == "diagnostics":
                self.read_diagnostics()
            elif action == "identify_vehicle":
                self.identify_vehicle()
            elif action == "start_logging":
                self.start_logging()
            elif action == "stop_logging":
                self.stop_logging()
            elif action == "shutdown":
                self.running = False

    def connect(self):
        """Find and open an OBD adapter without blocking the GUI."""

        if self.connection:
            self.emit("console", message="Already connected to a vehicle.")
            return

        self.emit("console", message="Searching for an OBD-II adapter...")
        connection = obd.OBD()

        if not connection.is_connected():
            connection.close()
            self.emit(
                "connection",
                connected=False,
                message="No vehicle connection found. Check the adapter and ignition.",
            )
            return

        self.connection = connection
        self.next_sample_at = 0.0
        self.next_auxiliary_sample_at = 0.0
        self.auxiliary_readings = {name: "NA" for name in AUXILIARY_SENSORS}
        self.emit("connection", connected=True, message="Connected to vehicle.")
        self.identify_vehicle()

    def disconnect(self):
        """Close the adapter and finish any active log safely."""

        self.stop_logging()

        if not self.connection:
            return

        self.connection.close()
        self.connection = None
        self.emit("connection", connected=False, message="Disconnected from vehicle.")

    def query_value(self, command):
        """Read a supported command and distinguish unavailable from valid zero."""

        if not self.connection or not self.connection.supports(command):
            return False, None

        response = self.connection.query(command)

        if response.is_null():
            return False, None

        return True, response.value

    def read_live_data(self):
        """Read the core gauges and periodically refresh optional safe gauges."""

        readings = {}

        for name, command in LIVE_SENSORS.items():
            available, value = self.query_value(command)
            readings[name] = format_value(name, value) if available else "NA"

        if time.monotonic() >= self.next_auxiliary_sample_at:
            for name, command in AUXILIARY_SENSORS.items():
                available, value = self.query_value(command)
                self.auxiliary_readings[name] = format_value(name, value) if available else "NA"
            self.next_auxiliary_sample_at = time.monotonic() + AUXILIARY_INTERVAL

        readings.update(self.auxiliary_readings)

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.emit("live_data", timestamp=timestamp, readings=readings)

        if self.logging_writer:
            self.logging_writer.writerow([timestamp] + [readings[name] for name in LOGGED_SENSOR_NAMES])
            self.logging_file.flush()

    def read_diagnostics(self):
        """Collect a generic, read-only OBD-II diagnostic report."""

        if not self.connection:
            self.emit("console", message="Connect to a vehicle before reading diagnostics.")
            return

        self.emit("console", message="Reading diagnostic status and DTCs...")
        status_available, status = self.query_value(obd.commands.STATUS)
        stored_available, stored = self.query_value(obd.commands.GET_DTC)
        pending_available, pending = self.query_value(obd.commands.GET_CURRENT_DTC)

        readiness = []
        if status_available:
            readiness = [
                (test.name, test.complete)
                for test in status.__dict__.values()
                if getattr(test, "name", "") and getattr(test, "available", False)
            ]

        self.emit(
            "diagnostics",
            status_available=status_available,
            mil=status.MIL if status_available else None,
            dtc_count=status.DTC_count if status_available else None,
            ignition_type=status.ignition_type if status_available else None,
            stored_available=stored_available,
            stored=stored or [],
            pending_available=pending_available,
            pending=pending or [],
            readiness=readiness,
        )

    def identify_vehicle(self):
        """Read the standard OBD-II VIN when the connected ECU supports it."""

        if not self.connection:
            self.emit("console", message="Connect to a vehicle before reading its identity.")
            return

        vin_available, vin = self.query_value(obd.commands.VIN)
        vin = format_vin(vin) if vin_available and vin else None

        if vin:
            self.emit("vehicle", vin=vin, message="Vehicle identified through its OBD-II VIN.")
        else:
            self.emit(
                "vehicle",
                vin=None,
                message="VIN was not reported by this vehicle or adapter.",
            )

    def start_logging(self):
        """Start a timestamped CSV recording from the same live-data stream."""

        if not self.connection:
            self.emit("console", message="Connect to a vehicle before starting a log.")
            return

        if self.logging_writer:
            self.emit("console", message="Logging is already active.")
            return

        LOGS_DIR.mkdir(exist_ok=True)
        filename = LOGS_DIR / datetime.now().strftime("logs_%Y-%m-%d_%H-%M-%S.csv")
        self.logging_file = open(filename, "w", newline="")
        self.logging_writer = csv.writer(self.logging_file)
        self.logging_writer.writerow(["Timestamp"] + list(LOGGED_SENSOR_NAMES))
        self.logging_file.flush()
        self.emit("logging", active=True, filename=filename)

    def stop_logging(self):
        """Close the current log, if there is one."""

        if not self.logging_file:
            return

        filename = Path(self.logging_file.name)
        self.logging_file.close()
        self.logging_file = None
        self.logging_writer = None
        self.emit("logging", active=False, filename=filename)


class GaugeCluster(tk.Canvas):
    """Draw the current safe live readings as an automotive-style gauge cluster."""

    BACKGROUND = "#111827"
    DIAL_BACKGROUND = "#0a1120"
    DIAL_EDGE = "#26354b"
    DIAL_ARC = "#34445b"
    TEXT = "#f8fafc"
    MUTED = "#9ca3af"
    DIMMED = "#718096"
    GREEN = "#39ff14"
    RED_ZONE = "#8b2436"

    def __init__(self, parent):
        super().__init__(parent, background=self.BACKGROUND, highlightthickness=0, height=470)
        self.readings = {}
        self.bind("<Configure>", lambda event: self.draw())
        self.draw()

    @staticmethod
    def numeric_value(value):
        """Return a displayed OBD value as a float, or None when it is unavailable."""

        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def point(center_x, center_y, radius, angle):
        angle = radians(angle)
        return center_x + radius * cos(angle), center_y - radius * sin(angle)

    def arc_points(self, center_x, center_y, radius, start_angle, end_angle, steps=48):
        points = []
        for index in range(steps + 1):
            fraction = index / steps
            angle = start_angle + (end_angle - start_angle) * fraction
            points.extend(self.point(center_x, center_y, radius, angle))
        return points

    def draw_arc(self, center_x, center_y, radius, start_angle, end_angle, color, width):
        self.create_line(
            *self.arc_points(center_x, center_y, radius, start_angle, end_angle),
            fill=color,
            width=width,
            capstyle=tk.ROUND,
            joinstyle=tk.ROUND,
        )

    def update(self, readings):
        self.readings = {key: self.numeric_value(value) for key, value in readings.items()}
        self.draw()

    def clear(self):
        self.readings = {}
        self.draw()

    def draw_primary_gauge(self, center_x, center_y, radius, label, value, maximum, tick_values, precision, red_zone=False):
        """Draw one large 270-degree instrument dial."""

        self.create_oval(
            center_x - radius * 1.19,
            center_y - radius * 1.19,
            center_x + radius * 1.19,
            center_y + radius * 1.19,
            fill=self.DIAL_BACKGROUND,
            outline=self.DIAL_EDGE,
            width=2,
        )
        start_angle = 225
        end_angle = -45
        self.draw_arc(center_x, center_y, radius, start_angle, end_angle, self.DIAL_ARC, max(10, radius * 0.12))

        if red_zone:
            red_start = start_angle + (end_angle - start_angle) * (6 / 7)
            self.draw_arc(center_x, center_y, radius, red_start, end_angle, self.RED_ZONE, max(10, radius * 0.12))

        tick_radius = radius * 0.91
        tick_inner_radius = radius * 0.78
        label_radius = radius * 0.64
        tick_font = max(9, int(radius * 0.105))
        for index, tick_value in enumerate(tick_values):
            fraction = index / (len(tick_values) - 1)
            angle = start_angle + (end_angle - start_angle) * fraction
            outer_x, outer_y = self.point(center_x, center_y, tick_radius, angle)
            inner_x, inner_y = self.point(center_x, center_y, tick_inner_radius, angle)
            label_x, label_y = self.point(center_x, center_y, label_radius, angle)
            self.create_line(outer_x, outer_y, inner_x, inner_y, fill="#617188", width=2)
            self.create_text(label_x, label_y, text=tick_value, fill=self.MUTED, font=("TkDefaultFont", tick_font))

        if value is None:
            displayed = "—"
            fraction = None
        else:
            displayed = f"{value:.{precision}f}"
            fraction = min(max(value / maximum, 0), 1)

        if fraction is not None:
            needle_angle = start_angle + (end_angle - start_angle) * fraction
            needle_x, needle_y = self.point(center_x, center_y, radius * 0.72, needle_angle)
            self.create_line(center_x, center_y, needle_x, needle_y, fill=self.GREEN, width=max(4, int(radius * 0.035)), capstyle=tk.ROUND)
            self.create_oval(center_x - 8, center_y - 8, center_x + 8, center_y + 8, fill=self.GREEN, outline="")
            self.create_oval(center_x - 3, center_y - 3, center_x + 3, center_y + 3, fill="#e7ffe0", outline="")

        value_font = max(24, int(radius * 0.31))
        self.create_text(center_x, center_y - radius * 0.08, text=displayed, fill=self.TEXT, font=("TkDefaultFont", value_font, "bold"))
        self.create_text(center_x, center_y + radius * 0.18, text=label, fill=self.MUTED, font=("TkDefaultFont", max(10, int(radius * 0.11)), "bold"))

    def draw_auxiliary_gauge(self, center_x, center_y, radius, label, value, minimum, maximum, unit):
        """Draw a compact semicircular gauge for a supporting live reading."""

        self.create_oval(
            center_x - radius * 1.24,
            center_y - radius * 1.24,
            center_x + radius * 1.24,
            center_y + radius * 1.24,
            fill="#172033",
            outline="#2b3a50",
            width=1,
        )
        start_angle = 200
        end_angle = -20
        self.draw_arc(center_x, center_y, radius, start_angle, end_angle, self.DIAL_ARC, max(6, radius * 0.16))

        if value is None:
            displayed = "—"
        else:
            fraction = min(max((value - minimum) / (maximum - minimum), 0), 1)
            active_end = start_angle + (end_angle - start_angle) * fraction
            self.draw_arc(center_x, center_y, radius, start_angle, active_end, self.GREEN, max(6, radius * 0.16))
            needle_x, needle_y = self.point(center_x, center_y, radius * 0.72, active_end)
            self.create_line(center_x, center_y, needle_x, needle_y, fill=self.GREEN, width=max(2, int(radius * 0.05)), capstyle=tk.ROUND)
            if unit == "°F":
                displayed = f"{value:.1f}"
            elif unit == "%":
                displayed = f"{value:.0f}"
            else:
                displayed = f"{value:.2f}"

        value_font = max(13, int(radius * 0.29))
        self.create_text(center_x, center_y - radius * 0.06, text=displayed, fill=self.TEXT, font=("TkDefaultFont", value_font, "bold"))
        self.create_text(center_x, center_y + radius * 0.27, text=unit, fill=self.MUTED, font=("TkDefaultFont", max(8, int(radius * 0.14))))
        self.create_text(center_x, center_y + radius * 0.67, text=label, fill=self.MUTED, font=("TkDefaultFont", max(8, int(radius * 0.13)), "bold"))

    def draw_unavailable_gauge(self, center_x, center_y, radius, label, detail):
        """Reserve a truthful gauge space without inventing a reading."""

        self.create_oval(
            center_x - radius * 1.24,
            center_y - radius * 1.24,
            center_x + radius * 1.24,
            center_y + radius * 1.24,
            fill="#141d2d",
            outline="#2b3a50",
            width=1,
            dash=(4, 4),
        )
        self.create_text(center_x, center_y - radius * 0.08, text="—", fill=self.MUTED, font=("TkDefaultFont", max(18, int(radius * 0.38))))
        self.create_text(center_x, center_y + radius * 0.27, text=detail, fill=self.DIMMED, font=("TkDefaultFont", max(7, int(radius * 0.11))))
        self.create_text(center_x, center_y + radius * 0.67, text=label, fill=self.MUTED, font=("TkDefaultFont", max(8, int(radius * 0.13)), "bold"))

    def draw(self):
        self.delete("all")
        width = max(self.winfo_width(), 2)
        height = max(self.winfo_height(), 2)

        if width < 100 or height < 100:
            return

        primary_radius = min(width * 0.18, height * 0.28)
        primary_y = primary_radius + 28
        self.draw_primary_gauge(
            width * 0.275,
            primary_y,
            primary_radius,
            "RPM",
            self.readings.get("RPM"),
            7000,
            tuple(range(8)),
            0,
            red_zone=True,
        )
        self.draw_primary_gauge(
            width * 0.725,
            primary_y,
            primary_radius,
            "MPH",
            self.readings.get("SPEED"),
            100,
            tuple(range(0, 101, 20)),
            1,
        )

        auxiliary_radius = min(width * 0.075, height * 0.105)
        auxiliary_y = height - auxiliary_radius * 1.4 - 10
        self.draw_auxiliary_gauge(
            width * 0.18,
            auxiliary_y,
            auxiliary_radius,
            "COOLANT",
            self.readings.get("COOLANT_TEMP"),
            120,
            260,
            "°F",
        )
        self.draw_auxiliary_gauge(
            width * 0.50,
            auxiliary_y,
            auxiliary_radius,
            "VOLTAGE",
            self.readings.get("CONTROL_MODULE_VOLTAGE"),
            10,
            16,
            "V",
        )
        fuel_level = self.readings.get("FUEL_LEVEL")
        if fuel_level is None:
            self.draw_unavailable_gauge(width * 0.82, auxiliary_y, auxiliary_radius, "FUEL LEVEL", "NOT REPORTED")
        else:
            self.draw_auxiliary_gauge(
                width * 0.82,
                auxiliary_y,
                auxiliary_radius,
                "FUEL LEVEL",
                fuel_level,
                0,
                100,
                "%",
            )

        if not self.readings:
            self.create_text(
                width / 2,
                height / 2,
                text="Waiting for a vehicle connection",
                fill=self.DIMMED,
                font=("TkDefaultFont", 12),
            )


class NyxOBDApp:
    """Build the desktop UI and exchange messages with the OBD worker."""

    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.worker = OBDWorker(self.events)
        self.console_visible = True
        self.vehicle_vin = None
        self.vehicle_profiles = self.load_vehicle_profiles()

        self.root.title("Nyx OBD Toolkit")
        self.root.minsize(920, 680)
        self.root.geometry("1100x820")
        self.configure_style()
        self.build_ui()
        self.worker.start()
        self.write_console("Nyx OBD Toolkit started. Type 'help' for console commands.")
        self.root.after(100, self.process_events)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def configure_style(self):
        self.root.configure(background="#0f172a")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#0f172a")
        style.configure("Card.TFrame", background="#172033")
        style.configure("TLabel", background="#0f172a", foreground="#e5e7eb")
        style.configure("Title.TLabel", font=("TkDefaultFont", 18, "bold"), foreground="#f9fafb")
        style.configure("Muted.TLabel", foreground="#9ca3af")
        style.configure("CardTitle.TLabel", background="#172033", foreground="#9ca3af")
        style.configure("Metric.TLabel", background="#172033", foreground="#f9fafb", font=("TkDefaultFont", 24, "bold"))
        style.configure("TButton", padding=(10, 6))
        style.configure("Accent.TButton", background="#0e7490", foreground="#f9fafb")
        style.map("Accent.TButton", background=[("active", "#0891b2")])
        style.configure("TNotebook", background="#0f172a", borderwidth=0)
        style.configure("TNotebook.Tab", background="#172033", foreground="#cbd5e1", padding=(14, 8))
        style.map("TNotebook.Tab", background=[("selected", "#0e7490")], foreground=[("selected", "#ffffff")])
        style.configure("Treeview", background="#172033", foreground="#e5e7eb", fieldbackground="#172033", rowheight=26)
        style.configure("Treeview.Heading", background="#243044", foreground="#f9fafb")

    def build_ui(self):
        header = ttk.Frame(self.root, padding=(18, 14))
        header.pack(fill="x")
        ttk.Label(header, text="OBD Toolkit", style="Title.TLabel").pack(side="left")

        self.connection_status = tk.StringVar(value="● Disconnected")
        self.status_label = ttk.Label(header, textvariable=self.connection_status, style="Muted.TLabel")
        self.status_label.pack(side="left", padx=20)

        self.vehicle_status = tk.StringVar(value="Vehicle: Not identified")
        ttk.Label(header, textvariable=self.vehicle_status, style="Muted.TLabel").pack(side="left")

        ttk.Button(header, text="Connect", style="Accent.TButton", command=lambda: self.worker.submit("connect")).pack(side="right")
        ttk.Button(header, text="Disconnect", command=lambda: self.worker.submit("disconnect")).pack(side="right", padx=(0, 8))
        self.console_toggle = ttk.Button(header, text="Hide Console", command=self.toggle_console)
        self.console_toggle.pack(side="right", padx=(0, 8))

        self.panes = tk.PanedWindow(
            self.root,
            orient=tk.VERTICAL,
            background="#0f172a",
            sashwidth=6,
            sashrelief=tk.FLAT,
            bd=0,
        )
        self.panes.pack(fill="both", expand=True)

        self.content = ttk.Frame(self.panes, padding=(18, 0, 18, 8))
        self.panes.add(self.content, minsize=400)
        self.notebook = ttk.Notebook(self.content)
        self.notebook.pack(fill="both", expand=True)

        self.build_dashboard_tab()
        self.build_vehicle_tab()
        self.build_diagnostics_tab()
        self.build_logger_tab()
        self.build_history_tab()

        self.console_frame = ttk.Frame(self.panes, padding=(18, 10, 18, 14))
        self.panes.add(self.console_frame, minsize=160)
        self.build_console()

    def build_dashboard_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="Dashboard")

        self.gauge_cluster = GaugeCluster(tab)
        self.gauge_cluster.pack(fill="both", expand=True)

        self.dashboard_time = tk.StringVar(value="Waiting for a vehicle connection.")
        ttk.Label(tab, textvariable=self.dashboard_time, style="Muted.TLabel").pack(anchor="w", pady=(10, 0))

    def build_vehicle_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="Vehicle")

        ttk.Label(tab, text="Vehicle Identity", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            tab,
            text="Reads the standard OBD-II VIN when available. Vehicle names are stored locally only.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 18))

        details = ttk.Frame(tab, style="Card.TFrame", padding=18)
        details.pack(fill="x")
        details.columnconfigure(1, weight=1)

        ttk.Label(details, text="VIN", style="CardTitle.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 16), pady=8)
        self.vin_value = tk.StringVar(value="Not read")
        ttk.Label(details, textvariable=self.vin_value, style="Metric.TLabel").grid(row=0, column=1, sticky="w", pady=8)
        ttk.Button(details, text="Read VIN", style="Accent.TButton", command=lambda: self.worker.submit("identify_vehicle")).grid(row=0, column=2, padx=(16, 8), pady=8)
        ttk.Button(details, text="Copy VIN", command=self.copy_vin).grid(row=0, column=3, pady=8)

        ttk.Label(details, text="Friendly name", style="CardTitle.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 16), pady=8)
        self.vehicle_name = tk.StringVar()
        ttk.Entry(details, textvariable=self.vehicle_name).grid(row=1, column=1, sticky="ew", pady=8)
        ttk.Button(details, text="Save Local Name", command=self.save_vehicle_name).grid(row=1, column=2, columnspan=2, padx=(16, 0), pady=8)

        self.vehicle_storage_status = tk.StringVar(value="A VIN is needed to save a name for future sessions.")
        ttk.Label(tab, textvariable=self.vehicle_storage_status, style="Muted.TLabel").pack(anchor="w", pady=(14, 0))
        ttk.Label(
            tab,
            text="A copied VIN can be pasted into a lookup service of your choice. This app does not send it online.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(6, 0))

    def build_diagnostics_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.diagnostics_tab = tab
        self.notebook.add(tab, text="Diagnostics")

        top = ttk.Frame(tab)
        top.pack(fill="x")
        ttk.Label(top, text="Read-only OBD-II diagnostic report", style="Muted.TLabel").pack(side="left")
        ttk.Button(top, text="Read Diagnostics", style="Accent.TButton", command=lambda: self.worker.submit("diagnostics")).pack(side="right")

        self.diagnostics_text = scrolledtext.ScrolledText(
            tab,
            background="#111827",
            foreground="#e5e7eb",
            insertbackground="#e5e7eb",
            borderwidth=0,
            font=("TkFixedFont", 11),
            state="disabled",
            wrap="word",
        )
        self.diagnostics_text.pack(fill="both", expand=True, pady=(14, 0))
        self.set_diagnostics_text("Connect to a vehicle, then select Read Diagnostics.\n\nThe report never clears DTCs or readiness data.")

    def build_logger_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="Logger")

        ttk.Label(tab, text="Record the same live readings shown on the dashboard.", style="Muted.TLabel").pack(anchor="w")
        controls = ttk.Frame(tab)
        controls.pack(anchor="w", pady=18)
        ttk.Button(controls, text="Start Logging", style="Accent.TButton", command=lambda: self.worker.submit("start_logging")).pack(side="left")
        ttk.Button(controls, text="Stop Logging", command=lambda: self.worker.submit("stop_logging")).pack(side="left", padx=8)

        self.logger_status = tk.StringVar(value="Logging is inactive.")
        ttk.Label(tab, textvariable=self.logger_status).pack(anchor="w")
        ttk.Label(
            tab,
            text="CSV files are stored locally in the project logs directory.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(8, 0))

    def build_history_tab(self):
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="History")

        top = ttk.Frame(tab)
        top.pack(fill="x")
        ttk.Label(top, text="Locally saved data logs", style="Muted.TLabel").pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh_history).pack(side="right")

        self.history_tree = ttk.Treeview(tab, columns=("name", "modified", "size"), show="headings")
        self.history_tree.heading("name", text="Log File")
        self.history_tree.heading("modified", text="Modified")
        self.history_tree.heading("size", text="Size")
        self.history_tree.column("name", width=420)
        self.history_tree.column("modified", width=200)
        self.history_tree.column("size", width=100, anchor="e")
        self.history_tree.pack(fill="both", expand=True, pady=(14, 0))
        self.refresh_history()

    def build_console(self):
        title_bar = ttk.Frame(self.console_frame)
        title_bar.pack(fill="x")
        ttk.Label(title_bar, text="Console", style="Title.TLabel").pack(side="left")
        ttk.Label(title_bar, text="Toolkit commands only — not a shell", style="Muted.TLabel").pack(side="left", padx=12)
        ttk.Button(title_bar, text="Clear", command=self.clear_console).pack(side="right")
        ttk.Button(title_bar, text="Commands", command=self.show_console_commands).pack(side="right", padx=(0, 8))

        self.console = scrolledtext.ScrolledText(
            self.console_frame,
            height=8,
            background="#020617",
            foreground="#cbd5e1",
            insertbackground="#f9fafb",
            borderwidth=0,
            font=("TkFixedFont", 10),
            state="disabled",
            wrap="word",
        )
        self.console.pack(fill="both", expand=True, pady=(8, 8))

        ttk.Label(
            self.console_frame,
            text="Available: help · connect · disconnect · diagnostics · vehicle · start log · stop log · clear",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(0, 8))

        command_bar = ttk.Frame(self.console_frame)
        command_bar.pack(fill="x")
        ttk.Label(command_bar, text=">", style="Title.TLabel").pack(side="left", padx=(0, 8))
        self.command_input = ttk.Combobox(command_bar, values=CONSOLE_COMMANDS)
        self.command_input.pack(side="left", fill="x", expand=True)
        self.command_input.bind("<Return>", lambda event: self.run_console_command())
        ttk.Button(command_bar, text="Run", style="Accent.TButton", command=self.run_console_command).pack(side="right", padx=(8, 0))

    def process_events(self):
        """Apply worker events safely on Tkinter's main thread."""

        while True:
            try:
                event_type, details = self.events.get_nowait()
            except queue.Empty:
                break

            if event_type == "console":
                self.write_console(details["message"])
            elif event_type == "connection":
                self.handle_connection(details)
            elif event_type == "live_data":
                self.handle_live_data(details)
            elif event_type == "diagnostics":
                self.handle_diagnostics(details)
            elif event_type == "vehicle":
                self.handle_vehicle(details)
            elif event_type == "logging":
                self.handle_logging(details)

        self.root.after(100, self.process_events)

    def handle_connection(self, details):
        connected = details["connected"]
        label = "● Connected" if connected else "● Disconnected"
        color = "#39ff14" if connected else "#fca5a5"
        self.connection_status.set(label)
        self.status_label.configure(foreground=color)
        self.write_console(details["message"])

        if not connected:
            self.gauge_cluster.clear()
            self.dashboard_time.set("Waiting for a vehicle connection.")

    def handle_live_data(self, details):
        readings = details["readings"]
        self.gauge_cluster.update(readings)
        self.dashboard_time.set(f"Last updated: {details['timestamp']}")

    def handle_diagnostics(self, details):
        lines = ["Diagnostic Status"]

        if details["status_available"]:
            lines.extend(
                [
                    f"  Malfunction Indicator Lamp: {'ON' if details['mil'] else 'OFF'}",
                    f"  ECU-reported DTC count: {details['dtc_count']}",
                    f"  Ignition type: {details['ignition_type'].title()}",
                ]
            )
        else:
            lines.append("  Unavailable from this vehicle or adapter.")

        lines.extend(["", "Stored DTCs (Mode 03)"])
        lines.extend(self.dtc_lines(details["stored_available"], details["stored"]))
        lines.extend(["", "Pending / Current-Cycle DTCs (Mode 07)"])
        lines.extend(self.dtc_lines(details["pending_available"], details["pending"]))
        lines.extend(["", "Readiness Monitors"])

        if details["readiness"]:
            for name, complete in details["readiness"]:
                result = "Ready" if complete else "Not ready"
                lines.append(f"  {name.replace('_', ' ').title():<31} {result}")
        elif details["status_available"]:
            lines.append("  No monitor information reported.")
        else:
            lines.append("  Unavailable from this vehicle or adapter.")

        lines.extend(["", "This report is read-only; no DTCs or readiness data were cleared."])
        self.set_diagnostics_text("\n".join(lines))
        self.notebook.select(self.diagnostics_tab)
        self.write_console("Diagnostic report updated.")

    def handle_vehicle(self, details):
        self.vehicle_vin = details["vin"]

        if self.vehicle_vin:
            self.vin_value.set(self.vehicle_vin)
            saved_name = self.vehicle_profiles.get(self.vehicle_vin, "")
            self.vehicle_name.set(saved_name)
            identity = saved_name or f"VIN {self.vehicle_vin}"
            self.vehicle_status.set(f"Vehicle: {identity}")
            self.vehicle_storage_status.set(
                "VIN read successfully. Save a friendly name to remember this vehicle locally."
            )
        else:
            self.vin_value.set("Not reported")
            self.vehicle_storage_status.set(
                "This vehicle or adapter did not report a standard VIN. You can still use a session-only name."
            )

        self.write_console(details["message"])

    def load_vehicle_profiles(self):
        """Load locally saved VIN-to-friendly-name mappings, if present."""

        try:
            with open(VEHICLE_PROFILES_FILE) as profile_file:
                profiles = json.load(profile_file)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}

        if not isinstance(profiles, dict):
            return {}

        return {
            vin: name
            for vin, name in profiles.items()
            if isinstance(vin, str) and isinstance(name, str)
        }

    def save_vehicle_name(self):
        """Save a friendly name locally when a VIN is available."""

        name = self.vehicle_name.get().strip()

        if not name:
            self.vehicle_storage_status.set("Enter a friendly name before saving.")
            return

        if not self.vehicle_vin:
            self.vehicle_status.set(f"Vehicle: {name} (session only)")
            self.vehicle_storage_status.set(
                "VIN is unavailable, so this name will be kept only until the app closes."
            )
            self.write_console("Vehicle name set for this session only.")
            return

        self.vehicle_profiles[self.vehicle_vin] = name

        try:
            DATA_DIR.mkdir(exist_ok=True)
            with open(VEHICLE_PROFILES_FILE, "w") as profile_file:
                json.dump(self.vehicle_profiles, profile_file, indent=2, sort_keys=True)
                profile_file.write("\n")
        except OSError as error:
            self.vehicle_storage_status.set(f"Could not save local name: {error}")
            return

        self.vehicle_status.set(f"Vehicle: {name}")
        self.vehicle_storage_status.set(f"Saved locally for VIN {self.vehicle_vin}.")
        self.write_console("Vehicle name saved locally.")

    def copy_vin(self):
        """Put the current VIN on the desktop clipboard without sending it anywhere."""

        if not self.vehicle_vin:
            self.vehicle_storage_status.set("No VIN is available to copy.")
            return

        self.root.clipboard_clear()
        self.root.clipboard_append(self.vehicle_vin)
        self.root.update()
        self.vehicle_storage_status.set("VIN copied to the clipboard.")
        self.write_console("Vehicle VIN copied to the clipboard.")

    def dtc_lines(self, available, dtcs):
        if not available:
            return ["  Unavailable from this vehicle or adapter."]
        if not dtcs:
            return ["  None reported."]
        return [f"  {format_dtc(dtc)}" for dtc in dtcs]

    def handle_logging(self, details):
        filename = details["filename"]

        if details["active"]:
            self.logger_status.set(f"Logging to: {filename}")
            self.write_console(f"Logging started: {filename}")
        else:
            self.logger_status.set(f"Logging stopped: {filename}")
            self.write_console(f"Logging stopped: {filename}")
            self.refresh_history()

    def refresh_history(self):
        for item in self.history_tree.get_children():
            self.history_tree.delete(item)

        if not LOGS_DIR.exists():
            return

        for filename in sorted(LOGS_DIR.glob("*.csv"), key=lambda path: path.stat().st_mtime, reverse=True):
            info = filename.stat()
            modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            size = f"{info.st_size / 1024:.1f} KB"
            self.history_tree.insert("", "end", values=(filename.name, modified, size))

    def write_console(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.console.configure(state="normal")
        self.console.insert("end", f"[{timestamp}] {message}\n")
        self.console.see("end")
        self.console.configure(state="disabled")

    def clear_console(self):
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        self.console.configure(state="disabled")

    def show_console_commands(self):
        self.write_console(
            "Available commands:\n"
            "  help         Show this command reference\n"
            "  connect      Search for and connect to an OBD-II adapter\n"
            "  disconnect   Close the active vehicle connection\n"
            "  diagnostics  Read the DTC and readiness report\n"
            "  read dtcs    Alias for diagnostics\n"
            "  vehicle      Read the standard OBD-II VIN\n"
            "  start log    Start a timestamped CSV recording\n"
            "  stop log     Stop the active CSV recording\n"
            "  clear        Clear this console"
        )

    def set_diagnostics_text(self, text):
        self.diagnostics_text.configure(state="normal")
        self.diagnostics_text.delete("1.0", "end")
        self.diagnostics_text.insert("1.0", text)
        self.diagnostics_text.configure(state="disabled")

    def run_console_command(self):
        command = self.command_input.get().strip().lower()
        self.command_input.delete(0, "end")

        if not command:
            return

        self.write_console(f"> {command}")
        actions = {
            "connect": "connect",
            "disconnect": "disconnect",
            "diagnostics": "diagnostics",
            "read dtcs": "diagnostics",
            "vehicle": "identify_vehicle",
            "start log": "start_logging",
            "stop log": "stop_logging",
        }

        if command == "help":
            self.show_console_commands()
        elif command == "clear":
            self.clear_console()
        elif command in actions:
            self.worker.submit(actions[command])
        else:
            self.write_console("Unknown command. Type 'help' for the supported toolkit commands.")

    def toggle_console(self):
        if self.console_visible:
            self.panes.forget(self.console_frame)
            self.console_toggle.configure(text="Show Console")
        else:
            self.panes.add(self.console_frame, minsize=160)
            self.console_toggle.configure(text="Hide Console")

        self.console_visible = not self.console_visible

    def close(self):
        self.worker.submit("shutdown")
        self.worker.join(timeout=2)
        self.root.destroy()


def main():
    root = tk.Tk()
    NyxOBDApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
