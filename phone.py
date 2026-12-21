"""Termux launcher for an existing reminder-bot installation."""

import fcntl
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / ".venv/bin/python"
BOOT = Path.home() / ".termux/boot/start-bot.sh"


def running():
    """Also detect a copy started with python -m bot before this launcher."""
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if not (proc / "cwd").samefile(ROOT):
                continue
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            if any(argv[i : i + 2] == [b"-m", b"bot"] for i in range(1, len(argv))):
                return True
        except OSError:
            continue
    return False


def install():
    BOOT.parent.mkdir(parents=True, exist_ok=True)
    command = shlex.join([str(PYTHON), str(ROOT / "phone.py"), "start"])
    script = "#!/data/data/com.termux/files/usr/bin/bash\nexec " + command + "\n"
    if BOOT.is_symlink() or BOOT.exists():
        if BOOT.is_symlink() or BOOT.read_text() != script:
            sys.exit(
                f"Existing boot script left unchanged. Check {BOOT} before adding another."
            )
    else:
        with BOOT.open("x") as out:
            out.write(script)
    BOOT.chmod(0o700)
    print(
        "Termux:Boot script installed. Open Termux:Boot once to enable it.", flush=True
    )


def main():
    os.chdir(ROOT)
    os.umask(0o077)
    action = sys.argv[1:] or ["start"]
    if action not in (["install"], ["start"], ["status"]):
        sys.exit("Use python phone.py install, start or status")
    if not PYTHON.is_file() or not Path(".env").is_file():
        sys.exit("Missing .venv/bin/python or .env. Check your reminder-bot folder.")
    if action == ["install"]:
        install()
    with Path(".phone.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Launcher already active. Test Task menu in Telegram.")
            return
        if running():
            print("Bot process already running. Test Task menu in Telegram.")
            return
        if action == ["status"]:
            print("No bot process detected in this folder.")
            return
        if shutil.which("termux-wake-lock"):
            subprocess.run(["termux-wake-lock"], check=False)
        try:
            while not running():
                print("Starting reminder bot...", flush=True)
                result = subprocess.run(
                    [str(PYTHON), "-m", "bot"], pass_fds=(lock.fileno(),), check=False
                )
                if result.returncode in (0, -2, 130):
                    return
                print("Bot stopped unexpectedly. Retrying in 30 seconds.", flush=True)
                time.sleep(30)
        except KeyboardInterrupt:
            print("Stopped.")
        finally:
            if shutil.which("termux-wake-unlock"):
                subprocess.run(["termux-wake-unlock"], check=False)


if __name__ == "__main__":
    main()
