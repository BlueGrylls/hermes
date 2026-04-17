"""CLI entry point for the hermes-agent A2A adapter."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path


def _setup_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)


def _load_env() -> None:
    try:
        from hermes_cli.env_loader import load_hermes_dotenv
        from hermes_constants import get_hermes_home
        load_hermes_dotenv(hermes_home=get_hermes_home())
    except (ImportError, Exception):
        pass


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start the Hermes A2A server")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind to (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Port (default: 8080)")
    parser.add_argument("--name", default=None, help="Agent name for the Agent Card")
    parser.add_argument("--description", default=None, help="Agent description for the Agent Card")
    return parser.parse_args()


def main() -> None:
    _setup_logging()
    _load_env()

    logger = logging.getLogger(__name__)
    args = _parse_args()

    project_root = str(Path(__file__).resolve().parent.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    logger.info("Starting hermes-agent A2A adapter on %s:%d", args.host, args.port)

    from a2a_adapter.server import A2AServer
    server = A2AServer(host=args.host, port=args.port, name=args.name, description=args.description)

    try:
        asyncio.run(server.start())
    except KeyboardInterrupt:
        logger.info("Shutting down (KeyboardInterrupt)")
    except Exception:
        logger.exception("A2A server crashed")
        sys.exit(1)


if __name__ == "__main__":
    main()
