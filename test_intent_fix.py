"""
Quick test for the fixed intent parsing
"""

from intent_parser import IntentParser

parser = IntentParser()

test_commands = [
    "open new file in word",  # Should parse as OPEN_TARGET (try to find "new file in word")
    "new file",               # Should parse as CREATE_NEW_FILE (terminal action)
    "open word then new file", # Chain: open word, then new file
    "save file",              # Should parse as SAVE_FILE (terminal action)
    "open save file",         # Should parse as OPEN_TARGET (try to find "save file")  
]

print("=" * 70)
print("Intent Parsing Test - After Fix")
print("=" * 70)
print()

for cmd in test_commands:
    intent, entity = parser.parse(cmd)
    print(f"Command: '{cmd}'")
    print(f"  Intent: {intent}")
    print(f"  Entity: {entity}")
    print()
