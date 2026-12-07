"""Software-managed profile store for MK87 Pro (since hardware has maxProfile=0)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from mk87pro.backup import dict_to_dump, dump_to_dict, validate_backup_dict
from mk87pro.protocol import FullConfigDump, ProtocolClient

DEFAULT_PROFILES_DIR = Path("profiles")


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_")
    if not slug:
        raise ValueError("Profile name must contain at least one alphanumeric character.")
    return slug


@dataclass(frozen=True)
class ProfileSummary:
    name: str
    path: Path
    saved_at: str


class ProfileStore:
    def __init__(self, directory: Path = DEFAULT_PROFILES_DIR) -> None:
        self.directory = directory

    def list_profiles(self) -> list[ProfileSummary]:
        if not self.directory.exists():
            return []
        result: list[ProfileSummary] = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                data = validate_backup_dict(json.loads(path.read_text(encoding="utf-8")))
                result.append(
                    ProfileSummary(
                        name=data.get("profile_name", path.stem),
                        path=path,
                        saved_at=data.get("saved_at", data.get("captured_at", "")),
                    )
                )
            except Exception:
                continue
        return result

    def save_profile(self, name: str, dump: FullConfigDump) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{_slugify(name)}.json"
        payload = dump_to_dict(dump)
        payload["profile_name"] = name.strip()
        payload["saved_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return path

    def load_profile(self, name: str) -> FullConfigDump:
        path = self.directory / f"{_slugify(name)}.json"
        if not path.exists():
            raise FileNotFoundError(f"Profile {name!r} not found at {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return dict_to_dump(data)

    def delete_profile(self, name: str) -> bool:
        path = self.directory / f"{_slugify(name)}.json"
        if not path.exists():
            return False
        path.unlink()
        return True

    def apply_profile(
        self,
        name: str,
        client: ProtocolClient,
        dry_run: bool = False,
    ) -> list[bytes]:
        dump = self.load_profile(name)
        return client.restore_config(dump, dry_run=dry_run)
