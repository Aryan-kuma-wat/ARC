# ARC - Desktop Control Chatbot

A real, text-based desktop automation chatbot for Windows that controls your system through natural language commands.

## Features

✅ **Deep Recursive File/Folder Search** - Find files/folders by name alone, no full path needed  
✅ **Unrestricted Application Control** - Open any installed application by name  
✅ **Unrestricted File & Folder Access** - Open any file or folder  
✅ **Unrestricted Website Access** - Open any website in Brave browser  
✅ **Natural Language Understanding** - Flexible command interpretation  
✅ **Smart Priority Resolution** - Searches files/folders FIRST, apps LAST  
✅ **Ambiguity Handling** - Multiple matches? ARC shows a numbered list  
✅ **State Management** - Explicit activation and deactivation  
✅ **No Background Services** - Runs only when explicitly executed  

## Installation

1. **Clone or download** this repository
2. **Ensure Python 3.7+** is installed
3. **Install dependencies**:
   ```bash
   pip install customtkinter
   ```
4. **Install to Windows Search** (Recommended):
   - Right-click `install.bat`
   - Select "Run as administrator"
   - ARC will be added to Start Menu

## Usage

### Starting ARC (Windows Search - Recommended)

**After running install.bat:**

1. Press **Windows key**
2. Type **"ARC"**
3. Press **Enter**
4. ARC window opens instantly!

This is the fastest and most convenient method - no need to navigate to folders.

### Starting ARC (Direct Launch)

**Option 1: Double-click launcher**
- Navigate to `C:\ASHU BCUP\GIT\ARK\`
- Double-click `arc_launcher.pyw`
- GUI window opens (no terminal)

**Option 2: Create desktop shortcut**
1. Right-click on desktop → New → Shortcut
2. Location: `pythonw.exe "C:\ASHU BCUP\GIT\ARK\arc_launcher.pyw"`
3. Name it "ARC"
4. Double-click to launch

**Using the GUI:**
- Type command in input field
- Press Enter to execute
- Result appears below
- Window stays open for next command

### Starting ARC (Terminal Version)

Open a terminal in the ARC directory and run:

```bash
python arc.py
```

Then type `start` to activate it.

### Commands

**Activation:**
```
You: start
ARC: ARC online. Awaiting commands.
```

**Opening Files/Folders by Name (NEW - Deep Search):**
```
You: open passport
ARC: Opening folder 'passport'...

You: open SRM FEES
ARC: Opening folder 'SRM FEES'...

You: open COMP. EXAM
ARC: Found 2 matches for 'COMP. EXAM':
  [1] [Folder] C:\ASHU BCUP\CLASS 11 REFERENCE BOOK\...\COMP. EXAM (exact)
  [2] [Folder] C:\Users\...\Desktop\COMP. EXAM (backup) (exact)
Type the number to open.

You: 1
ARC: Opening folder 'COMP. EXAM'...
```

**Opening Applications:**
```
You: open notepad
ARC: Opening notepad...

You: launch calculator
ARC: Opening calculator...

You: start brave
ARC: Opening brave...
```

**Opening Files & Folders:**
```
You: open desktop
ARC: Opening desktop...

You: open downloads
ARC: Opening downloads...

You: open C:\Users\YourName\Documents\file.pdf
ARC: Opening file...
```

**Opening Websites (requires Brave):**
```
You: open youtube
ARC: Opening youtube in Brave...

You: open google.com
ARC: Opening google.com in Brave...

You: visit https://github.com
ARC: Opening github.com in Brave...
```

**Exiting:**
```
You: exit
ARC: Shutting down. Goodbye.
```

## How It Works

ARC uses a modular architecture:

1. **Intent Parser** - Understands natural language commands
2. **Application Resolver** - Locates installed apps dynamically
3. **File Resolver** - Resolves file and folder paths intelligently with deep search
4. **Website Resolver** - Converts website references to URLs
5. **Executor** - Executes system actions safely

### File/Folder Search

ARC searches for files and folders across **multiple root directories**:

**Search Roots:**
- `C:\Users\<username>\` - Your user profile directory
- `C:\ASHU BCUP\` - Custom data directory

**Search Strategy:**
- Priority locations first (Desktop, Documents, Downloads)
- Then all configured root directories recursively
- Case-insensitive matching
- Exact matches preferred over partial
- Folders preferred over files
- Maximum depth: 10 levels
- Timeout: 15 seconds

This ensures files located anywhere (including outside your user directory) can be found by name alone.

### Application Resolution

ARC finds applications using multiple strategies:
- Built-in Windows applications (calc, notepad, etc.)
- Windows Start Menu shortcuts
- Program Files directories
- System PATH environment variable

### File Resolution

ARC resolves file paths using:
- Common directory keywords (desktop, downloads, documents)
- Absolute paths (C:\Path\To\File)
- Relative paths (from home directory)
- Environment variables (%USERPROFILE%, etc.)

### Website Resolution

ARC opens websites in Brave browser:
- Direct URLs (https://example.com)
- Domains (example.com → https://example.com)
- Common sites (youtube → https://youtube.com)

**Note:** Brave browser must be installed for website functionality.

## Requirements

- **Operating System:** Windows 10/11
- **Python:** 3.7 or higher
- **Brave Browser:** Required for website opening
- **Permissions:** Standard user permissions (no admin required)

## Limitations

- **No global hotkeys** - Must run explicitly
- **No background service** - Exits when you close it
- **No voice input** - Text-based only
- **Brave browser only** - Websites open in Brave exclusively

## Troubleshooting

**ARC can't find an application:**
- Ensure the application is installed
- Try using the full application name
- Check if it appears in the Start Menu

**ARC can't open a file:**
- Verify the path is correct
- Use absolute paths if relative paths don't work
- Ensure the file exists

**ARC can't open websites:**
- Install Brave browser from https://brave.com
- Ensure Brave is in a standard installation location

## Architecture

```
arc.py                  # Main entry point and CLI
├── arc_engine.py       # Core chatbot engine and orchestration
├── intent_parser.py    # Natural language intent classification
├── app_resolver.py     # Application discovery and resolution
├── file_resolver.py    # File and folder path resolution
├── web_resolver.py     # Website URL resolution and Brave integration
└── executor.py         # System action execution
```

## Safety

ARC is designed to be safe:
- No background processes
- No global keyboard hooks
- No startup persistence
- Requires explicit user commands
- Uses standard Windows APIs

## License

This is a personal automation tool. Use at your own discretion.

## Examples

```
You: start
ARC: ARC online. Awaiting commands.

You: open brave
ARC: Opening brave...

You: launch notepad
ARC: Opening notepad...

You: open desktop
ARC: Opening desktop...

You: visit youtube
ARC: Opening youtube in Brave...

You: exit
ARC: Shutting down. Goodbye.
```

---

**ARC** - Your local desktop control chatbot
