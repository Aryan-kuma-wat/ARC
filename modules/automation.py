from modules.registry import CommandRegistry
from utils.logger import logger
import webbrowser
import os
import subprocess
import time

# Helper functions for module actions

def open_vscode():
    try:
        if os.name == 'nt':
            os.system("code")
        else:
            subprocess.Popen(["code"])
        return "Opening VS Code."
    except:
        return "Could not open VS Code."

def open_browser_url(url):
    webbrowser.open(url)
    return f"Opening {url}."

def open_folder(path):
    try:
        os.startfile(path)
        return f"Opened {path}."
    except:
        return f"Could not open folder {path}."

# --- Pipelines ---

@CommandRegistry.register(
    name="start_coding_mode",
    patterns=[r"start coding mode", r"coding mode", r"dev mode"],
    description="Activates Coding Mode: VS Code, GitHub, Music"
)
def start_coding_mode(params):
    responses = []
    
    # 1. VS Code
    responses.append(open_vscode())
    time.sleep(1) 
    
    # 2. Browser -> GitHub
    responses.append(open_browser_url("https://github.com"))
    
    # 3. Project Folder (Example: Documents)
    # real user would config this
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    responses.append(open_folder(docs))
    
    # 4. Optional: Music? (Spotify)
    # responses.append(open_spotify())
    
    logger.info("Coding Mode Pipeline Executed")
    return "Coding mode started. VS Code, GitHub, and your documents are ready."

@CommandRegistry.register(
    name="shutdown_workspace",
    patterns=[r"shutdown workspace", r"close everything", r"stop work"],
    description="Closes apps to clean workspace",
    confirmation_required=True
)
def shutdown_workspace(params):
    # DANGEROUS: Kills apps. 
    apps_to_kill = ["Code.exe", "chrome.exe", "spotify.exe", "notepad.exe"]
    killed = []
    for app in apps_to_kill:
        try:
            os.system(f"taskkill /f /im {app}")
            killed.append(app)
        except:
            pass
            
    return f"Workspace cleaned. Closed {len(killed)} applications."

