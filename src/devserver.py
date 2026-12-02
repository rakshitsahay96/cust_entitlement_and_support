"""Starts the mock upstream systems and the platform API together.

This is what `make run` executes. Each server is its own process, as it would be
in a deployment; this script only starts them, and stops both when either exits
or when it receives Ctrl+C.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"


def main() -> int:
    api_port = os.environ.get("PORT", "8000")
    mocks_port = os.environ.get("MOCKS_PORT", "8001")
    mocks_url = f"http://{HOST}:{mocks_port}"

    env = os.environ.copy()
    env.setdefault("CASE_SYSTEM_URL", f"{mocks_url}/case-system")
    env.setdefault("ENTITLEMENT_SYSTEM_URL", f"{mocks_url}/entitlement-system")
    env.setdefault("USAGE_WAREHOUSE_URL", f"{mocks_url}/usage-warehouse")
    env.setdefault("WEBHOOK_RECEIVER_URL", f"{mocks_url}/webhook-receiver/case-escalated")

    def start(target: str, port: str, *extra: str) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-m", "uvicorn", target, "--app-dir", str(SRC_DIR),
             "--host", HOST, "--port", port, *extra],
            env=env,
        )

    processes = {
        "mocks": start("mocks.main:app", mocks_port, "--log-level", "warning"),
        # The API writes its own structured access log.
        "api": start(
            "platform_api.main:create_app", api_port,
            "--factory", "--no-access-log", "--log-level", "warning",
        ),
    }
    print(f"API:   http://{HOST}:{api_port}   (docs: /docs)", file=sys.stderr)
    print(f"Mocks: {mocks_url}   (fault injection: /_faults)", file=sys.stderr)

    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    exit_code = 0
    while not stopping:
        for name, process in processes.items():
            code = process.poll()
            if code is not None:
                print(f"{name} exited with code {code}; stopping.", file=sys.stderr)
                exit_code = code or 1
                stopping = True
        time.sleep(0.2)

    for process in processes.values():
        if process.poll() is None:
            process.terminate()
    for process in processes.values():
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
