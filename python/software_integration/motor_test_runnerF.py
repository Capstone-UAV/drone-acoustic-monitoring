import time
import math
import serial.tools.list_ports
from pymavlink import mavutil



BAUD = 2000000

ALL_MOTORS = [1, 2, 3, 4]


CONDITIONS = {
    "C1": ("hold", 10, 2),
    "C2": ("hold", 35, 240),
    "C3": ("hold", 55, 5),
    "C4": ("ramp", 25, 55, 15),
}

vehicle = None



def find_cubepilot():

    print("\nSearching for CubePilot...")

    ports = list(serial.tools.list_ports.comports())

    for port in ports:

        print(f"Found: {port.device} - {port.description}")

        # CubePilot USB vendor ID
        if port.vid == 0x2DAE:

            print(f"\nCubePilot detected on {port.device}")

            return port.device

    print("\nCubePilot was NOT detected.")
    print("Connect the CubePilot USB cable and try again.")

    return None



def connect():

    global vehicle

    port = find_cubepilot()

    if port is None:
        raise SystemExit

    print("\nConnecting to CubePilot...")

    # Windows treats COM1-COM9 as reserved legacy device names, which makes
    # os.path.isfile() return True for them and causes pymavlink to
    # misidentify the port as a log file instead of a serial connection.
    # The \\.\COMx form avoids that misdetection.
    if port.upper().startswith("COM"):
        port = "\\\\.\\" + port

    vehicle = mavutil.mavlink_connection(
        port,
        baud=BAUD
    )

    print("Waiting for heartbeat...")

    # PX4 keeps its USB MAVLink link quiet until it hears from a ground
    # station, so announce ourselves as a GCS while waiting.
    heartbeat = None
    deadline = time.monotonic() + 10

    while heartbeat is None and time.monotonic() < deadline:

        vehicle.mav.heartbeat_send(
            mavutil.mavlink.MAV_TYPE_GCS,
            mavutil.mavlink.MAV_AUTOPILOT_INVALID,
            0, 0, 0
        )

        heartbeat = vehicle.wait_heartbeat(timeout=1)

    if heartbeat is None:
        print("No heartbeat received from CubePilot.")
        vehicle.close()
        raise SystemExit

    print("Connected to PX4.\n")



def send_motor(motor, percent, timeout):

    vehicle.mav.command_long_send(
        vehicle.target_system,
        vehicle.target_component,

        mavutil.mavlink.MAV_CMD_DO_MOTOR_TEST,

        0,

        motor,

        mavutil.mavlink.MOTOR_TEST_THROTTLE_PERCENT,

        percent,

        timeout,

        1,

        mavutil.mavlink.MOTOR_TEST_ORDER_DEFAULT,

        0
    )



def stop_motor(motor):

    send_motor(
        motor,
        0,
        1
    )


def stop_selected(motors):

    print("\nStopping selected motors...")

    for motor in motors:

        stop_motor(motor)

        time.sleep(0.01)

    print("Stop commands sent.")


def stop_all():

    print("\nSTOPPING ALL MOTORS...")

    for motor in ALL_MOTORS:

        try:

            stop_motor(motor)

            time.sleep(0.01)

        except Exception:
            pass

    print("Stop commands sent to all motors.")


# =========================================================
# HOLD CONDITION
# =========================================================

def run_hold(motors, percent, duration):

    print()
    print("======================================")
    print("RUNNING HOLD CONDITION")
    print("======================================")
    print("Motors:", motors)
    print(f"Power: {percent}%")
    print(f"Duration: {duration} seconds")
    print()

    start = time.monotonic()

    while True:

        elapsed = time.monotonic() - start

        if elapsed >= duration:
            break

        remaining = duration - elapsed

        # Short command timeout, refreshed during longer runs
        command_timeout = min(3.0, remaining)

        if command_timeout < 0.5:
            command_timeout = 0.5

        for motor in motors:

            send_motor(
                motor,
                percent,
                command_timeout
            )

            # Very small separation between motor commands
            time.sleep(0.01)

        print(
            f"{elapsed:.1f}/{duration} sec "
            f"- {percent}%"
        )

        time.sleep(
            min(2.0, remaining)
        )

    stop_selected(motors)

    print("\nCondition complete.")


# =========================================================
# RAMP CONDITION
# =========================================================

