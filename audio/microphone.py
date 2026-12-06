import sounddevice as sd


class Microphone:
  def __init__(self, sample_rate=16000, channels=1):
    self.sample_rate = sample_rate
    self.channels = channels
    self.chunk_size = 1024
    self.stream = None

  def start(self):
    self.stream = sd.RawInputStream(
      samplerate=self.sample_rate,
      channels=self.channels,
      dtype="int16",
      blocksize=self.chunk_size
    )

    self.stream.start()

  def read(self):
    data, overflowed = self.stream.read(self.chunk_size)
    return bytes(data)

  def stop(self):
    if self.stream is not None:
      self.stream.stop()
      self.stream.close()
      self.stream = None