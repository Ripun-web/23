#!/usr/bin/env python3
"""RB WHATSAPP MANAGER launcher.

  python start.py                 start the server on $PORT (default 8000), bound to 0.0.0.0
  python start.py --reset-pin     generate a new admin PIN, sign out all sessions, and exit
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser(description="RB WhatsApp Manager")
    parser.add_argument("--reset-pin", action="store_true", help="issue a new admin PIN and exit")
    args = parser.parse_args()

    from app import config

    config.ensure_directories()
    config.load_or_create_secrets()

    if args.reset_pin:
        from app.bootstrap import reset_admin_pin
        from app.database import init_db

        init_db()
        pin = reset_admin_pin()
        print(f"New admin PIN: {pin}")
        print("All existing dashboard sessions were signed out.")
        return

    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=config.port(),
        proxy_headers=True,
        forwarded_allow_ips="*",
        workers=1,
        timeout_graceful_shutdown=10,
        log_level="info",
    )


if __name__ == "__main__":
    main()
