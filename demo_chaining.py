"""
Quick demo of command chaining
"""

from arc_engine import ArcEngine


def demo():
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    print("=" * 60)
    print("ARC Command Chaining - Quick Demo")
    print("=" * 60)
    print()
    
    # Test 1: Simple chain
    print("Demo 1: Simple two-step chain")
    print("Command: 'open downloads and open documents'")
    print("-" * 60)
    result = engine.process_command("open downloads and open documents")
    print(result)
    print()
    
    # Test 2: Website chain (will fail gracefully if Brave not found)
    print("\nDemo 2: Website chaining")
    print("Command: 'open chrome then youtube'")
    print("-" * 60)
    result = engine.process_command("open chrome then youtube")
    print(result)
    print()
    
    # Test 3: Single command (backward compatibility)
    print("\nDemo 3: Single command (backward compatible)")
    print("Command: 'open notepad'")
    print("-" * 60)
    result = engine.process_command("open notepad")
    print(result)
    print()
    
    print("=" * 60)
    print("Demo Complete!")
    print("=" * 60)


if __name__ == "__main__":
    demo()
