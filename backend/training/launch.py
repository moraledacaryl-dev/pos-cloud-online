"""Starts only the isolated, loopback training API."""

import argparse
import asyncio
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    # Windows creates a private loopback socket pair for its event loop.
    # Initialize that OS primitive before installing the application egress guard.
    with asyncio.Runner() as runner:
        runner.get_loop()
        from training.main import create_app

        app = create_app(args.data)
        import uvicorn

        runner.run(uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8430, loop="asyncio", access_log=False)).serve())


if __name__ == "__main__":
    main()
