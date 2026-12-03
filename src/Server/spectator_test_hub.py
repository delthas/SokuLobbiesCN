"""Compatibility entry point for older deployment scripts; use spectator_protocol_hub.

The authoritative implementation now lives under its production name. Keeping
this module alias prevents existing test/deployment imports from diverging.
"""
from pathlib import Path
import runpy
import spectator_protocol_hub as _implementation

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).with_name("spectator_protocol_hub.py")), run_name="__main__")
else:
    globals().update({key: value for key, value in vars(_implementation).items()
                      if not key.startswith("__")})
