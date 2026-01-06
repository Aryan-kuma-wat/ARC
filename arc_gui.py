"""
ARC GUI - Graphical User Interface for ARC Desktop Chatbot
Minimal, professional UI wrapper for existing ARC engine
"""

import customtkinter as ctk
from arc_engine import ArcEngine


class ArcGUI:
    """Minimal GUI wrapper for ARC core logic"""
    
    def __init__(self):
        # Initialize ARC engine (black box - don't modify)
        self.engine = ArcEngine()
        
        # Auto-activate ARC (no need for user to type "start")
        self.engine.state = ArcEngine.STATE_ACTIVE
        
        # Setup UI
        self.setup_window()
        self.setup_ui()
        
    def setup_window(self):
        """Configure main window"""
        # Use dark theme
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        
        # Create window
        self.root = ctk.CTk()
        self.root.title("ARC")
        
        # Window size and position
        window_width = 600
        window_height = 300
        
        # Center on screen
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        x = (screen_width - window_width) // 2
        y = (screen_height - window_height) // 2
        
        self.root.geometry(f"{window_width}x{window_height}+{x}+{y}")
        
        # Disable resize
        self.root.resizable(False, False)
        
    def setup_ui(self):
        """Setup UI elements"""
        # Main container with padding
        main_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        main_frame.pack(fill="both", expand=True, padx=40, pady=30)
        
        # Title
        title_label = ctk.CTkLabel(
            main_frame,
            text="ARC",
            font=("Segoe UI", 28, "bold"),
            text_color="#4a9eff"
        )
        title_label.pack(pady=(0, 5))
        
        # Subtitle
        subtitle_label = ctk.CTkLabel(
            main_frame,
            text="Action & Reasoning Core",
            font=("Segoe UI", 12),
            text_color="#888888"
        )
        subtitle_label.pack(pady=(0, 20))
        
        # Status
        self.status_label = ctk.CTkLabel(
            main_frame,
            text="Status: Ready",
            font=("Segoe UI", 11),
            text_color="#00ff00"
        )
        self.status_label.pack(pady=(0, 20))
        
        # Input field
        self.input_field = ctk.CTkEntry(
            main_frame,
            placeholder_text="Enter command...",
            font=("Segoe UI", 14),
            height=40,
            border_width=1,
            corner_radius=6
        )
        self.input_field.pack(fill="x", pady=(0, 15))
        
        # Bind Enter key
        self.input_field.bind("<Return>", lambda e: self.handle_command())
        
        # Auto-focus on input
        self.input_field.focus()
        
        # Result label (for single results and messages)
        self.result_label = ctk.CTkLabel(
            main_frame,
            text="",
            font=("Segoe UI", 13),
            text_color="#e0e0e0",
            wraplength=520,
            justify="left"
        )
        self.result_label.pack(pady=(0, 10))
        
        # Dropdown for multiple results (hidden by default)
        self.result_dropdown = ctk.CTkComboBox(
            main_frame,
            font=("Segoe UI", 12),
            height=35,
            dropdown_font=("Segoe UI", 11),
            state="readonly",
            command=self.on_dropdown_select
        )
        # Initially hidden
        
        # Track if dropdown is currently shown
        self.dropdown_visible = False
        
        # Force focus on input after window is fully rendered
        # This ensures focus works even when launched from Windows Search
        self.root.after(100, lambda: self.input_field.focus_force())
        
    def handle_command(self):
        """Handle user command input"""
        # Get command
        command = self.input_field.get().strip()
        
        # Check if empty
        if not command:
            self.show_result("Enter a command", "#888888")
            return
        
        # Check for exit commands (case-insensitive)
        if command.lower() in ["exit", "close", "quit"]:
            # Optional: Show closing status
            self.status_label.configure(text="Status: Closing...", text_color="#ffaa00")
            self.root.update()
            # Close the window and terminate
            self.root.after(100, self.root.destroy)
            return
        
        # Clear input immediately
        self.input_field.delete(0, "end")
        
        # Update status
        self.status_label.configure(text="Status: Processing...", text_color="#ffaa00")
        self.root.update()
        
        try:
            # Call ARC engine (BLACK BOX - existing logic)
            result = self.engine.process_command(command)
            
            # Show result
            self.show_result(result, "#e0e0e0")
            
            # Update status
            self.status_label.configure(text="Status: Ready", text_color="#00ff00")
            
        except Exception as e:
            # Show error
            self.show_result(f"Error: {str(e)}", "#ff4444")
            self.status_label.configure(text="Status: Error", text_color="#ff4444")
        
        # Refocus input
        self.input_field.focus()
    
    def on_dropdown_select(self, choice):
        """Handle dropdown selection"""
        if not choice or not self.dropdown_visible:
            return
        
        # Extract the number from the choice (format: "[1] ...")
        try:
            number = choice.split("]")[0].strip("[")
            
            # Hide dropdown
            self.hide_dropdown()
            
            # Send the number as a command to the engine
            result = self.engine.process_command(number)
            
            # Show result
            self.show_result(result, "#e0e0e0")
            
            # Update status
            self.status_label.configure(text="Status: Ready", text_color="#00ff00")
            
        except Exception as e:
            self.show_result(f"Error: {str(e)}", "#ff4444")
    
    def show_dropdown(self, values):
        """Show dropdown with multiple options"""
        self.result_dropdown.configure(values=values)
        self.result_dropdown.set("Select a result...")
        self.result_dropdown.pack(pady=(0, 10))
        self.dropdown_visible = True
        
        # Hide result label
        self.result_label.pack_forget()
    
    def hide_dropdown(self):
        """Hide dropdown"""
        if self.dropdown_visible:
            self.result_dropdown.pack_forget()
            self.dropdown_visible = False
            
            # Show result label again
            self.result_label.pack(pady=(0, 10))
    
    def show_result(self, text, color="#e0e0e0"):
        """Display result - detect if multiple matches and show dropdown"""
        # Check if this is a multiple match result
        if "Found" in text and "matches" in text and "Type the number" in text:
            # Parse the result to extract dropdown options
            lines = text.split("\n")
            dropdown_options = []
            
            for line in lines:
                line = line.strip()
                # Look for lines like "  [1] [Folder] C:\path (exact)"
                if line.startswith("[") and "]" in line:
                    # Extract just the selection part
                    dropdown_options.append(line)
            
            if dropdown_options:
                # Show dropdown instead of textbox
                self.show_dropdown(dropdown_options)
                # Show the header message
                header = lines[0] if lines else text
                self.result_label.configure(text=header, text_color=color)
                return
        
        # Not a multiple match - hide dropdown if visible
        self.hide_dropdown()
        
        # Show single result in label
        self.result_label.configure(text=text, text_color=color)
    
    def run(self):
        """Start the GUI"""
        self.root.mainloop()


def main():
    """Main entry point for GUI"""
    app = ArcGUI()
    app.run()


if __name__ == "__main__":
    main()
