import os

class Config:
    SYSTEM_NAME = "ARC" # A Personal Action & Reasoning Core
    WAKE_WORD = "arc"
    
    # Path Configuration
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    LOG_DIR = os.path.join(BASE_DIR, 'logs')
    
    # Voice Settings
    VOICE_RATE = 170
    VOICE_VOLUME = 1.0
    
    # Security
    REQUIRE_CONFIRMATION_FOR_DESTRUCTIVE_ACTIONS = True
    
    @staticmethod
    def ensure_dirs():
        if not os.path.exists(Config.LOG_DIR):
            os.makedirs(Config.LOG_DIR)

# Initialize
Config.ensure_dirs()
