import asyncio

from core.assistant import Assistant


async def main():
  assistant = Assistant()
  await assistant.run()


if __name__ == "__main__":
  try:
    asyncio.run(main())

  except KeyboardInterrupt:
    print("\nNino stopped.")

  except Exception as e:
    print("Error:", e)