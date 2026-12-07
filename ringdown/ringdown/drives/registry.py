"""Find the drive profile for a slave.

Every module in this package that defines a module-level ``PROFILE`` (one
DriveProfile instance) or ``PROFILES`` (a list of them) is picked up
automatically, so adding a drive is one new file.
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import Dict, List, Optional

from ..contracts import SlaveInfo
from .base import DriveProfile

_SKIP = {"base", "registry"}
_cache: Optional[Dict[str, DriveProfile]] = None


def _load() -> Dict[str, DriveProfile]:
    global _cache
    if _cache is not None:
        return _cache
    found: Dict[str, DriveProfile] = {}
    package = importlib.import_module(__package__ or "ringdown.drives")
    for info in pkgutil.iter_modules(package.__path__):
        if info.name in _SKIP or info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        profiles = list(getattr(module, "PROFILES", []))
        single = getattr(module, "PROFILE", None)
        if single is not None:
            profiles.append(single)
        for profile in profiles:
            if not isinstance(profile, DriveProfile) or not profile.id:
                continue
            if profile.id in found:
                raise RuntimeError(f"duplicate drive profile id {profile.id!r}")
            found[profile.id] = profile
    _cache = found
    return found


def register(profile: DriveProfile) -> None:
    """Register a profile defined outside this package (plugins, tests)."""
    _load()[profile.id] = profile


def all_profiles() -> List[DriveProfile]:
    return list(_load().values())


def get_profile(profile_id: str) -> DriveProfile:
    """Profile by id; unknown or empty ids fall back to generic CiA402."""
    profiles = _load()
    return profiles.get(profile_id) or profiles["generic-cia402"]


def match(vendor_id: int, product_code: int, revision: int = 0) -> DriveProfile:
    """Best-scoring profile for an identity (generic CiA402 if nothing else)."""
    best: Optional[DriveProfile] = None
    best_score = 0
    for profile in _load().values():
        score = profile.match(vendor_id, product_code, revision)
        if score > best_score:
            best, best_score = profile, score
    return best or get_profile("generic-cia402")


def match_slave(info: SlaveInfo) -> DriveProfile:
    """Match a scanned slave and stamp ``info.profile_id``."""
    profile = match(info.vendor_id, info.product_code, info.revision)
    info.profile_id = profile.id
    return profile
