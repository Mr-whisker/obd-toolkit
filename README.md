# OBD Toolkit

A hands-on Python project for learning what is happening under the hood using an ELM327 OBD-II adapter and a simple desktop dashboard.

I come from a background in fleet maintenance, automotive repair, and industrial work. I started this project to get more familiar with how modern vehicles communicate, understand the data behind a check engine light, and build a tool I could actually use in the shop. It's also a way for me to learn Python by working on something I already understand mechanically.

## What it does

- Displays live engine RPM, vehicle speed, coolant temperature, control module voltage, and fuel level when supported by the vehicle.
- Reads the vehicle identification number (VIN), with optional friendly names stored locally.
- Reads stored and pending diagnostic trouble codes (DTCs), check engine light status, and emissions readiness monitors.
- Records live data to local CSV files and provides access to previous logs.

The interface is built with Python and Tkinter. It uses the standard OBD-II protocol through an ELM327-compatible adapter.

## Getting started

You'll need:

- A Linux computer with Python 3 and Tkinter.
- An ELM327-compatible OBD-II adapter and a vehicle that supports standard OBD-II.
- A properly configured connection to the adapter.

From the project directory, create a Python virtual environment and install the requirements:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python src/obd_app.py
```

For an existing installation, activate the virtual environment with `source .venv/bin/activate`, then run `python src/obd_app.py`.

## Safety and privacy

The version currently in this repository reads vehicle data using an explicit allowlist of standard live-data requests. It does not clear fault codes, send data online, or execute shell commands.

Different vehicles support different sets of diagnostic information. Unavailable readings are normal, especially with older vehicles or manufacturer-specific systems. A trouble code is a starting point for troubleshooting a vehicle and should be considered alongside a proper inspection and service information.

Use the toolkit while safely parked, or have a passenger operate it. Keep vehicle identifiers, profiles, and recorded diagnostic data private. Logs and local vehicle-name mappings belong on your own computer.

## Project layout

```text
src/obd_app.py     Maintained desktop application
learning/          Earlier OBD-II learning experiments
logs/              Local CSV recordings (private)
data/              Local vehicle-name mappings (private)
requirements.txt   Python dependencies
```

## Project status

This is an independent project that is actively being developed and tested. I'm building it one step at a time as I learn more about vehicle diagnostics and software development, with AI-assisted development and testing along the way.

My goal is to make a straightforward tool for curious beginners, DIY mechanics, and anyone who wants to better understand the information their vehicle can provide.

This source-only release represents the initial public version of the project. Development and testing are ongoing.

## License and dependency

The original OBD Toolkit source is provided under the [MIT License](LICENSE). Its separately installed `python-OBD` dependency uses GNU GPL v2. For upstream licensing and redistribution information, see [Third-party notices](THIRD_PARTY_NOTICES.md).
