"""Container-local wall timer survives loss of the host CLI/control process."""
import os
import signal
import subprocess
import sys


def main():
    timeout=float(sys.argv[1])
    process=subprocess.Popen(sys.argv[2:],start_new_session=True,stdin=subprocess.DEVNULL)
    try:
        code=process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid,signal.SIGKILL)
        process.wait()
        code=124
    raise SystemExit(code if code>=0 else 128-code)


if __name__=='__main__':
    main()
