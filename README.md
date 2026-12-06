# Nino AI

Nino is a voice-controlled desktop assistant built with Python and Gemini Live for GNOME Wayland.

## Features

- Real-time voice conversations.
- Customizable personality.
- Open, close and manage applications and windows.
- Control workspaces and monitors.
- Open files and folders and manage startup applications.

## Installation

Requires Ubuntu 26.04, GNOME Shell 50 (Wayland), Python 3, a microphone, speakers and a Gemini API key.

### 1. Install dependencies and clone the project

```bash
sudo apt update
sudo apt install -y git python3 python3-venv libportaudio2 dbus-bin libglib2.0-bin gnome-shell-extension-manager

git clone https://github.com/Baraa256/nino-ai.git
cd nino-ai

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 2. Set up Gemini

Get an API key from [Google AI Studio](https://aistudio.google.com/app/apikey).

Create a `.env` file in the project directory:

```dotenv
GEMINI_API_KEY=YOUR_API_KEY
```

### 3. Install the GNOME extensions

Open Extension Manager:

```bash
extension-manager
```

Search for **Window Calls**, install it and enable it.

Install the included Nino Desktop extension from the project root:

```bash
mkdir -p ~/.local/share/gnome-shell/extensions/nino-desktop@nino-ai
cp extensions/nino-desktop@nino-ai/{metadata.json,extension.js} ~/.local/share/gnome-shell/extensions/nino-desktop@nino-ai/
```

Log out and log back in, then run:

```bash
gnome-extensions enable nino-desktop@nino-ai
```

## Run the project

From the project root:

```bash
source .venv/bin/activate
python main.py
```

Speak into your microphone. Press Ctrl+C to stop.

## Run tests

```bash
python -m unittest discover -s tests -v
```

## Troubleshooting

- Check your session with `echo "$XDG_SESSION_TYPE"` (expected: `wayland`).
- Check enabled extensions with `gnome-extensions list --enabled`.
- Check audio devices with `python -m sounddevice`.
- If Python dependencies are missing, activate the virtual environment and reinstall `requirements.txt`.
- If Gemini returns an authentication or quota error, check your API key and account limits.

## Notes

Run Nino as your normal desktop user, not as root. The GNOME extensions expose desktop controls on your session bus. Nino sends conversation audio and tool results to Gemini, so avoid exposing sensitive information.