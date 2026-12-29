"""Placeholders for the trope library and per-character state in a LitRPG book."""

from dataclasses import dataclass, field


GUIDANCE = '''LitRPG context:
Use the story's own terms for character stats, resources, inventory, skills,
spells, and classes. Only use values and changes established by the source.
'''


@dataclass(frozen=True)
class Trope:
    name: str
    description: str = ''


TROPE_LIBRARY: tuple[Trope, ...] = ()


@dataclass
class ResourcePool:
    current: int | float | None = None
    maximum: int | float | None = None


@dataclass
class Skills:
    attack: list[str] = field(default_factory=list)
    defense: list[str] = field(default_factory=list)
    utility: list[str] = field(default_factory=list)


@dataclass
class CharacterState:
    stats: dict[str, int | float] = field(default_factory=dict)
    health: ResourcePool = field(default_factory=ResourcePool)
    mana: ResourcePool = field(default_factory=ResourcePool)
    stamina: ResourcePool = field(default_factory=ResourcePool)
    inventory: dict[str, int] = field(default_factory=dict)
    skills: Skills = field(default_factory=Skills)
    spells: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)


@dataclass
class BookState:
    """Character state keyed by character ID."""

    characters: dict[str, CharacterState] = field(default_factory=dict)
