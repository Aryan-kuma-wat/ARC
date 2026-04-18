"""
Website Resolver for ARC Desktop Chatbot
Resolves website references and handles Brave browser integration
"""

import os
from typing import Optional, Tuple


class WebResolver:
    """Resolve website references and integrate with Brave browser"""
    
    def __init__(self):
        # Common website mappings
        self.website_map = {
            "youtube": "https://youtube.com",
            "google": "https://google.com",
            "gmail": "https://gmail.com",
            "facebook": "https://facebook.com",
            "twitter": "https://twitter.com",
            "instagram": "https://instagram.com",
            "github": "https://github.com",
            "reddit": "https://reddit.com",
            "amazon": "https://amazon.com",
            "netflix": "https://netflix.com",
            "spotify": "https://spotify.com",
            "linkedin": "https://linkedin.com",
            "wikipedia": "https://wikipedia.org",
            "stackoverflow": "https://stackoverflow.com",
            "twitch": "https://twitch.tv",
            "discord": "https://discord.com",
        }
        
        # Locate Brave browser
        self.brave_path = self._find_brave()
    
    def _find_brave(self) -> Optional[str]:
        """Locate Brave browser executable"""
        possible_paths = [
            os.path.join(os.environ.get("PROGRAMFILES", ""), "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
            os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
        ]
        
        for path in possible_paths:
            if os.path.isfile(path):
                return path
        
        return None
    
    def resolve(self, website_ref: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Resolve a website reference to a URL
        
        Args:
            website_ref: User's reference to a website
            
        Returns:
            Tuple of (url, brave_path) or (None, None) if Brave not found
        """
        if not self.brave_path:
            return None, None
        
        url = self._resolve_url(website_ref)
        return url, self.brave_path
    
    def _resolve_url(self, website_ref: str) -> str:
        """Convert website reference to full URL"""
        website_ref = website_ref.strip().lower()
        
        # Already a full URL
        if website_ref.startswith("http://") or website_ref.startswith("https://"):
            return website_ref
        
        # Remove "www." if present for matching
        lookup_ref = website_ref.replace("www.", "")
        
        # Check common website map
        if lookup_ref in self.website_map:
            return self.website_map[lookup_ref]
        
        # Check if any keyword is in the reference
        for keyword, url in self.website_map.items():
            if keyword in lookup_ref:
                return url
        
        # Looks like a domain (contains .com, .org, etc.)
        if any(tld in website_ref for tld in [".com", ".org", ".net", ".edu", ".gov", ".io", ".co", ".ai", ".dev"]):
            # Add https:// if not present
            if not website_ref.startswith("www."):
                return f"https://{website_ref}"
            else:
                return f"https://{website_ref}"
        
        # Default: assume it's a search query or domain, add .com and https://
        return f"https://{website_ref}.com"
    
    def resolve_with_browser(self, website_ref: str, browser_path: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Resolve website URL and use specified browser (for command chaining)
        
        Args:
            website_ref: Website name or URL
            browser_path: Explicit browser executable path
        
        Returns:
            Tuple of (url, browser_path)
        """
        url = self._resolve_url(website_ref)
        return (url, browser_path)
    
    def is_brave_available(self) -> bool:
        """Check if Brave browser is available"""
        return self.brave_path is not None
