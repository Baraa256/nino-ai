# Nino AI

Nino is a voice-controlled desktop assistant built with Python and Gemini Live for GNOME Wayland.

## Features

- Real-time voice conversations.
- Customizable personality.
- Open, close and manage applications and windows.
- Control workspaces and monitors.
- Open files and folders and manage startup applications.
- Control mouse movement, clicking, dragging and scrolling.
- Control keyboard input, shortcuts and text typing.
- Secure Wayland desktop control with permission handling, window focus checks and emergency stop.

## Installation

Requires Ubuntu 26.04, GNOME Shell 50 (Wayland), Python 3, a microphone, speakers and a Gemini API key.

### 1. Install dependencies and clone the project

```bash
sudo apt update
sudo apt install -y git python3 python3-venv libportaudio2 dbus-bin libglib2.0-bin gnome-shell-extension-manager build-essential pkg-config libei-dev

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

### 4. Compile the native input backend

From the project root, compile the C backend used for mouse and keyboard control:

```bash
gcc tools/native/input.c -o tools/native/input $(pkg-config --cflags --libs libei-1.0) -lm
```

Repeat this step whenever the native source changes.

## Run the project

From the project root:

```bash
source .venv/bin/activate
python main.py
```

Speak into your microphone. Grant desktop control permission when GNOME requests it. Press Ctrl+C to stop.

## Run tests

Activate the virtual environment from the project root:

```bash
source .venv/bin/activate
```

### Application tests

```bash
python -m unittest discover -s tests -p test_applications.py -v
```

### Desktop tests

```bash
python -m unittest discover -s tests -p test_desktop.py -v
```

### All tests

```bash
python -m unittest discover -s tests -v
```

### Optional live desktop tests

```bash
NINO_TEST_LIVE=1 python -m unittest discover -s tests -p test_desktop.py -v
```

To also test real mouse and keyboard input:

```bash
sudo apt install -y python3-tk
NINO_TEST_INPUT=1 python -m unittest discover -s tests -p test_desktop.py -v
```

Live tests require GNOME desktop control permission. Do not use the mouse or keyboard during input tests, except to grant permission or focus the disposable test window. Live tests are skipped by default.

## Troubleshooting

- Check your session with `echo "$XDG_SESSION_TYPE"` (expected: `wayland`).
- Check enabled extensions with `gnome-extensions list --enabled`.
- Check audio devices with `python -m sounddevice`.
- If Python dependencies are missing, activate the virtual environment and reinstall `requirements.txt`.
- If desktop control fails, check portal permission and recompile the native input backend.
- If Gemini returns an authentication or quota error, check your API key and account limits.

## Notes

Run Nino as your normal desktop user, not as root. Do not commit your `.env` file or the compiled `tools/native/input` executable. Nino sends conversation audio and tool results to Gemini, so avoid exposing sensitive information. Application closing preserves native unsaved-work warnings.
