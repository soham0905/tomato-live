"""Run the HTTP server and a separate queue worker in one small deployment.

Dispatch is still performed in the worker, never inside an HTTP request. If
one process exits, stop the other so the host can restart the whole service.
"""

import os
import signal
import subprocess
import sys
import time


def main() -> int:
    port = os.environ.get("PORT", "8000")
    commands = [
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", port],
        [sys.executable, "-m", "celery", "-A", "app.worker.celery_app", "worker", "--pool=solo", "--loglevel=INFO"],
    ]
    processes = [subprocess.Popen(command) for command in commands]
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    result = 0
    try:
        while not stopping:
            for process in processes:
                result = process.poll()
                if result is not None:
                    # An unexpected successful exit is still a service failure.
                    return result if result != 0 else 1
            time.sleep(0.5)
        return 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
