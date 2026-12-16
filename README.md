# ARC - Action & Reasoning Core

**Version**: 1.0  
**Status**: Under active development. Not production-ready; Windows-only; see `AGENTS.md` for the security model and its documented limits.

ARC is an intelligent desktop assistant for Windows that executes natural language commands to launch applications, open files/folders, and navigate the web.

## 🚀 Quick Start

### Installation

```bash
cd C:\GIT\ARK
pip install -r requirements.txt
```

### Usage

```bash
python arc.py
```

Then type natural commands:
- `"open chrome"`
- `"find project files"`
- `"youtube"`
- `"exit"` to quit
- `"trace"` shows what the last command planned, ran and verified; `"trace json"` exports it

One-shot mode accepts `--trace` (text report) or `--trace-json` after the command runs, e.g.
`python arc.py --trace open notepad`. Only a `VERIFIED` step was confirmed by OS telemetry;
`ATTEMPTED, NOT VERIFIED` means the command was issued but its outcome could not be confirmed.

## ✨ Features

- **Universal App Launcher**: Open any installed app by name (Win32, UWP, Store apps)
- **Intelligent File Search**: Find files/folders across common directories
- **Web Navigation**: Direct URL opening or search queries
- **Fuzzy Matching**: Understands partial names and typos
- **Dynamic Discovery**: Automatically finds UWP apps without hardcoding

## 🏗️ Architecture

```
arc.py              # Entry point (CLI interface)
arc_engine.py       # Core command processing logic
intent_parser.py    # Natural language intent detection
app_resolver.py     # Application discovery & matching
file_resolver.py    # File/folder search engine
web_resolver.py     # Web URL handling
executor.py         # System command execution
```

**Design Philosophy**: Clean separation of concerns. ARC is an **engine-first** system with zero UI logic in the core.

## 📁 Project Structure

```
C:\GIT\ARK\
├── arc.py                    # Main entry point
├── arc_engine.py             # Core engine
├── app_resolver.py           # App detection
├── file_resolver.py          # File search
├── intent_parser.py          # Intent parsing
├── web_resolver.py           # Web handling
├── executor.py               # Execution layer
├── requirements.txt          # Dependencies
├── arc-v2-ui/                # [FROZEN] UI reference
│   └── FROZEN-README.md      # Why it's frozen
└── README.md                 # This file
```

## 🔧 Global Hotkey Setup

For instant ARC access via keyboard shortcut, see:
- **Windows**: Use the included PowerShell/AutoHotkey scripts (coming soon)
- **Quick Launch**: Pin a shortcut to taskbar or create desktop icon

## 🧪 Testing

Test files are included for development reference:
```bash
python test_app_discovery.py
python test_engine.py
python test_uwp_discovery.py
```

## ⚠️ ARC V2 UI Status

The `arc-v2-ui` folder contains a complete, architecturally sound Electron-based GUI that is **FROZEN** due to an environment-level Electron issue unrelated to the code.

**Current Interface**: CLI (this is the active, production interface)  
**UI**: Frozen for reference, see `arc-v2-ui/FROZEN-README.md`

## 📝 Notes

- ARC V1 engine is **FINAL and STABLE**
- No modifications to core engine planned
- UI work paused intentionally (environment issue)
- Focus: Productivity and usability via CLI

## 🛠️ Requirements

- Python 3.x
- Windows OS
- `thefuzz` (fuzzy matching)

## 📄 License

MIT

---

**ARC is ready to use. Type `python arc.py` to get started.**
