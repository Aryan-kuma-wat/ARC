import sys
from core.config import Config
from core.engine import ArkEngine
from utils.logger import logger
from colorama import Fore, Style

# Import modules to register intents
import modules.system
import modules.files
import modules.control
import modules.browser
import modules.student
import modules.automation

def main():
    print(Style.BRIGHT + Fore.CYAN + "==========================================")
    print(f"       {Config.SYSTEM_NAME} - Text Interface")
    print("       Initializing System...")
    print("==========================================" + Style.RESET_ALL)
    
    engine = ArkEngine()
    
    # Launch GUI (Text-Only Mode)
    from gui.app import ArkGUI
    app = ArkGUI(engine=engine)
    app.mainloop()

if __name__ == "__main__":
    main()
