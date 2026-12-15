import argparse
import json
import socket


def main():
    p = argparse.ArgumentParser()
    p.add_argument("op", choices=["status", "enable", "stop", "approve", "deny", "revoke"])
    p.add_argument("id", nargs="?")
    a = p.parse_args()
    req = {"op": a.op}
    if a.id:
        req["id"] = a.id
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect("/run/lilygo-use-management.sock")
        s.sendall((json.dumps(req) + "\n").encode())
        print(s.makefile("rb").readline().decode(), end="")


if __name__ == "__main__":
    main()
