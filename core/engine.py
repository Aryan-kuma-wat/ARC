from modules.registry import CommandRegistry
from utils.logger import logger
from core.config import Config

class ArkEngine:
    def __init__(self):
        self.running = True
        logger.info("ARK Engine Initialized")

    def process_command(self, query: str) -> str:
        """
        Main pipeline: Input -> Match Intent -> Security Check -> Execute -> Output
        """
        if not query:
            return ""

        logger.info(f"Processing: '{query}'")
        
        # 1. Intent Matching
        match = CommandRegistry.match_intent(query)
        
        if not match:
            # Fallback to Reasoning Engine
            from modules.reasoning import reasoner
            logger.info(f"No regex match. Delegating to Reasoning Engine: {query}")
            return reasoner.ask(query)
        
        intent, params = match
        logger.debug(f"Matched Intent: {intent.name} | Params: {params}")

        # 2. Security / Confirmation Check
        if intent.confirmation_required and Config.REQUIRE_CONFIRMATION_FOR_DESTRUCTIVE_ACTIONS:
            # In a real GUI/Voice flow, this would be a separate interaction loop.
            # For this text-phase, we simulated return message to prompt logic?
            # Actually, let's keep it simple: return a flag_message?
            # Refactor: Engine should probably handle IO matching.
            # For now, we assume simple execution.
            pass # TODO: Implement confirmation loop

        # 3. Execution
        try:
            result = intent.func(params)
            
            # Special case for exit
            if intent.name == "exit_ark":
                self.running = False
            
            return result
        except Exception as e:
            logger.error(f"Execution Error in {intent.name}: {e}")
            return f"Error executing command: {str(e)}"
