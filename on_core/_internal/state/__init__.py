"""Business state and shared leaf contracts layer.

Owns domain data models, validation rules, and file-backed stores that
persist through ``primitives/persistence.py``:
- types.py: shared wire-level message shapes and tool/approval enums
- constants.py: cross-cutting constants and limits
- config.py: connection/config models and ConfigStore
- memory.py: long-term memory records, scoring, file operations, and change listeners
- skills.py: skill discovery, frontmatter parsing, and CRUD
- checklist.py: shared checklist model and checkpoint tracker
"""
