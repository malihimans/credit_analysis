"""Create (or reset) a login user in MongoDB.

Usage:
    .venv/bin/python scripts/create_user.py Employee1            # prompts for the password
    NEW_USER_PASSWORD=... .venv/bin/python scripts/create_user.py Employee1 --reset
"""
import argparse
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import auth  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("username")
    parser.add_argument("--reset", action="store_true", help="replace the password if the user already exists")
    args = parser.parse_args()

    password = os.environ.get("NEW_USER_PASSWORD")
    if not password:
        password = getpass.getpass(f"Password for {args.username}: ")
        if password != getpass.getpass("Repeat password: "):
            print("Passwords do not match.", file=sys.stderr)
            return 1
    try:
        auth.create_user(auth.get_db(), args.username, password, replace=args.reset)
    except auth.AuthUnavailable as exc:
        print(f"Cannot reach MongoDB at {auth.MONGODB_URI}: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"User {args.username!r} saved in {auth.MONGODB_DB}.users")
    return 0


if __name__ == "__main__":
    sys.exit(main())
