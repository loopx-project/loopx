"""Optional recall-only Supermemory extension for LoopX turn_memory_provider_v1."""

from .config import Profile, derive_namespace, load_profile
from .transport import MemoryRecord, SupermemoryClient, SyntheticSupermemoryClient

PROTOCOL = "turn_memory_provider_v1"


def run(*args, **kwargs):
    from .provider import run as _run

    return _run(*args, **kwargs)


def main() -> int:
    from .provider import main as _main

    return _main()


__all__ = [
    "MemoryRecord",
    "PROTOCOL",
    "Profile",
    "SupermemoryClient",
    "SyntheticSupermemoryClient",
    "derive_namespace",
    "load_profile",
    "main",
    "run",
]
