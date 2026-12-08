import os
import asyncio

from google import genai
from dotenv import load_dotenv
from google.genai import types
from pathlib import Path
from tools.registry import ToolRegistry
from tools.system import (
  get_current_time,
  GET_CURRENT_TIME
)
from tools.applications import register_application_tools
from tools.desktop import register_desktop_tools

load_dotenv()

class GeminiLive:
  def __init__(self):
    self.client = genai.Client(
      api_key=os.environ["GEMINI_API_KEY"],
      http_options={"api_version": "v1beta"}
    )

    self.model = "gemini-3.8-live"

    self.prompt = Path(__file__).with_name(
      "prompt.txt"
    ).read_text(encoding="utf-8")

    self.registry = ToolRegistry()

    self.registry.register(
      get_current_time,
      GET_CURRENT_TIME
    )

    register_application_tools(self.registry)
    register_desktop_tools(self.registry)
      
    self.config = {
      "response_modalities": ["AUDIO"],
      "system_instruction": self.prompt,
      "speech_config": {
        "voice_config": {
          "prebuilt_voice_config": {
            "voice_name": "Kore"
          }
        }
      },
      "tools": [
        {
          "function_declarations":
            self.registry.get_declarations()
        }
      ]
    }

  async def run(self, handler):
    for attempt in range(5):
      try:
        async with self.client.aio.live.connect(
          model=self.model,
          config=self.config
        ) as session:
          print("Connected to Gemini Live")
          await handler(session)

        return

      except Exception as e:
        print("Connection error:", e)

        if attempt == 4:
          raise

        delay = 2 ** attempt
        print(f"Reconnecting in {delay} seconds...")
        await asyncio.sleep(delay)

  async def send_audio(self, session, audio):
    await session.send_realtime_input(
      audio=types.Blob(
        data=audio,
        mime_type="audio/pcm;rate=16000"
      )
    )

  async def receive_audio(self, session, queue):
    while True:
      async for response in session.receive():
        content = response.server_content

        if content and content.interrupted:
          while not queue.empty():
            queue.get_nowait()

          print("Interrupted")

        if response.tool_call:
          await self.handle_tool_call(
            session,
            response.tool_call
          )

        if response.data:
          if not (content and content.interrupted):
            await queue.put(response.data)

  async def handle_tool_call(self, session, tool_call):
    responses = []

    for call in tool_call.function_calls:
      name = call.name
      args = dict(call.args or {})

      print("Executing:", name)

      result = await asyncio.to_thread(
        self.registry.execute,
        name,
        args
      )

      print("Result:", result)

      responses.append(
        types.FunctionResponse(
          id=call.id,
          name=name,
          response=result
        )
      )

    if responses:
      await session.send_tool_response(
        function_responses=responses
      )