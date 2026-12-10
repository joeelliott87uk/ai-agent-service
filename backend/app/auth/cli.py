"""Makes an account, or sets a new password for one that exists:  python -m app.auth.cli <username>"""
import getpass
import sys

from app.auth.users import clean_name, create_user, find_user, set_password
from app.persistence.database import SessionLocal, init_db


def main(argv):
    if len(argv) != 2:
        print("Usage: python -m app.auth.cli <username>")
        return 2

    init_db()
    password = getpass.getpass("Password: ")

    if password != getpass.getpass("Again: "):
        print("The two passwords are different.")
        return 1

    with SessionLocal() as db:
        try:
            user = find_user(db, argv[1])

            if user is None:
                create_user(db, argv[1], password)
                print(f"Created {clean_name(argv[1])}.")
            else:
                set_password(db, user, password)
                print(f"New password set for {user.username}. Every sign-in of that account was ended.")
        except ValueError as error:
            print(error)
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))