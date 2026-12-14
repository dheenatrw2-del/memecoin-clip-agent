from __future__ import annotations

"""Launch the local Memecoin Clipping Agent web dashboard on 127.0.0.1."""

import argparse
import webbrowser
from pathlib import Path

from production.dashboard_server import create_server

PROJECT_DIR = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="Start the local Memecoin Clipping Agent web dashboard.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically")
    args = parser.parse_args()

    server, _state = create_server(PROJECT_DIR, host=args.host, port=args.port)
    url = f"http://{args.host}:{args.port}/"
    print(f"Memecoin Clipping Agent Dashboard running at {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
