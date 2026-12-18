import obd
import time

print("=== Basic OBD Dashboard ===\n")

connection = obd.OBD()

if not connection.is_connected():
    print("Failed to connect.")
    exit()

print("Connected!")
print("Press Ctrl+C to quit.\n")

try:
    while True:
        rpm = connection.query(obd.commands.RPM)
        speed = connection.query(obd.commands.SPEED)
        coolant = connection.query(obd.commands.COOLANT_TEMP)
        voltage = connection.query(obd.commands.ELM_VOLTAGE)

        print("\033c", end="")   # Clear the terminal

        print("===== OBD Dashboard =====\n")

        print(f"RPM:       {rpm.value}")
        print(f"Speed:     {speed.value.to('mph')}")
        print(f"Coolant:   {coolant.value.to('degF')}")
        print(f"Voltage:   {voltage.value}")

        print("\nPress Ctrl+C to quit.")

        time.sleep(0.5)

except KeyboardInterrupt:
    print("\nStopping...")

finally:
    connection.close()
    print("Connection closed.")
