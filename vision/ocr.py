"""On-demand, bounded local OCR. Boxes use original capture pixel coordinates."""
import hashlib
import math
import os
import subprocess
import threading
import time
import unicodedata
from collections import OrderedDict
from io import BytesIO

from PIL import Image

from .config import (
  OCR_DEFAULT_LANGUAGE, OCR_DEFAULT_PSM, OCR_MIN_CONFIDENCE,
  OCR_TIMEOUT, OCR_CACHE_SIZE, OCR_CACHE_TTL, OCR_MAX_PIXELS
)
from .exceptions import OCRError, OCRTimeoutError, OCRBusyError
from .models import Rectangle, OCRWord, OCRMatch, OCRResult


def validate_ocr_options(language, psm, min_confidence, timeout):
  if language not in ("eng", "ara", "eng+ara", "ara+eng"):
    raise ValueError("Unsupported OCR language")
  
  if type(psm) is not int or psm not in (3, 6, 7, 11):
    raise ValueError("Unsupported OCR page segmentation mode")
  
  for value, low, high in ((min_confidence, 0, 100), (timeout, 0.1, 30)):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
      raise ValueError("Invalid OCR confidence or timeout")


def prepare_ocr_image(image, region=None):
  if not isinstance(image, Image.Image):
    raise ValueError("Expected Pillow image")
  
  if region is None:
    region = (0, 0, image.width, image.height)
  
  if not isinstance(region, (tuple, list)) or len(region) != 4:
    raise ValueError("Expected x, y, width, height")
  
  bounds = Rectangle(*region)
  
  if bounds.x < 0 or bounds.y < 0 or bounds.right > image.width or bounds.bottom > image.height:
    raise ValueError("OCR region outside image")
  
  if bounds.width * bounds.height > OCR_MAX_PIXELS:
    raise ValueError("OCR region too large; select a smaller region")
  
  if bounds.width < 3 or bounds.height < 3:
    raise ValueError("OCR region too small")
  
  return image.crop((bounds.x, bounds.y, bounds.right, bounds.bottom)).convert("L"), bounds


def parse_tsv(tsv, region, min_confidence):
  words = []
  rows = tsv.splitlines()

  if not rows or rows[0].split("\t")[:12] != ["level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width", "height", "conf", "text"]:
    raise OCRError("Invalid OCR output")
  
  for row in rows[1:]:
    fields = row.split("\t", 11)
  
    if len(fields) != 12 or fields[0] != "5" or not fields[11].strip():
      continue
  
    try:
      x, y, w, h = map(int, fields[6:10])
      confidence = float(fields[10])
      line = tuple(map(int, fields[1:5]))
      word_index = int(fields[5])
    
    except ValueError:
      continue
    
    if not math.isfinite(confidence) or not min_confidence <= confidence <= 100:
      continue
    
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x+w > region.width or y+h > region.height:
      continue
    
    words.append(OCRWord(fields[11].strip(), confidence,
                         Rectangle(region.x+x, region.y+y, w, h), line, word_index))
  return tuple(words)


def run_tesseract(image, language, psm, timeout):
  with BytesIO() as buffer:
    image.save(buffer, format="PNG", compress_level=1)
    data = buffer.getvalue()
 
  env = dict(os.environ, OMP_THREAD_LIMIT="1")
 
  try:
    result = subprocess.run(
      ["tesseract", "stdin", "stdout", "-l", language, "--psm", str(psm), "tsv"],
      input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
      timeout=timeout, check=True, env=env
    )
  
  except subprocess.TimeoutExpired as error:
    raise OCRTimeoutError("OCR subprocess timed out") from error
  
  except FileNotFoundError as error:
    raise OCRError("Tesseract is not installed") from error
  
  except (subprocess.CalledProcessError, OSError) as error:
    raise OCRError("Tesseract failed; check language installation") from error
  
  return result.stdout.decode("utf-8", errors="replace")


def find_text(result, query, *, case_sensitive=False):
  """Find exact contiguous word sequences within one OCR line."""
  if not isinstance(query, str) or not query.strip() or len(query) > 500:
    raise ValueError("Invalid search text")
  
  def normalize(text):
    text = unicodedata.normalize("NFC", text)
    return text if case_sensitive else text.casefold()
  
  tokens = normalize(query).split()
  lines = {}
  
  for word in result.words:
    lines.setdefault(word.line, []).append(word)
  
  matches = []
  
  for line in lines.values():
    for i in range(len(line)-len(tokens)+1):
  
      group = line[i:i+len(tokens)]
  
      if any(b.word_index != a.word_index + 1 for a, b in zip(group, group[1:])):
        continue
  
      if [normalize(word.text) for word in group] != tokens:
        continue
  
      x = min(word.bounds.x for word in group)
      y = min(word.bounds.y for word in group)
      right = max(word.bounds.right for word in group)
      bottom = max(word.bounds.bottom for word in group)
      matches.append(OCRMatch(" ".join(word.text for word in group),
                              Rectangle(x, y, right-x, bottom-y),
                              min(word.confidence for word in group)))
  
  return tuple(matches)


class OCREngine:
  """One session-owned engine; one active recognition, exact bounded cache."""
  def __init__(self):
    self._job = threading.Lock()
    self._state = threading.Lock()
    self._cache = OrderedDict()
    self._generation = 0
    self._source = None

  def reset(self):
    with self._state:
      self._generation += 1
      self._cache.clear()
      self._source = None

  def recognize(self, frame, region=None, language=OCR_DEFAULT_LANGUAGE,
                psm=OCR_DEFAULT_PSM, min_confidence=OCR_MIN_CONFIDENCE,
                timeout=OCR_TIMEOUT):
    
    validate_ocr_options(language, psm, min_confidence, timeout)
    
    if not self._job.acquire(blocking=False):
      raise OCRBusyError("Another OCR operation is running")
    
    started = time.monotonic()
    
    try:
      with self._state:
        source = (frame.session_handle, frame.node_id)
        
        if source != self._source:
          self._cache.clear()
          self._source = source
        
        generation = self._generation
      
      image, bounds = prepare_ocr_image(frame.image, region)
      digest = hashlib.sha256(image.tobytes()).digest()
      key = (source, image.size, frame.image.size, bounds, language, psm, min_confidence, digest)
      
      with self._state:
        if generation != self._generation:
          raise OCRError("OCR session was reset")
      
        now = time.monotonic()
      
        for old_key, (stamp, _) in list(self._cache.items()):
          if now - stamp >= OCR_CACHE_TTL:
            del self._cache[old_key]
      
        entry = self._cache.get(key)
      
        if entry is not None:
          self._cache.move_to_end(key)
      
      cached = entry is not None
      if cached:
        words = entry[1]
      else:
        remaining = timeout - (time.monotonic() - started)
      
        if remaining <= 0:
          raise OCRTimeoutError("OCR preparation exceeded deadline")
      
        words = parse_tsv(run_tesseract(image, language, psm, remaining), bounds, min_confidence)
      with self._state:
        if generation != self._generation:
          raise OCRError("OCR session was reset")
      
        if time.monotonic() - started > timeout:
          raise OCRTimeoutError("OCR deadline exceeded")
      
        if not cached:
          self._cache[key] = (time.monotonic(), words)
      
          while len(self._cache) > OCR_CACHE_SIZE:
            self._cache.popitem(last=False)
      
      return OCRResult(frame.frame_id, frame.node_id, frame.session_handle,
                       frame.monotonic_timestamp, frame.image.width, frame.image.height,
                       bounds, language, words, cached, (time.monotonic()-started)*1000)
    finally:
      self._job.release()
