import csv
import time
from pymavlink import mavutil

PORT = "COM6"
BAUD = 2000000

CONDITIONS = {
    "C1": 30,
    "C2": 30,
    "C3": 30,
    "C4": 30,
    "C5": 30,
}

condition = input("Choose condition (C1-C5): ").upper()

if condition not in CONDITIONS:
    print("Invalid condition.")
    exit()

duration = CONDITIONS[condition]

print("Connecting to CubePilot...")

vehicle = mavutil.mavlink_connection(PORT, baud=BAUD)

print("Waiting for heartbeat...")
vehicle.wait_heartbeat()

print(
    f"Connected: system={vehicle.target_system}, "
    f"component={vehicle.target_component}"
)

filename = f"{condition}_telemetry.csv"

start = time.time()

with open(filename, "w", newline="") as file:

    writer = csv.writer(file)

    writer.writerow([
        "time_s",
        "sensor_time_usec",
        "x_accel",
        "y_accel",
        "z_accel"
    ])

    print(f"Recording {condition} for {duration} seconds...")

    while time.time() - start < duration:

        msg = vehicle.recv_match(
            type="HIGHRES_IMU",
            blocking=True,
            timeout=1
        )

        if msg is None:
            continue

        t = time.time() - start

        writer.writerow([
            round(t, 3),
            msg.time_usec,
            msg.xacc,
            msg.yacc,
            msg.zacc
        ])

print("Recording complete.")
print(f"Saved as {filename}")

vehicle.close()
