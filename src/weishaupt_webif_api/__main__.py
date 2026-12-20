"""Command line interface for the Weishaupt WebIF API."""

import argparse
import asyncio
import contextlib
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from .api import WebifConnection
from .const import ColoredFormatter

if TYPE_CHECKING:
    from collections.abc import Sequence


async def _main(args: argparse.Namespace) -> None:
    storage_path = Path(args.path) if args.path else Path.cwd()
    await asyncio.to_thread(storage_path.mkdir, parents=True, exist_ok=True)

    logger = logging.getLogger("weishaupt_webif_api")
    log_level = logging.DEBUG if args.debug else logging.INFO
    logger.setLevel(log_level)

    sh = logging.StreamHandler()
    sh.setFormatter(ColoredFormatter())

    log_file = storage_path / "weishaupt_webif_api.log"
    fh = await asyncio.to_thread(logging.FileHandler, str(log_file))
    fh.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"),
    )

    added_handlers: tuple[logging.Handler, ...] = (sh, fh)
    for handler in added_handlers:
        logger.addHandler(handler)

    try:
        logger.info("Starting Weishaupt WebIF API monitor for %s...", args.ip)
        async with WebifConnection(
            args.ip,
            args.user,
            args.password,
            request_delay=args.request_delay,
            cooldown_delay=args.cooldown_delay,
            storage_path=storage_path,
            normalized=args.normalized,
            stack_requests=args.stack_requests,
        ) as con:
            try:
                force_rediscover = bool(args.rediscover)
                while True:
                    try:
                        if args.mock:
                            data = await con.update_all_mock()
                        else:
                            data = await con.update_all(
                                force_rediscover=force_rediscover,
                            )
                            force_rediscover = False
                        summary = ", ".join(
                            [f"[{cat}]: {len(vals)}" for cat, vals in data.items()],
                        )
                        logger.info(
                            "Update Success: %s. Next check in %ds.",
                            summary,
                            args.interval,
                        )
                        await asyncio.sleep(args.interval)
                    except asyncio.CancelledError, KeyboardInterrupt:
                        raise
                    except Exception as err:  # noqa: BLE001
                        logger.error(  # noqa: TRY400
                            "Update failed: %s. Retrying in %ds...",
                            err,
                            args.retry_interval,
                        )
                        await asyncio.sleep(args.retry_interval)
            except asyncio.CancelledError, KeyboardInterrupt:
                pass
            except Exception as err:  # noqa: BLE001
                logger.critical("Monitor encountered an error: %s", err)
            finally:
                logger.info("--- Final Communication Statistics ---")
                for key, value in con.stats.items():
                    logger.info("%-20s: %s", key, value)
    finally:
        for handler in added_handlers:
            logger.removeHandler(handler)
            handler.close()


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Weishaupt WebIF API CLI. Provide credentials via --ip/--user/--password "
            "flags, all three positional arguments, or WEISHAUPT_IP / WEISHAUPT_USER "
            "/ WEISHAUPT_PASSWORD environment variables (omit all when using --mock)."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "ip_pos",
        metavar="ip",
        nargs="?",
        default=None,
        help="IP address of the Weishaupt module (positional)",
    )
    parser.add_argument(
        "user_pos",
        metavar="user",
        nargs="?",
        default=None,
        help="Login username (positional)",
    )
    parser.add_argument(
        "password_pos",
        metavar="password",
        nargs="?",
        default=None,
        help="Login password (positional)",
    )
    parser.add_argument(
        "--ip",
        dest="ip",
        default=None,
        help="IP address of the Weishaupt module (env: WEISHAUPT_IP)",
    )
    parser.add_argument(
        "--user",
        dest="user",
        default=None,
        help="Login username (env: WEISHAUPT_USER)",
    )
    parser.add_argument(
        "--password",
        dest="password",
        default=None,
        help="Login password (env: WEISHAUPT_PASSWORD)",
    )
    parser.add_argument(
        "--path",
        help="Directory to store logs and state files (defaults to execution folder)",
        default=None,
    )
    parser.add_argument(
        "--interval",
        type=int,
        help="Polling interval in seconds (default: 300)",
        default=300,
    )
    parser.add_argument(
        "--retry-interval",
        type=int,
        help="Retry interval after failure in seconds",
        default=60,
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        help="Internal breather delay between requests in seconds",
        default=60.0,
    )
    parser.add_argument(
        "--cooldown-delay",
        type=float,
        help="Internal cooldown penalty after failure in seconds",
        default=300.0,
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use mock data for development without polling the device",
    )
    parser.add_argument(
        "--rediscover",
        action="store_true",
        help="Force fresh token and stack-code discovery on startup",
    )
    parser.add_argument(
        "--normalized",
        action="store_true",
        help=(
            "Return normalized English category and parameter names instead of "
            "legacy German WebIF names"
        ),
    )
    parser.add_argument(
        "--stack-requests",
        action="store_true",
        help="Combine multiple non-heat_pump categories into one stacked request",
    )
    return parser


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and validate CLI arguments."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    args.ip = args.ip or args.ip_pos or os.environ.get("WEISHAUPT_IP")
    args.user = args.user or args.user_pos or os.environ.get("WEISHAUPT_USER")
    args.password = (
        args.password or args.password_pos or os.environ.get("WEISHAUPT_PASSWORD")
    )

    if args.mock:
        args.ip = args.ip or "mock"
        args.user = args.user or "mock"
        args.password = args.password or "mock"
    elif not all((args.ip, args.user, args.password)):
        parser.error(
            "IP, user, and password must be provided via flags "
            "(--ip/--user/--password), positional arguments, or environment "
            "variables.",
        )

    return args


def main(argv: Sequence[str] | None = None) -> None:
    """Sync wrapper for the entry point."""
    args = _parse_args(argv)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main(args))


if __name__ == "__main__":
    main()
