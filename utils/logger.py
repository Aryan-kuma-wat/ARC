import logging
import os
import sys
from colorama import Fore, Style, init

# Initialize colorama
init(autoreset=True)

from core.config import Config

class ARKLogger:
    _instance = None
    
    @staticmethod
    def get_logger(name="ARK"):
        if ARKLogger._instance is None:
            ARKLogger._setup(name)
        return logging.getLogger(name)

    @staticmethod
    def _setup(name):
        logger = logging.getLogger(name)
        logger.setLevel(logging.DEBUG)
        
        # File Handler
        log_file = os.path.join(Config.LOG_DIR, 'ark_system.log')
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)
        file_formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        file_handler.setFormatter(file_formatter)
        
        # Console Handler (Custom colored)
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(ColoredFormatter())
        
        logger.addHandler(file_handler)
        logger.addHandler(console_handler)
        ARKLogger._instance = logger

class ColoredFormatter(logging.Formatter):
    FORMATS = {
        logging.DEBUG: Fore.CYAN + "DEBUG: " + Style.RESET_ALL + "%(message)s",
        logging.INFO: Fore.GREEN + "ARK: " + Style.RESET_ALL + "%(message)s",
        logging.WARNING: Fore.YELLOW + "WARNING: " + Style.RESET_ALL + "%(message)s",
        logging.ERROR: Fore.RED + "ERROR: " + Style.RESET_ALL + "%(message)s",
        logging.CRITICAL: Fore.RED + Style.BRIGHT + "CRITICAL: " + Style.RESET_ALL + "%(message)s"
    }

    def format(self, record):
        log_fmt = self.FORMATS.get(record.levelno)
        formatter = logging.Formatter(log_fmt)
        return formatter.format(record)

logger = ARKLogger.get_logger()
