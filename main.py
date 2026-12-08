import asyncio
import logging

from core.assistant import Assistant
from tools.desktop import stop_desktop_control


logging.basicConfig(
  level=logging.INFO,
  format=(
    "%(asctime)s | "
    "%(levelname)s | "
    "%(name)s | "
    "%(message)s"
  )
)

logger = logging.getLogger("nino.main")


async def main():
  assistant = Assistant()
  await assistant.run()


if __name__ == "__main__":
  try:
    asyncio.run(main())

  except KeyboardInterrupt:
    print("\nNino stopped.")

  except Exception as e:
    logger.exception("Application error: %s", e)

  finally:
    try:
      stop_desktop_control()

    except Exception as e:
      logger.error("Desktop cleanup failed: %s", e)