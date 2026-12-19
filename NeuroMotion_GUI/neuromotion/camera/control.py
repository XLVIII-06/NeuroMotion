"""Plain UTF-8 line protocol, one command and one JSON response per local connection."""

import argparse
import json
import socket

HOST, PORT = "127.0.0.1", 18765


def send(command, timeout=8):
    """Use send('START') before a trial and send('STOP') in its finally block."""
    if not command or "\n" in command or "\r" in command:
        raise ValueError("Only one command per connection")
    with socket.create_connection((HOST, PORT), timeout=timeout) as conn:
        conn.sendall((command + "\n").encode("ascii"))
        with conn.makefile("rb") as reader:
            reply = json.loads(reader.readline(16384))
    if not reply["ok"]:
        raise RuntimeError(reply["error"])
    return reply


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Control the running DECXIN recorder")
    parser.add_argument("command", nargs="+", help="STATUS / START / STOP / SET us gain / RESTORE")
    print(json.dumps(send(" ".join(parser.parse_args().command)), ensure_ascii=False, indent=2))
