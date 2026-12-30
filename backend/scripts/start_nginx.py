#!/usr/bin/env python3
"""Generate the nginx config from persisted TLS state, then start nginx."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.tls import ensure_nginx_config, write_nginx_config  # noqa: E402


def main() -> int:
    try:
        ensure_nginx_config()
    except Exception as exc:  # never let a bad TLS state prevent HTTP startup
        print(f"TLS config warning: {exc}", file=sys.stderr)
        try:
            write_nginx_config(None, False)
        except Exception as fallback_exc:
            print(f"Failed to write fallback nginx config: {fallback_exc}", file=sys.stderr)
    os.execv("/usr/sbin/nginx", ["/usr/sbin/nginx", "-g", "daemon off;"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
