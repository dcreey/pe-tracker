from dataclasses import dataclass

import yaml

from . import paths


@dataclass(frozen=True)
class Region:
    id: str
    name: str
    state: str
    view: tuple[float, float, float]

    @classmethod
    def load(cls, region_id: str) -> "Region":
        cfg = yaml.safe_load((paths.CONFIG / "regions" / f"{region_id}.yaml").read_text())
        return cls(id=cfg["id"], name=cfg["name"], state=cfg["state"], view=tuple(cfg["view"]))

    @property
    def staged(self):
        return paths.ensure(paths.STAGED / self.id)


def industries() -> dict:
    return yaml.safe_load((paths.CONFIG / "industries.yaml").read_text())["industries"]
