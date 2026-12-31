from __future__ import annotations

import asyncio
import logging
import signal
import sys

from .server import Proxy
from .settings import Settings


async def serve(settings: Settings) -> None:
    proxy = Proxy(settings, logging.getLogger("evengate"))
    task = asyncio.current_task()
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    except NotImplementedError:  # Windows
        pass
    try:
        await proxy.start()
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        pass
    finally:
        await proxy.stop()


def main() -> None:
    try:
        settings = Settings.from_env()
    except ValueError as mistake:
        sys.exit(f"Wrong setting: {mistake}")
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in settings.unknown:
        logging.getLogger("evengate").warning("%s is not a setting of this proxy and is ignored", name)
    try:
        asyncio.run(serve(settings))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
