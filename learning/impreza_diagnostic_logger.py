"""Record the live OBD-II values useful for diagnosing fuel and O2-sensor faults."""

import csv
import time
from datetime import datetime
from pathlib import Path

import obd


SAMPLE_INTERVAL = 1.0
PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs" / "diagnostics"

# The logger keeps a consistent CSV shape across vehicles. Unsupported values
# are recorded as NA instead of preventing the session from being logged.
SENSORS = {
    "RPM": ("RPM", obd.commands.RPM, None),
    "SPEED_MPH": ("SPEED", obd.commands.SPEED, "mph"),
    "ENGINE_LOAD_PCT": ("ENGINE_LOAD", obd.commands.ENGINE_LOAD, None),
    "FUEL_STATUS": ("FUEL_STATUS", obd.commands.FUEL_STATUS, None),
    "STFT_B1_PCT": ("SHORT_FUEL_TRIM_1", obd.commands.SHORT_FUEL_TRIM_1, None),
    "LTFT_B1_PCT": ("LONG_FUEL_TRIM_1", obd.commands.LONG_FUEL_TRIM_1, None),
    "MAP_KPA": ("INTAKE_PRESSURE", obd.commands.INTAKE_PRESSURE, "kPa"),
    "MAF_GPS": ("MAF", obd.commands.MAF, "g/s"),
    "INTAKE_TEMP_F": ("INTAKE_TEMP", obd.commands.INTAKE_TEMP, "degF"),
    "COOLANT_TEMP_F": ("COOLANT_TEMP", obd.commands.COOLANT_TEMP, "degF"),
    "O2_B1S2_V": ("O2_B1S2", obd.commands.O2_B1S2, "volt"),
    "COMMANDED_EQUIV_RATIO": (
        "COMMANDED_EQUIV_RATIO",
        obd.commands.COMMANDED_EQUIV_RATIO,
        None,
    ),
    "MODULE_VOLTAGE_V": (
        "CONTROL_MODULE_VOLTAGE",
        obd.commands.CONTROL_MODULE_VOLTAGE,
        "volt",
    ),
}


def format_value(response, unit=None):
    """Return a CSV-safe sensor value, or NA when the ECU has none."""

    if response.is_null() or response.value is None:
        return "NA"

    value = response.value
    try:
        if unit:
            value = value.to(unit)

        if hasattr(value, "magnitude"):
            return value.magnitude
    except Exception:
        pass

    return str(value)


def format_dtcs(response):
    """Convert python-obd's DTC list to one readable CSV cell."""

    if response.is_null() or not response.value:
        return "None"

    return "; ".join(f"{code}: {description}" for code, description in response.value)


def read_diagnostic_snapshot(connection):
    """Read status and codes once at the start of the logging session."""

    status_response = connection.query(obd.commands.STATUS)
    status = None if status_response.is_null() else status_response.value

    return {
        "MIL": "NA" if status is None else status.MIL,
        "STORED_DTC_COUNT": "NA" if status is None else status.DTC_count,
        "STORED_DTCS": format_dtcs(connection.query(obd.commands.GET_DTC)),
        "PENDING_DTCS": format_dtcs(
            connection.query(obd.commands.GET_CURRENT_DTC)
        ),
    }


print("=== OBD Diagnostic Logger ===\n")
print("Connecting to vehicle...\n")

connection = obd.OBD()

if not connection.is_connected():
    print("Failed to connect to vehicle.")
    print("Check that the ELM327 is connected and the ignition is on.")
    raise SystemExit(1)

LOGS_DIR.mkdir(parents=True, exist_ok=True)
filename = LOGS_DIR / datetime.now().strftime("diagnostic_%Y-%m-%d_%H-%M-%S.csv")
snapshot = read_diagnostic_snapshot(connection)
supported_commands = connection.supported_commands

print("Connected!")
print(f"MIL: {snapshot['MIL']}")
print(f"Stored DTCs: {snapshot['STORED_DTCS']}")
print(f"Pending DTCs: {snapshot['PENDING_DTCS']}")
print(f"\nLogging to: {filename}")
print("Press Ctrl+C to stop.\n")

header = ["TIMESTAMP"] + list(SENSORS) + list(snapshot)

try:
    with filename.open("w", newline="") as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(header)

        while True:
            row = [datetime.now().strftime("%Y-%m-%d %H:%M:%S")]

            for _column, (_name, command, unit) in SENSORS.items():
                if command not in supported_commands:
                    row.append("NA")
                    continue

                row.append(format_value(connection.query(command), unit))

            row.extend(snapshot.values())
            writer.writerow(row)
            csvfile.flush()
            time.sleep(SAMPLE_INTERVAL)

except KeyboardInterrupt:
    print("\nLogging stopped.")

finally:
    connection.close()
    print("Connection closed.")
