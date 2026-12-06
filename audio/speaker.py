import sounddevice as sd


class Speaker:
  def __init__(self, sample_rate=24000, channels=1):
    self.sample_rate = sample_rate
    self.channels = channels
    self.stream = None

  def start(self):
    self.stream = sd.RawOutputStream(
      samplerate=self.sample_rate,
      channels=self.channels,
      dtype="int16"
    )

    self.stream.start()

  def play(self, audio):
    self.stream.write(audio)

  def stop(self):
    if self.stream is not None:
      self.stream.stop()
      self.stream.close()
      self.stream = None