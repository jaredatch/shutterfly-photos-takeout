"""Run `check` every hour with the computer's own scheduler.

On a Mac this installs a LaunchAgent. Elsewhere it prints the one line to add, because the cron and
Task Scheduler paths have not been tried on a real library yet.
"""
import os
import plistlib
import shlex
import subprocess
import sys
from pathlib import Path

LABEL = "org.shutterfly-takeout.check"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
PROJECT = Path(__file__).resolve().parent.parent


def command(library):
    return [sys.executable, "-m", "shutterfly_takeout", "check", "--to", str(library)]


def job(library):
    log = str(library / "logs" / "check.log")
    return {"Label": LABEL, "ProgramArguments": command(library), "WorkingDirectory": str(PROJECT),
            "StartInterval": 3600, "RunAtLoad": True, "StandardOutPath": log, "StandardErrorPath": log,
            "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"}}


def cron_line(library):
    log = shlex.quote(str(library / "logs" / "check.log"))
    return f"0 * * * * cd {shlex.quote(str(PROJECT))} && {shlex.join(command(library))} >> {log} 2>&1"


def windows_line(library):
    task = subprocess.list2cmdline(command(library)).replace('"', '\\"')
    return f'schtasks /Create /F /SC HOURLY /TN ShutterflyTakeout /TR "{task}"'


def install(library):
    (library / "logs").mkdir(exist_ok=True)
    if sys.platform == "win32":
        print(f"Run this once in Command Prompt (cmd), not PowerShell:\n\n{windows_line(library)}\n\n"
              "To stop it later: schtasks /Delete /TN ShutterflyTakeout")
        return True
    if sys.platform != "darwin":
        print(f"Run `crontab -e` and add this line:\n\n{cron_line(library)}\n\nTo stop it later, remove the line.")
        return True
    domain = f"gui/{os.getuid()}"
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    PLIST.write_bytes(plistlib.dumps(job(library)))
    subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=True)
    print(f"Checking every hour while this Mac is awake and you are logged in.\nLog: {library}/logs/check.log\n"
          "To stop: shutterfly-takeout unschedule")
    return True


def remove():
    if sys.platform != "darwin":
        print("On Windows: schtasks /Delete /TN ShutterflyTakeout\nElsewhere: run `crontab -e` and remove the line.")
        return True
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print("Hourly checks are off.")
    return True
