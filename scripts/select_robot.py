"""Bind this checkout to a RUA Cloud assignment without storing login credentials."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / ".labagent/robot.env"


def rua(*args):
    env = os.environ.copy()
    env["PATH"] = f"{ROOT}/.tools/bin:{env['PATH']}"
    result = subprocess.run(
        ["rua", *args, "--raw"], capture_output=True, env=env, timeout=25, check=True
    )
    return json.loads(result.stdout)


def select(robot_id, check):
    account = rua("auth", "status")
    server = account["api_url"].rstrip("/")
    if not account["signed_in"] or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?", server):
        raise ValueError("Expected a signed-in HTTPS API origin.")
    ids = {str(UUID(r["id"])) for r in rua("arms", "robots", "--api-url", server)}
    existing = CONFIG.exists()
    if existing:
        values = dict(line.split("=", 1) for line in CONFIG.read_text().splitlines() if line)
        saved = values["RUA_ROBOT"]
        if values["RUA_API_URL"].rstrip("/") != server or (robot_id and robot_id != saved):
            raise ValueError("A different robot or API is already saved. Existing file left untouched.")
        robot_id = saved
    elif check:
        raise ValueError("Run python3 scripts/select_robot.py first.")
    elif robot_id is None:
        if len(ids) != 1:
            raise ValueError("Expected one robot. Check rua arms robots and specify --robot ID.")
        robot_id = next(iter(ids))
    if robot_id not in ids:
        raise ValueError("Robot not assigned to this account. Check rua arms robots.")
    if not check and not existing:
        CONFIG.parent.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(CONFIG, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(f"RUA_API_URL={server}\nRUA_ROBOT={robot_id}\n")
    return server, robot_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot", help="Assigned robot UUID")
    parser.add_argument(
        "--check", action="store_true", help="Validate the saved selection without writes"
    )
    args = parser.parse_args()
    try:
        print(*select(args.robot, args.check))
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        parser.error(f"RUA lookup failed ({type(exc).__name__}). Check rua auth status.")
    except (TypeError, KeyError) as exc:
        parser.error(f"Unexpected RUA response or malformed robot.env ({type(exc).__name__}).")
    except ValueError as exc:
        parser.error(str(exc))
