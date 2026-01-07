"""
Simple test to verify Microsoft Word opens correctly
"""

from arc_engine import ArcEngine

# Initialize engine
engine = ArcEngine()
engine.state = ArcEngine.STATE_ACTIVE

# Test: open word
print("Testing: open word")
print("=" * 60)
result = engine.process_command("open word")
print(result)
print()

# Check result
if "opening word" in result.lower():
    print("SUCCESS: Word will launch")
elif "found" in result.lower() and "matches" in result.lower():
    print("FAIL: Triggering file search instead of app launch")
else:
    print(f"UNEXPECTED: {result}")
