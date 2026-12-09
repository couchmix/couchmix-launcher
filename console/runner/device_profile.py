"""Expose the shared platform contract in the console and build checkouts."""
from pathlib import Path
import sys

# In a source tree or /opt/couchmix the sibling is system. Legacy developer
# consoles receive the same checkouts in ~/couchmix-{console,system}.
_console = Path(__file__).resolve().parents[1]
_system = "couchmix-system" if _console.name == "couchmix-console" else "system"
sys.path.insert(0, str(_console.parent / _system))
from couchmix_system.device import load_profile, profile_for

__all__ = ["load_profile", "profile_for"]
