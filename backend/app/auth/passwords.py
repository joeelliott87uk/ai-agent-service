import hashlib
import hmac
import os

# scrypt is in Python's standard library, so no extra package is needed. These settings use about 16 MB and a few
# hundredths of a second per check: slow enough to make guessing expensive, fast enough that signing in feels instant
N, R, P = 2**14, 8, 1
MIN_LENGTH = 10


def hash_password(password):
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=32)

    return f"scrypt${N}${R}${P}${salt.hex()}${digest.hex()}"


def verify_password(password, stored):
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(digest) // 2)
    except (ValueError, TypeError):
        return False

    return kind == "scrypt" and hmac.compare_digest(candidate.hex(), digest)


# Checked when the username does not exist, so a wrong name takes as long as a wrong password and gives nothing away
DUMMY_HASH = hash_password("a password nobody has")


def check_length(password):
    if len(password) < MIN_LENGTH:
        raise ValueError(f"The password must be at least {MIN_LENGTH} characters.")