def run_ramp(
    motors,
    start_percent,
    end_percent,
    duration
):

    print()
    print("======================================")
    print("RUNNING RAMP CONDITION")
    print("======================================")
    print("Motors:", motors)
    print(
        f"Ramp: {start_percent}% "
        f"-> {end_percent}%"
    )
    print(f"Duration: {duration} seconds")
    print()

    start = time.monotonic()

    while True:

        elapsed = time.monotonic() - start

        if elapsed >= duration:
            break

        progress = elapsed / duration

        percent = (
            start_percent
            +
            (end_percent - start_percent)
            * progress
        )

        for motor in motors:

            send_motor(
                motor,
                percent,
                2
            )

            time.sleep(0.01)

        print(
            f"{elapsed:.1f}/{duration} sec "
            f"- {percent:.1f}%"
        )

        time.sleep(1)

    stop_selected(motors)

    print("\nRamp complete.")


# =========================================================
# RUN CONDITION
# =========================================================

def run_condition(motors, condition):

    data = CONDITIONS[condition]

    if data[0] == "hold":

        _, percent, duration = data

        run_hold(
            motors,
            percent,
            duration
        )

    elif data[0] == "ramp":

        _, start_percent, end_percent, duration = data

        run_ramp(
            motors,
            start_percent,
            end_percent,
            duration
        )


# =========================================================
# CHECK MOTOR NUMBER
# =========================================================

def valid_motor(motor):

    return motor in ALL_MOTORS


# =========================================================
# MAIN MENU
# =========================================================

print()
print("======================================")
print("         UAV MOTOR TEST RUNNER")
print("======================================")
print()

print("1 = Run ONE motor")
print("2 = Run selected motors TOGETHER")
print("3 = Run motors 1, 2, 3, 4 SEPARATELY (C1/C2/C3)")
print("4 = Run ALL FOUR motors together")
print()

mode = input(
    "Choose mode (1/2/3/4): "
).strip()


# =========================================================
# MODE 1
# ONE MOTOR
# =========================================================

if mode == "1":

    motor = int(
        input(
            "Enter motor number (1-4): "
        )
    )

    if not valid_motor(motor):

        print("Invalid motor number.")

        raise SystemExit

    condition = input(
        "Enter C1, C2, C3, or C4: "
    ).strip().upper()

    if condition not in CONDITIONS:

        print("Invalid condition.")

        raise SystemExit

    selected_motors = [motor]

    mode_name = (
        f"Motor {motor} only"
    )


# =========================================================
# MODE 2
# SELECTED MOTORS TOGETHER
# =========================================================

elif mode == "2":

    print()
    print(
        "Enter motor numbers separated by commas."
    )
    print(
        "Examples: 1,4   or   2,3   or   1,2,4"
    )

    motor_input = input(
        "Motors: "
    )

    try:

        selected_motors = [
            int(x.strip())
            for x in motor_input.split(",")
        ]

    except ValueError:

        print("Invalid motor selection.")

        raise SystemExit

    # Remove duplicates
    selected_motors = list(
        dict.fromkeys(selected_motors)
    )

    if (
        len(selected_motors) == 0
        or any(
            not valid_motor(m)
            for m in selected_motors
        )
    ):

        print("Invalid motor selection.")

        raise SystemExit

    condition = input(
        "Enter C1, C2, C3, or C4: "
    ).strip().upper()

    if condition not in CONDITIONS:

        print("Invalid condition.")

        raise SystemExit

    mode_name = (
        f"Motors {selected_motors} together"
    )


# =========================================================
# MODE 3: ALL FOUR MOTORS, ONE AT A TIME
# Choose C1, C2, or C3, shared or per motor
# =========================================================

