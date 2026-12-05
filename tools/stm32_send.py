#!/usr/bin/env python3
"""Send ASCII commands to the STM32 USB CDC firmware.

WARNING: `relay ... SET|RESET` physically operates the probe-station relays.
The firmware reply only acknowledges the command; it does not verify or
confirm the physical relay state.
"""

import argparse
import sys

import serial

DEFAULT_BAUDRATE = 115200


def positive_float(value):
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid float: {value!r}")
    if number <= 0:
        raise argparse.ArgumentTypeError("timeout must be > 0")
    return number


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Send ASCII commands to the STM32 over USB CDC. "
            "Warning: relay SET/RESET physically operate relays; firmware ACK "
            "does not verify the physical relay state."
        )
    )
    parser.add_argument(
        "--port",
        required=True,
        help="serial port, e.g. COM5 or /dev/ttyACM0 (no auto-discovery)",
    )
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=2.0,
        help="read and write timeout in seconds (default: 2)",
    )
    parser.add_argument(
        "--baudrate",
        type=int,
        default=DEFAULT_BAUDRATE,
        help="baud rate (default: 115200; ignored by native USB CDC)",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("ping", help="send PING and expect PONG")

    relay = subparsers.add_parser("relay", help="send RELAY <N> SET|RESET")
    relay.add_argument("number", type=int, choices=range(1, 9), metavar="N",
                       help="relay number 1..8")
    relay.add_argument("action", choices=("SET", "RESET"))
    return parser


def expected_response(args):
    if args.command == "ping":
        return "PING", "PONG"
    return (
        f"RELAY {args.number} {args.action}",
        f"OK: Relay {args.number} {args.action}",
    )


def main(argv=None):
    args = build_parser().parse_args(argv)
    command, expected = expected_response(args)

    try:
        with serial.Serial(
            args.port,
            baudrate=args.baudrate,
            timeout=args.timeout,
            write_timeout=args.timeout,
        ) as port:
            port.write((command + "\n").encode("ascii"))
            port.flush()
            raw = port.readline()
    except (serial.SerialException, OSError) as exc:
        print(f"error: serial I/O failed: {exc}", file=sys.stderr)
        return 1

    if not raw:
        print(f"error: no response within {args.timeout:g}s", file=sys.stderr)
        return 1

    try:
        response = raw.decode("ascii").strip("\r\n")
    except UnicodeDecodeError:
        print(f"error: non-ASCII response: {raw!r}", file=sys.stderr)
        return 1

    if response != expected:
        print(
            f"error: unexpected response {response!r} (expected {expected!r})",
            file=sys.stderr,
        )
        return 1

    print(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
