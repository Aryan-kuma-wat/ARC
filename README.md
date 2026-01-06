# ARK (Aryan’s Reasoning Kernel) v3.0

ARK is a modular, voice-controlled, OS-level assistant designed for Windows.

## 🚀 Getting Started

### Prerequisites
- Python 3.8+
- Active Internet Connection (for Google STT)
- [Ollama](https://ollama.com/) (Optional, for Reasoning) with `llama3` pulled.

### Installation
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. **(Optional)** Start Ollama for intelligence:
   ```bash
   ollama serve
   ollama pull llama3
   ```

### Running ARK
- **GUI Mode (Default)**:
  ```bash
  python main.py
  ```
- **Voice Mode (Headless)**:
  ```bash
  python main.py --cli --voice
  ```
  *(Note: In GUI mode, voice is enabled by passing `--voice` usage: `python main.py --voice`)*

## 🧠 Features

### 1. Modern Interface (New in v3.0)
- **GUI**: A sleek, dark-mode `customtkinter` interface.
- **Visual Feedback**: Real-time status indicators (Listening/Processing).
- **Console Log**: Live transcript of all interactions.

### 2. Core OS Control
- **Apps**: "Open Notepad", "Run Calculator"
- **Files**: "Create folder Project X", "Delete file log.txt"
- **System**: "Set volume to 50%", "Mute sound", "Set brightness to 80%"

### 3. Student Mode (New in v3.0)
- **Activation**: "Start Student Mode"
- **Function**: Automatically kills distraction apps (Spotify, Discord, Steam, etc.) found in `modules/student.py`.

### 4. Browser Automation
- **Search**: "Search Google for Quantum Physics"
- **Navigation**: "Open site github.com"
- **Tabs**: "New tab", "Close tab", "Take screenshot"

### 5. Intelligence
- Falls back to **Ollama** for general queries ("Why is the sky blue?").

## 🏗️ System Architecture

### Core Components
- **`main.py`**: Entry point. Detects GUI vs CLI mode.
- **`gui/app.py`**: `customtkinter` main window class running on the main thread.
- **`core/engine.py`**: The "Brain". Matches regex -> Fallback to `modules/reasoning.py`.

### Modules
- `system.py`: App launch, Time.
- `files.py`: File operations.
- `control.py`: Volume/Brightness.
- `browser.py`: Web navigation.
- `student.py`: Distraction blocker (threaded).
- `reasoning.py`: LLM Interface.

## 🛑 Safety
- Destructive actions (Shutdown, Delete) have a `confirmation_required` flag.
