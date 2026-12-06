from datetime import datetime


GET_CURRENT_TIME = {
  "name": "get_current_time",
  "description": "Get the current local system date and time.",
  "parameters": {
    "type": "OBJECT",
    "properties": {}
  }
}

def get_current_time():
  now = datetime.now().astimezone()

  return {
    "date": now.strftime("%Y-%m-%d"),
    "time": now.strftime("%H:%M:%S"),
    "timezone": now.strftime("%Z")
  }