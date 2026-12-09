
#!/usr/bin/env python3
"""Horizon I282 local login validation.

Authentication testing only.
No reboot or factory-reset operations are implemented.
"""

import argparse
import base64
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import shlex
import time
import urllib.error
import urllib.request
import http.cookiejar


HOST = "http://192.168.1.1"
USERNAME = "admin"

# Exact first 256 entries of g_s_pass_lower_num from encryption.js.
LOWER_NUM = (
    "1234567890123abcdefghijklm4567890123456nopqrstuvwxyz" * 5
)[:256]


def hmac_password(password):
    return hmac.new(
        b"0123456789",
        password.encode("utf-8"),
        hashlib.md5,
    ).hexdigest()


def js_int32(value):
    v = value & 0xFFFFFFFF
    return v - 0x100000000 if v >= 0x80000000 else v


def js_shift_byte(secret, i):
    # JavaScript bitwise operators convert to signed 32-bit first.
    return (js_int32(int(secret, 16)) >> (i * 8)) & 255


def swap(s, a, b):
    chars = list(s)
    chars[a], chars[b] = chars[b], chars[a]
    return "".join(chars)


def encode_digest(
    digest,
    secret,
    timestamp_hex,
    timestamp_start,
    *,
    random_values=None,
    end_time=None,
):
    """Port of password_encode for a lowercase hexadecimal HMAC digest.

    random_values:
        Optional deterministic values:
        [count, byte0, byte1, ...]
    """

    if len(digest) != 32 or any(
        c not in "0123456789abcdef" for c in digest
    ):
        raise ValueError(
            "Expected lowercase 32-character hexadecimal digest"
        )

    if random_values is None:
        count = secrets.randbelow(4) + 1
        random_bytes = [
            secrets.randbelow(256)
            for _ in range(count)
        ]
    else:
        count = random_values[0]
        random_bytes = list(random_values[1:])

        if (
            count not in (1, 2, 3, 4)
            or len(random_bytes) != count
            or any(not 0 <= n <= 255 for n in random_bytes)
        ):
            raise ValueError(
                "Invalid deterministic random values"
            )

    # The JavaScript loop generates values in descending index order.
    prefix = "".join(
        LOWER_NUM[n] for n in random_bytes
    )

    combined = prefix + digest

    for i in range(4):
        a = js_shift_byte(secret, i) % len(combined)
        b = i % len(combined)
        combined = swap(combined, a, b)

    if end_time is None:
        end_time = int(time.time())

    elapsed = end_time - timestamp_start

    time_hex = format(
        int(timestamp_hex, 16) + elapsed,
        "x",
    )

    random_hex = "".join(
        f"{n:02x}" for n in reversed(random_bytes)
    )

    message = f"{random_hex}x{time_hex}:{combined}"

    encoded = base64.b64encode(
        message.encode("utf-8")
    ).decode("ascii")

    for i in range(4):
        a = js_shift_byte(secret, i) % len(encoded)
        b = i % len(encoded)
        encoded = swap(encoded, a, b)

    return encoded


class RouterClient:
    """Local-only HTTP client with session cookie persistence."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()

        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def post(self, path, payload=None):
        allowed_paths = (
            "/goform/get_login_info",
            "/goform/login",
        )

        if path not in allowed_paths:
            raise ValueError(
                "Endpoint not allowed in authentication-only adapter"
            )

        data = (
            b""
            if payload is None
            else json.dumps(
                payload,
                separators=(",", ":"),
            ).encode("utf-8")
        )

        # Match the browser's AJAX authentication request.
        headers = {
            "Content-Type": "application/json",
            "Accept": (
                "application/json, "
                "text/javascript, */*; q=0.01"
            ),
            "X-Requested-With": "XMLHttpRequest",
            "Origin": HOST,
            "Referer": HOST + "/common/login.html",
        }

        request = urllib.request.Request(
            HOST + path,
            data=data,
            method="POST",
            headers=headers,
        )

        with self.opener.open(
            request,
            timeout=5,
        ) as response:

            if (
                response.geturl().split("?")[0]
                != HOST + path
            ):
                raise RuntimeError(
                    "Redirected from requested endpoint"
                )

            return json.loads(
                response.read(8192).decode("utf-8")
            )


def read_secret(path):
    p = Path(path).expanduser()

    if p.is_symlink():
        raise RuntimeError(
            "Refusing symlink for secret file"
        )

    mode = p.stat().st_mode & 0o777

    if mode & 0o077:
        raise RuntimeError(
            "Secret file permissions must be 600 or stricter"
        )

    for line in p.read_text(
        encoding="utf-8"
    ).splitlines():

        if line.startswith(
            "HORIZON_ROUTER_PASSWORD="
        ):
            raw = line.split("=", 1)[1].strip()

            parts = shlex.split(
                raw,
                comments=False,
            )

            if len(parts) != 1:
                raise RuntimeError(
                    "Password setting must contain "
                    "one shell-quoted value"
                )

            value = parts[0]

            if not 5 <= len(value) <= 15:
                raise RuntimeError(
                    "Password length must be "
                    "5–15 characters"
                )

            return value

    raise RuntimeError(
        "Missing HORIZON_ROUTER_PASSWORD setting"
    )


def login(config):
    password = read_secret(config)

    client = RouterClient()

    challenge = client.post(
        "/goform/get_login_info"
    )

    if (
        challenge.get("retcode") != 0
        or "x" not in challenge.get("priKey", "")
    ):
        raise RuntimeError(
            "Challenge response invalid"
        )

    secret, timestamp_hex = (
        challenge["priKey"].split("x", 1)
    )

    start = int(time.time())

    digest = hmac_password(password)
    username_digest = hmac_password(USERNAME)

    encoded = encode_digest(
        digest,
        secret,
        timestamp_hex,
        start,
    )

    result = client.post(
        "/goform/login",
        {
            "username": username_digest,
            "password": encoded,
        },
    )

    # Report only non-sensitive status fields.
    print(
        "Login retcode:",
        result.get("retcode"),
    )

    accepted = result.get("retcode") == 0

    print(
        "Login accepted:",
        accepted,
    )

    if not accepted:
        print(
            "Login failed; do not retry repeatedly "
            "(router may enforce lockout)."
        )
        return 1

    status = client.post(
        "/goform/get_login_info"
    )

    print(
        "Post-login status:",
        status.get("loginStatus"),
    )

    print(
        "Post-login user:",
        status.get("loginUser"),
    )

    print(
        "Session cookie count:",
        len(client.jar),
    )

    return 0


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Horizon I282 local authentication test; "
            "never reboots router"
        )
    )

    parser.add_argument(
        "--self-test",
        action="store_true",
    )

    parser.add_argument(
        "--login-test",
        action="store_true",
    )

    parser.add_argument(
        "--config",
        default="~/.config/rems/mqtt.env",
    )

    args = parser.parse_args()

    if args.self_test:
        digest = hmac_password(
            "REMS-Test-123"
        )

        assert digest == (
            "9abff511420578bbda2d5b91f1b204a7"
        )

        result = encode_digest(
            digest,
            "27d21dee",
            "27d4",
            1000,
            random_values=[2, 15, 200],
            end_time=1003,
        )

        print("HMAC test: PASS")
        print(
            "Deterministic encoder test:",
            result,
        )

    elif args.login_test:
        raise SystemExit(
            login(args.config)
        )

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
