import asyncio

from audio.microphone import Microphone
from audio.speaker import Speaker
from core.gemini_live import GeminiLive


class Assistant:
  def __init__(self):
    self.microphone = Microphone()
    self.speaker = Speaker()
    self.gemini = GeminiLive()
    self.audio_queue = asyncio.Queue()

  async def send_audio(self, session):
    while True:
      audio = await asyncio.to_thread(
        self.microphone.read
      )

      await self.gemini.send_audio(session, audio)

  async def receive_audio(self, session):
    await self.gemini.receive_audio(
      session,
      self.audio_queue
    )

  async def play_audio(self):
    while True:
      audio = await self.audio_queue.get()

      await asyncio.to_thread(
        self.speaker.play,
        audio
      )

  async def handle_session(self, session):
    self.audio_queue = asyncio.Queue(maxsize=100)

    try:
      self.microphone.start()
      self.speaker.start()

      print("Nino is listening...")

      async with asyncio.TaskGroup() as group:
        group.create_task(self.send_audio(session))
        group.create_task(self.receive_audio(session))
        group.create_task(self.play_audio())

    finally:
      self.microphone.stop()
      self.speaker.stop()

  async def run(self):
    await self.gemini.run(self.handle_session)