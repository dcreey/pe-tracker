from dataclasses import dataclass

from . import paths


@dataclass(frozen=True)
class Region:
    id: str
    name: str
    state: str
    view: tuple[float, float, float]

    @classmethod
    def load(cls, region_id: str) -> "Region":
        c = paths.cfg(f"regions/{region_id}.yaml")
        return cls(id=c["id"], name=c["name"], state=c["state"], view=tuple(c["view"]))

    @property
    def staged(self):
        return paths.ensure(paths.STAGED / self.id)


def industries() -> dict:
    return paths.cfg("industries.yaml")["industries"]
