import customtkinter as ctk
import threading
import time
import sys
from core.config import Config
from utils.logger import logger

class ArkGUI(ctk.CTk):
    def __init__(self, engine):
        super().__init__()
        
        self.engine = engine
        self.running = True
        
        # State Machine: IDLE, ACTIVE, EXITING
        self.ark_state = "IDLE"
        self.start_commands = ["start", "ark start", "start ark", "online", "system online"]
        
        # Configuration
        self.title(f"{Config.SYSTEM_NAME} - Text Command Interface")
        self.geometry("700x550")
        ctk.set_appearance_mode("Dark")
        ctk.set_default_color_theme("dark-blue")
        
        # Layout
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        
        # Header
        self.header_frame = ctk.CTkFrame(self, corner_radius=0, fg_color="#1a1a1a")
        self.header_frame.grid(row=0, column=0, sticky="ew")
        self.title_label = ctk.CTkLabel(
            self.header_frame, 
            text=f"{Config.SYSTEM_NAME} TEXT INTERFACE", 
            font=("Roboto", 22, "bold"),
            text_color="#00d4ff"
        )
        self.title_label.pack(pady=15)
        
        # Console Output (Chat Display)
        self.console_box = ctk.CTkTextbox(
            self, 
            font=("Consolas", 13),
            fg_color="#0a0a0a",
            wrap="word"
        )
        self.console_box.grid(row=1, column=0, padx=20, pady=(10, 10), sticky="nsew")
        self.console_box.configure(state="disabled")
        
        # Status Bar
        self.status_label = ctk.CTkLabel(
            self, 
            text="● IDLE - Type 'start' to activate ARK", 
            text_color="#ff4444",
            font=("Roboto", 12, "bold")
        )
        self.status_label.grid(row=2, column=0, sticky="w", padx=20, pady=(5, 5))
        
        # Input Area
        self.input_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.input_frame.grid(row=3, column=0, padx=20, pady=(5, 20), sticky="ew")
        self.input_frame.grid_columnconfigure(0, weight=1)
        
        self.entry = ctk.CTkEntry(
            self.input_frame, 
            placeholder_text="Type a command...",
            height=40,
            font=("Roboto", 13)
        )
        self.entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.entry.bind("<Return>", self.on_text_submit)
        
        self.send_btn = ctk.CTkButton(
            self.input_frame, 
            text="Execute", 
            width=120,
            height=40,
            command=self.on_btn_click,
            font=("Roboto", 13, "bold")
        )
        self.send_btn.grid(row=0, column=1)
        
        # Initial System Message
        self.log_to_console("System initialized. Awaiting 'start' command.", "SYSTEM")
        
        # Handle Window Close
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        
        # Focus on input
        self.entry.focus()

    def log_to_console(self, message, sender="ARK"):
        """Log message to the console display"""
        self.console_box.configure(state="normal")
        
        # Color coding
        if sender == "USER":
            prefix_color = "#aaaaaa"
            text = f"[YOU] {message}\n"
        elif sender == "SYSTEM":
            prefix_color = "#00d4ff"
            text = f"[SYSTEM] {message}\n"
        else:  # ARK
            prefix_color = "#00ff88"
            text = f"[ARK] {message}\n"
        
        self.console_box.insert("end", text)
        self.console_box.see("end")
        self.console_box.configure(state="disabled")

    def set_status(self, status_text, color):
        """Update the status label"""
        self.status_label.configure(text=f"● {status_text}", text_color=color)

    def on_text_submit(self, event):
        """Handle Enter key press"""
        self.on_btn_click()

    def on_btn_click(self):
        """Handle button click or Enter key"""
        text = self.entry.get().strip()
        if not text:
            return
        
        self.entry.delete(0, "end")
        self.process_input(text)

    def process_input(self, text):
        """Process user input based on current state"""
        self.log_to_console(text, "USER")
        
        # Normalize input
        text_lower = text.lower().strip()
        
        # State Machine Logic
        if self.ark_state == "IDLE":
            # Only accept start commands
            if text_lower in self.start_commands:
                self.ark_state = "ACTIVE"
                self.set_status("ACTIVE - Ready for commands", "#00ff00")
                response = "ARK online. Awaiting commands."
                self.log_to_console(response, "ARK")
            else:
                response = "ARK is offline. Type 'start' to activate."
                self.log_to_console(response, "ARK")
        
        elif self.ark_state == "ACTIVE":
            # Process commands normally
            self.set_status("PROCESSING...", "#ffaa00")
            threading.Thread(target=self._run_command, args=(text,), daemon=True).start()
        
        elif self.ark_state == "EXITING":
            # Ignore all commands during shutdown
            pass

    def _run_command(self, text):
        """Execute command in background thread"""
        try:
            response = self.engine.process_command(text)
        except Exception as e:
            logger.error(f"Command execution error: {e}")
            response = f"Error: {str(e)}"

        # Display response
        self.after(0, lambda: self.log_to_console(response, "ARK"))
        
        # Check for exit command
        if "shutting down ark" in response.lower():
            self.ark_state = "EXITING"
            self.after(0, lambda: self.set_status("EXITING", "#ff0000"))
            time.sleep(1.5)  # Brief pause to show message
            self.after(1500, self.on_close)
        else:
            # Return to active state
            self.after(0, lambda: self.set_status("ACTIVE - Ready for commands", "#00ff00"))

    def on_close(self):
        """Clean shutdown"""
        self.running = False
        self.destroy()
        sys.exit(0)
