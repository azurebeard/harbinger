"""Public schema definitions shipped with the Harbinger package.

The files in this directory are part of Harbinger's stability surface.
External consumers can:

  - validate ``profile.json`` against ``profile.schema.json``
  - rely on the field names, types, and value enumerations described there
    not to change without a major version bump
"""

from pathlib import Path

PROFILE_SCHEMA_PATH = Path(__file__).resolve().parent / "profile.schema.json"
