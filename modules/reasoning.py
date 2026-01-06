import ollama
from utils.logger import logger

class ReasoningEngine:
    def __init__(self, model="llama3"):
        self.model = model
        self.available = self._check_availability()
        
    def _check_availability(self):
        try:
            # Simple check or presume true until failure
            # ollama.list() would confirm connection
            ollama.list() 
            return True
        except Exception:
            logger.warning("Ollama (Reasoning Engine) is not reachable via API. Check your Ollama installation.")
            return False

    def ask(self, query: str):
        if not self.available:
            return "My reasoning center is currently offline."
        
        logger.info(f"Reasoning about: {query}")
        
        system_prompt = (
            "You are ARK, an intelligent system assistant. "
            "You are answering a user's query about their computer or general knowledge. "
            "Keep answers concise, direct, and professional. "
            "Do not start with 'Here is the answer'. Just answer."
        )
        
        try:
            response = ollama.chat(model=self.model, messages=[
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': query},
            ])
            
            content = response['message']['content']
            return content
        except Exception as e:
            logger.error(f"Reasoning Error: {e}")
            return "I encountered an error while thinking."

# Global instance
reasoner = ReasoningEngine()
