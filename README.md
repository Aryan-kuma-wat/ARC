# ARC - Action & Reasoning Core (V1)

**Status: Engine-Only, Terminal Interface**

## What is ARC?

ARC is a command-driven desktop automation system for Windows that allows you to open files, folders, applications, and websites using natural language commands.

## Features

✅ **Deep File/Folder Search** - Recursively searches:
  - `C:\Users\<username>\` 
  - `C:\ASHU BCUP\`

✅ **Application Launching** - Automatically finds and launches installed apps

✅ **Website Opening** - Opens URLs in Brave browser

✅ **Smart Resolution** - Priority order:
  1. Files/folders (exact name match first)
  2. Explicit paths
  3. Websites
  4. Applications

## Installation

```bash
cd "C:\ASHU BCUP\GIT\ARK"
pip install -r requirements.txt
```

## Usage

### Terminal Mode

```bash
python arc.py
```

### Commands

```
open desktop              → Opens Desktop folder
open passport             → Searches and lists all passport files/folders
2                         → Selects item #2 from previous list
open notepad              → Launches Notepad
open youtube              → Opens YouTube in Brave
exit                      → Quits ARC
```

## How It Works

1. **Intent Parser** - Classifies commands (OPEN_TARGET, OPEN_APP, etc.)
2. **Resolvers** - Find files, apps, or websites
   - File Resolver: Multi-root recursive search
   - App Resolver: Start Menu, Program Files, PATH
   - Web Resolver: URL handling + common sites
3. **Executor** - Opens the resolved target using `os.startfile()` or `subprocess`

## Project Structure

```
arc.py                 - Terminal interface (ENTRY POINT)
arc_engine.py          - Core command processing
intent_parser.py       - Command classification
file_resolver.py       - File/folder search (multi-root, recursive)
app_resolver.py        - Application discovery
web_resolver.py        - Website resolution
executor.py            - System action execution
requirements.txt       - Python dependencies (none - stdlib only)
```

## Core Engine API

```python
from arc_engine import ArcEngine

engine = ArcEngine()
engine.state = ArcEngine.STATE_ACTIVE

result = engine.process_command("open passport")
print(result)  # Shows matches or opens file
```

## Search Configuration

**File Resolver** searches these roots:
- `C:\Users\<username>\` (user home)
- `C:\ASHU BCUP\` (custom data directory)

**Priority folders** (searched first):
- Desktop
- Documents  
- Downloads
- Pictures
- Videos

**Skipped directories** (performance):
- AppData, ProgramData, Windows, node_modules, .git, etc.

## Troubleshooting

**"Could not find '<file>'"**
- File may not be in search roots
- Check file actually exists
- Search timeout (15 seconds) may have been reached

**Application not found**
- Ensure app is installed
- Check it has Start Menu shortcut or is in Program Files

**Website doesn't open**
- Requires Brave browser installed
- Install from brave.com

## Development

**No external dependencies** - Uses Python standard library only.

**Tested on:** Windows 10/11, Python 3.8+

## Version

**V1 - Engine Only**
- Pure terminal interface
- No GUI
- Stable core logic
- Rock-solid foundation

---

**Note:** This is the stable V1 release. GUI will be added in future versions with proper architecture.
