# --- LIST OBD MODULES ---

import obd

print(f"python-obd version: {obd.__version__}")

print("\nTop-level names in the obd module:\n")

for name in sorted(dir(obd)):
    if not name.startswith("_"):
        print(name)
