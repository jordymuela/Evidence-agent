"""Control catalog loading."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_CATALOG = Path(__file__).with_name("default.yaml")


@dataclass(frozen=True)
class Control:
    id: str
    title: str
    objective: str
    frameworks: dict[str, list[str]] = field(default_factory=dict)
    look_for: list[str] = field(default_factory=list)

    def refs(self, framework: str | None = None) -> str:
        """Framework references as text, e.g. "soc2: CC8.1; iso27001: A.8.32"."""
        items = self.frameworks.items()
        if framework:
            items = [(k, v) for k, v in items if k == framework]
        return "; ".join(f"{k}: {', '.join(v)}" for k, v in items)


def load_catalog(path: Path | None = None, framework: str | None = None) -> list[Control]:
    """Load controls from a YAML catalog, keeping only those mapped to `framework`."""
    data = yaml.safe_load((path or DEFAULT_CATALOG).read_text())
    controls = [
        Control(
            id=c["id"],
            title=c["title"],
            objective=" ".join(c["objective"].split()),
            frameworks={k: list(v) for k, v in (c.get("frameworks") or {}).items()},
            look_for=list(c.get("look_for") or []),
        )
        for c in data["controls"]
    ]
    ids = [c.id for c in controls]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate control ids in catalog")
    if framework:
        controls = [c for c in controls if c.frameworks.get(framework)]
        if not controls:
            raise ValueError(f"no controls in catalog map to framework {framework!r}")
    return controls
