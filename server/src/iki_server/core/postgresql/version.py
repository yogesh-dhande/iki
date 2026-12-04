"""The PostgreSQL major versions the server accepts."""

from django.db import NotSupportedError, connection
from django.db.backends.utils import CursorWrapper

SUPPORTED_POSTGRES_MAJORS = (17, 18)


class UnsupportedPostgreSQLVersionError(NotSupportedError):
    def __init__(self, major: int) -> None:
        self.major = major
        oldest, newest = SUPPORTED_POSTGRES_MAJORS
        super().__init__(
            f"PostgreSQL {major} is unsupported. Iki supports PostgreSQL {oldest} and {newest}."
        )


def read_major(cursor: CursorWrapper) -> int:
    cursor.execute("SELECT current_setting('server_version_num')::integer")
    (version_number,) = cursor.fetchone()
    return int(version_number) // 10000


def require_supported() -> int:
    with connection.temporary_connection() as cursor:
        major = read_major(cursor)
    if major not in SUPPORTED_POSTGRES_MAJORS:
        raise UnsupportedPostgreSQLVersionError(major)
    return major