elif mode == "3":
    selected_motors = [1, 2, 3, 4]
    print("\nSEQUENTIAL MOTOR TEST: 1 -> 2 -> 3 -> 4")
    print("Each motor runs ALONE and stops before the next starts.")
    print("; ".join(
        f"{key} = {CONDITIONS[key][1]}% for {CONDITIONS[key][2]} s"
        for key in ("C1", "C2", "C3")
    ))
    print("Note: percentages are motor commands, NOT measured RPM.\n")

    same_or_each = input(
        "Enter C1, C2, or C3 for ALL motors, or EACH to choose per motor: "
    ).strip().upper()

    motor_conditions = {}
    if same_or_each in ("C1", "C2", "C3"):
        motor_conditions = {motor: same_or_each for motor in selected_motors}
    elif same_or_each == "EACH":
        for motor in selected_motors:
            choice = input(f"Condition for motor {motor} (C1/C2/C3): ").strip().upper()
            if choice not in ("C1", "C2", "C3"):
                raise SystemExit(f"Invalid condition for motor {motor}.")
            motor_conditions[motor] = choice
    else:
        raise SystemExit("Choose C1, C2, C3, or EACH.")

    try:
        wait_seconds = float(
            input("Pause between motors in seconds [default 3]: ").strip() or "3"
        )
    except ValueError:
        raise SystemExit("Invalid pause value.")
    if not math.isfinite(wait_seconds) or wait_seconds < 0:
        raise SystemExit("Pause must be a finite nonnegative number.")

    mode_name = "All four motors separately (1 -> 2 -> 3 -> 4)"


# =========================================================
# MODE 4
# ALL FOUR TOGETHER
# =========================================================

elif mode == "4":

    selected_motors = [
        1,
        2,
        3,
        4
    ]

    condition = input(
        "Enter C1, C2, C3, or C4: "
    ).strip().upper()

    if condition not in CONDITIONS:

        print("Invalid condition.")

        raise SystemExit

    mode_name = (
        "All four motors together"
    )



else:

    print("Invalid mode.")

    raise SystemExit


# =========================================================
# CONNECT
# =========================================================

connect()


# =========================================================
# SHOW TEST BEFORE RUNNING
# =========================================================

print()
print("======================================")
print("TEST READY")
print("======================================")
print()

print("Mode:", mode_name)


if mode == "3":
    print("Order: 1 -> 2 -> 3 -> 4 (never intentionally together)")
    for motor in selected_motors:
        key = motor_conditions[motor]
        _, power_percent, duration_s = CONDITIONS[key]
        print(f"Motor {motor}: {key} -> {power_percent}% for {duration_s}s")
    print(f"Pause between motors: {wait_seconds}s")

else:

    print(
        "Motors:",
        selected_motors
    )

    print(
        "Condition:",
        condition
    )

    data = CONDITIONS[condition]

    if data[0] == "hold":

        print(
            f"Power: {data[1]}%"
        )

        print(
            f"Duration: {data[2]} seconds"
        )

    else:

        print(
            f"Ramp: {data[1]}% "
            f"-> {data[2]}%"
        )

        print(
            f"Duration: {data[3]} seconds"
        )



# =========================================================
# SAFETY CONFIRMATION
# =========================================================

print()
print("WARNING:")
print("For bench testing, remove ALL propellers.")
print("Secure the UAV.")
print("Keep everyone clear of the motors.")
print("Make sure QGroundControl is closed.")
print("Use a physical emergency stop/power disconnect; software stop is best-effort.")
print("Confirm the motor numbering without propellers before testing.")
print()

confirm = input(
    "Type RUN to start: "
).strip().upper()

if confirm != "RUN":

    print("Test cancelled.")

    vehicle.close()

    raise SystemExit


# =========================================================
# EXECUTE
# =========================================================

try:

    # -----------------------------------------
    # MODE 1, 2, 4
    # -----------------------------------------

    if mode in ["1", "2", "4"]:

        run_condition(
            selected_motors,
            condition
        )


    # -----------------------------------------
    # MODE 3: FOUR MOTORS, ONE AT A TIME
    # -----------------------------------------
    elif mode == "3":
        for index, motor in enumerate(selected_motors):
            print("\n======================================")
            print(f"RUNNING MOTOR {motor} ({index+1}/4) - {motor_conditions[motor]}")
            print("======================================")

            # Passing [motor] means ONLY the current motor receives run commands.
            # run_condition stops that motor before returning.
            run_condition([motor], motor_conditions[motor])

            if index < len(selected_motors) - 1:
                print(f"Motor {motor} finished. Pausing {wait_seconds}s...")
                time.sleep(wait_seconds)


except KeyboardInterrupt:

    print()
    print("EMERGENCY STOP REQUESTED.")

except Exception as exc:

    print(f"Test aborted due to an error: {exc}")
    raise

finally:

    # Best-effort software stop, even if a test fails.
    # A physical emergency cutoff is still required.
    if vehicle is not None:
        try:
            stop_all()
        except Exception as exc:
            print(f"Warning: unable to confirm software stop: {exc}")
        finally:
            vehicle.close()

    print()
    print("CubePilot connection closed.")
