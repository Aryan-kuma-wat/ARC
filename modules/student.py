import psutil
import time
import threading
from modules.registry import CommandRegistry
from utils.logger import logger

class StudentMode:
    _instance = None
    
    def __init__(self):
        self.active = False
        self.blocked_apps = ["spotify", "discord", "steam", "chrome", "firefox"] # Example distractors
        self.monitor_thread = None

    @staticmethod
    def get_instance():
        if StudentMode._instance is None:
            StudentMode._instance = StudentMode()
        return StudentMode._instance

    def start(self):
        if self.active:
            return "Student Mode is already active."
        
        self.active = True
        self.monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self.monitor_thread.start()
        return "Student Mode Activated. Distractions will be terminated."

    def stop(self):
        self.active = False
        return "Student Mode Deactivated."

    def _monitor_loop(self):
        logger.info("Student Mode Monitor Started")
        while self.active:
            for proc in psutil.process_iter(['name']):
                try:
                    if proc.info['name'] and any(app in proc.info['name'].lower() for app in self.blocked_apps):
                        logger.warning(f"Student Mode: Killing {proc.info['name']}")
                        proc.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass
            time.sleep(2) # Check every 2 seconds

# --- Intents ---

@CommandRegistry.register(
    name="start_student_mode",
    patterns=[r"start student mode", r"enable study mode", r"block distractions"],
    description="Activates Student Mode to block distraction apps"
)
def start_student_mode(params):
    return StudentMode.get_instance().start()

@CommandRegistry.register(
    name="stop_student_mode",
    patterns=[r"stop student mode", r"disable study mode"],
    description="Deactivates Student Mode"
)
def stop_student_mode(params):
    return StudentMode.get_instance().stop()
