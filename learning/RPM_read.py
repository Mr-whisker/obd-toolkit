import obd
import time

print("=== OBD RPM Monitor ===\n")

connection = obd.OBD()

if not connection.is_connected():
    print("Failed to connect.")
    exit()

print("Connected!")
print("Press Ctrl+C to quit.\n")

try:
    while True:
        response = connection.query(obd.commands.RPM)

        if response.is_null():
            print("No RPM data")
        else:
            print(f"\rRPM: {response.value}", end="")

        time.sleep(0.5)

except KeyboardInterrupt:
    print("\n\nStopping...")

finally:
    connection.close()
    print("Connection closed.")
