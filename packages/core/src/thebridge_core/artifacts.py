from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

from thebridge_core.contracts import ID_PATTERN


class ArtifactRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=ID_PATTERN)
    uri: str = Field(pattern=r"^(file|modelscope)://")
    revision: str | None = None
    required_paths: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_uri(self) -> ArtifactRequirement:
        parsed = urlparse(self.uri)
        if parsed.scheme == "file":
            if parsed.netloc not in ("", "localhost", "~"):
                raise ValueError(f"unsupported file artifact host: {parsed.netloc}")
            if parsed.netloc != "~" and not parsed.path:
                raise ValueError("file artifact uri requires a path")
            return self
        if parsed.scheme == "modelscope":
            if not self.revision:
                raise ValueError("modelscope artifacts require an immutable revision")
            return self
        raise ValueError("artifact uri must use file:// or modelscope://")


class ArtifactStore:
    def __init__(self, root: Path | None = None) -> None:
        configured = os.environ.get("THEBRIDGE_DATA_DIR")
        self.root = root or Path(configured or Path.home() / ".thebridge") / "artifacts"

    def resolve(self, requirement: ArtifactRequirement) -> Path:
        parsed = urlparse(requirement.uri)
        if parsed.scheme == "file":
            raw_path = unquote(parsed.path)
            if parsed.netloc == "~":
                return Path(f"~{raw_path}").expanduser()
            if parsed.netloc not in ("", "localhost"):
                raise ValueError(f"unsupported file artifact host: {parsed.netloc}")
            if not raw_path:
                raise ValueError("file artifact uri requires a path")
            if raw_path == "/~" or raw_path.startswith("/~/"):
                raw_path = raw_path[1:]
            return Path(raw_path).expanduser()
        if parsed.scheme == "modelscope":
            if not requirement.revision:
                raise ValueError("modelscope artifacts require an immutable revision")
            return self.root / requirement.id / requirement.revision
        raise ValueError("artifact uri must use file:// or modelscope://")

    def missing(self, requirements: tuple[ArtifactRequirement, ...]) -> list[str]:
        missing: list[str] = []
        for requirement in requirements:
            base = self.resolve(requirement)
            expected = requirement.required_paths or (".",)
            for relative in expected:
                if not (base / relative).exists():
                    missing.append(f"{requirement.id}:{relative}")
        return missing
