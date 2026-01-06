import os
import shutil
from modules.registry import CommandRegistry
from utils.logger import logger

@CommandRegistry.register(
    name="create_folder",
    patterns=[r"create (?:a )?folder (?:named )?(?P<name>[\w\s]+)", r"make directory (?P<name>[\w\s]+)"],
    description="Creates a new folder in the current working directory",
    confirmation_required=False
)
def create_folder(params):
    name = params.get('name').strip()
    try:
        os.makedirs(name, exist_ok=True)
        return f"Created folder: {name}"
    except Exception as e:
        logger.error(f"Error creating folder: {e}")
        return f"Failed to create folder."

@CommandRegistry.register(
    name="delete_file",
    patterns=[r"delete (?:the )?file (?P<name>[\w\s\.]+)", r"remove file (?P<name>[\w\s\.]+)"],
    description="Deletes a file",
    confirmation_required=True
)
def delete_file(params):
    name = params.get('name').strip()
    if os.path.exists(name):
        try:
            os.remove(name)
            return f"Deleted {name}."
        except Exception as e:
            return f"Could not delete {name}: {e}"
    else:
        return f"File {name} not found."
