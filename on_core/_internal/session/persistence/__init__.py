"""Session archive codec and per-session file store."""

from .archive import (
    SessionArchive,
    SessionArchiveError,
    decode_archive,
    encode_archive,
    is_valid_session_id,
    new_session_archive,
)
from .store import (
    SessionStoreError,
    delete,
    index_path,
    legacy_record_path,
    read_index,
    read_record,
    record_path,
    remove,
    save,
    session_dir,
    write_index,
    write_record,
)

__all__ = [
    "SessionArchive",
    "SessionArchiveError",
    "SessionStoreError",
    "decode_archive",
    "delete",
    "encode_archive",
    "index_path",
    "is_valid_session_id",
    "legacy_record_path",
    "new_session_archive",
    "read_index",
    "read_record",
    "record_path",
    "remove",
    "save",
    "session_dir",
    "write_index",
    "write_record",
]
