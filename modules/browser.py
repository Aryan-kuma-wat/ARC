import webbrowser
import pyautogui
import time
from modules.registry import CommandRegistry
from utils.logger import logger

# Configuration
BROWSER_PATH = None  # None = Default system browser

@CommandRegistry.register(
    name="search_google",
    patterns=[
        r"search google for (?P<query>.+)",
        r"search for (?P<query>.+)",
        r"google (?P<query>.+)"
    ],
    description="Performs a Google search"
)
def search_google(params):
    query = params.get('query')
    url = f"https://www.google.com/search?q={query}"
    try:
        webbrowser.open(url)
        return f"Searching for {query}."
    except Exception as e:
        logger.error(f"Search Error: {e}")
        return "Failed to perform search."

@CommandRegistry.register(
    name="open_url",
    patterns=[
        r"open site (?P<url>.+)",
        r"go to (?P<url>.+)"
    ],
    description="Opens a specific website"
)
def open_url(params):
    url = params.get('url').strip()
    if not url.startswith("http"):
        url = "https://" + url
    try:
        webbrowser.open(url)
        return f"Opening {url}."
    except Exception as e:
        logger.error(f"Open URL Error: {e}")
        return "Failed to open URL."

# --- Tab Management (Simulated Input) ---
# Note: These blind-fire keys. Context matters.

@CommandRegistry.register(
    name="new_tab",
    patterns=[r"new tab", r"open new tab"],
    description="Simulates Ctrl+T to open a new browser tab"
)
def new_tab(params):
    try:
        pyautogui.hotkey('ctrl', 't')
        return "Opened new tab."
    except Exception as e:
        return "Failed to open tab."

@CommandRegistry.register(
    name="close_tab",
    patterns=[r"close (?:this )?tab", r"close page"],
    description="Simulates Ctrl+W to close current tab"
)
def close_tab(params):
    try:
        pyautogui.hotkey('ctrl', 'w')
        return "Closed tab."
    except Exception as e:
        return "Failed to close tab."

@CommandRegistry.register(
    name="screenshot",
    patterns=[r"take (?:a )?screenshot", r"capture screen"],
    description="Takes a screenshot and saves it"
)
def take_screenshot(params):
    try:
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        filename = f"screenshot_{timestamp}.png"
        pyautogui.screenshot(filename)
        return f"Screenshot saved as {filename}"
    except Exception as e:
        logger.error(f"Screenshot Error: {e}")
        return "Failed to take screenshot."
