from modules.registry import CommandRegistry
from utils.logger import logger
import screen_brightness_control as sbc
from ctypes import cast, POINTER
from comtypes import CLSCTX_ALL
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

# Helper for Volume
def _get_volume_control():
    devices = AudioUtilities.GetSpeakers()
    interface = devices.Activate(
        IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))

@CommandRegistry.register(
    name="set_volume",
    patterns=[
        r"set volume to (?P<level>\d+)%?",
        r"volume (?P<level>\d+)%?",
        r"change volume to (?P<level>\d+)"
    ],
    description="Sets system volume to a specific percentage (0-100)"
)
def set_volume(params):
    try:
        level = int(params.get('level', 50))
        level = max(0, min(100, level)) # Clamp
        
        volume = _get_volume_control()
        # pycaw uses scalar 0.0 to 1.0 logic, but SetMasterVolumeLevelScalar is widely supported
        volume.SetMasterVolumeLevelScalar(level / 100, None)
        
        return f"Volume set to {level}%."
    except Exception as e:
        logger.error(f"Volume Error: {e}")
        return "Failed to set volume."

@CommandRegistry.register(
    name="mute_volume",
    patterns=[r"mute volume", r"mute sound", r"silent mode"],
    description="Mutes the system volume"
)
def mute_volume(params):
    try:
        volume = _get_volume_control()
        volume.SetMute(1, None)
        return "System muted."
    except Exception as e:
        logger.error(f"Mute Error: {e}")
        return "Failed to mute."

@CommandRegistry.register(
    name="unmute_volume",
    patterns=[r"unmute volume", r"unmute sound"],
    description="Unmutes the system volume"
)
def unmute_volume(params):
    try:
        volume = _get_volume_control()
        volume.SetMute(0, None)
        return "System unmuted."
    except Exception as e:
        logger.error(f"Unmute Error: {e}")
        return "Failed to unmute."

@CommandRegistry.register(
    name="set_brightness",
    patterns=[
        r"set brightness to (?P<level>\d+)%?",
        r"brightness (?P<level>\d+)%?"
    ],
    description="Sets screen brightness (0-100)"
)
def set_brightness(params):
    try:
        level = int(params.get('level', 50))
        sbc.set_brightness(level)
        return f"Brightness set to {level}%."
    except Exception as e:
        logger.error(f"Brightness Error: {e}")
        return "Failed to set brightness."
