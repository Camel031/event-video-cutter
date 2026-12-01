"""Manage console login accounts.

  python -m event_video_cutter.auth_cli add <username> [--db PATH]
  python -m event_video_cutter.auth_cli list [--db PATH]
  python -m event_video_cutter.auth_cli remove <username> [--db PATH]

`add` prompts for the password (twice) and stores only a pbkdf2 hash.
"""
import argparse
import getpass
import sys

from event_video_cutter.auth import hash_password
from event_video_cutter.store import Store


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="event_video_cutter.auth_cli", description="Manage console login accounts."
    )
    p.add_argument("--db", default="event_video_cutter.sqlite", help="path to the console sqlite db")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="create or reset a user's password")
    a.add_argument("username")
    sub.add_parser("list", help="list users")
    r = sub.add_parser("remove", help="delete a user")
    r.add_argument("username")
    args = p.parse_args(argv)

    store = Store(args.db)
    if args.cmd == "add":
        pw = getpass.getpass(f"Password for {args.username!r}: ")
        if not pw:
            print("password must not be empty", file=sys.stderr)
            return 1
        if pw != getpass.getpass("Confirm password: "):
            print("passwords do not match", file=sys.stderr)
            return 1
        store.upsert_user(args.username, hash_password(pw))
        print(f"user {args.username!r} saved")
        return 0
    if args.cmd == "list":
        users = store.list_users()
        if not users:
            print("(no users)")
        for u in users:
            print(f"{u['username']}\t{u.get('created_at') or ''}")
        return 0
    if args.cmd == "remove":
        ok = store.delete_user(args.username)
        print(f"removed {args.username!r}" if ok else f"no such user {args.username!r}")
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
