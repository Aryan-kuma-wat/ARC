import os
import subprocess
import psutil
import datetime
from modules.registry import CommandRegistry
from utils.logger import logger

# --- System Information ---

@CommandRegistry.register(
    name="get_time",
    patterns=[r"what time is it", r"current time", r"tell me the time"],
    description="Returns the current local time"
)
def get_time(params):
    now = datetime.datetime.now().strftime("%I:%M %p")
    return f"It is currently {now}."

@CommandRegistry.register(
    name="get_date",
    patterns=[r"what is the date", r"what's today's date", r"current date"],
    description="Returns the current date"
)
def get_date(params):
    today = datetime.datetime.now().strftime("%A, %B %d, %Y")
    return f"Today is {today}."

@CommandRegistry.register(
    name="system_status",
    patterns=[r"system status", r"how are you doing", r"cpu usage", r"battery status"],
    description="Returns CPU and Battery info"
)
def get_system_status(params):
    cpu = psutil.cpu_percent()
    memory = psutil.virtual_memory().percent
    battery = psutil.sensors_battery()
    
    status = f"CPU usage is at {cpu}%. Memory usage is at {memory}%."
    if battery:
        status += f" Battery is at {battery.percent}%"
        status += " and charging." if battery.power_plugged else "."
    
    return status

# --- Application Management ---

# Simple mapping for Windows
APP_PATHS = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "explorer": "explorer.exe",
    "chrome": "chrome.exe",  # May need full path often, but start can handle it if in PATH
    "spotify": "spotify.exe",
    "code": "code"
}

@CommandRegistry.register(
    name="open_app",
    patterns=[r"open (?P<app_name>\w+)", r"start (?P<app_name>\w+)", r"launch (?P<app_name>\w+)"],
    description="Opens a specified application",
    confirmation_required=False
)
def open_app(params):
    app_name = params.get('app_name').lower()
    
    target = APP_PATHS.get(app_name, app_name) # Default to trying the name itself
    
    try:
        # os.startfile is Windows specific and very useful for "launching" things
        if os.name == 'nt':
            logger.info(f"Attempting to launch: {target}")
            # Try specific map first, then generic
            os.startfile(target) 
            return f"Opening {app_name}."
        else:
            # Linux/Mac fallback (generic)
            subprocess.Popen([target])
            return f"Opening {app_name}."
    except Exception as e:
        logger.error(f"Failed to open {app_name}: {e}")
        return f"I couldn't find an application named {app_name}."

# --- Security & Power ---

@CommandRegistry.register(
    name="start_ark",
    patterns=[r"start", r"online",r"system online"],
    description="Startup confirmation"
)
def start_ark(params):
    return "ARK online. Awaiting commands."

@CommandRegistry.register(
    name="exit_ark",
    patterns=[r"exit", r"shutdown", r"stop", r"terminate"],
    description="Stops the ARK process",
    confirmation_required=True
)
def exit_ark(params):
    return "Shutting down ARK."

