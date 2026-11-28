from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Generic, TypeVar

Key = TypeVar('Key')
Value = TypeVar('Value')
DEFAULT_MULTI_TAP_MS = 200
DEFAULT_HOLD_MS = 250
DEFAULT_ONE_SHOT_TIMEOUT_MS = 5000


class FrozenDict(Mapping[Key, Value], Generic[Key, Value]):
    __slots__ = ('_items',)

    def __init__(
        self,
        values: Mapping[Key, Value] | Iterable[tuple[Key, Value]] = (),
    ):
        object.__setattr__(self, '_items', tuple(dict(values).items()))

    def __setattr__(self, name, value):
        raise AttributeError('FrozenDict is immutable')

    def __getitem__(self, key: Key) -> Value:
        for item_key, item_value in self._items:
            if item_key == key:
                return item_value
        raise KeyError(key)

    def __iter__(self) -> Iterator[Key]:
        return (key for key, _ in self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __repr__(self) -> str:
        return f'FrozenDict({dict(self._items)!r})'

    def __hash__(self) -> int:
        return hash(frozenset(self._items))

    def __reduce__(self):
        return type(self), (dict(self._items),)


class ProfileValidationError(ValueError):
    def __init__(self, source: str, path: str, message: str):
        self.source = source
        self.path = path
        self.message = message
        location = f'{source}: {path}' if path else source
        super().__init__(f'{location}: {message}')


@dataclass(frozen=True)
class BindingConfig:
    actions: FrozenDict[str, tuple[str, ...]]

    def __post_init__(self):
        object.__setattr__(
            self,
            'actions',
            FrozenDict(
                (event_name, tuple(commands)) for event_name, commands in self.actions.items()
            ),
        )

    def to_data(self) -> dict:
        return {event_name: list(commands) for event_name, commands in self.actions.items()}


@dataclass(frozen=True)
class LayerConfig:
    bindings: FrozenDict[str, BindingConfig]
    fallback: str = 'base'
    fallback_configured: bool = field(default=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, 'bindings', FrozenDict(self.bindings))

    def to_data(self) -> dict:
        data = {
            'bindings': {
                key_name: binding.to_data() for key_name, binding in self.bindings.items()
            },
        }
        if self.fallback_configured:
            data['fallback'] = self.fallback
        return data


@dataclass(frozen=True)
class TimingConfig:
    multi_tap_ms: int = DEFAULT_MULTI_TAP_MS
    hold_ms: int = DEFAULT_HOLD_MS
    one_shot_timeout_ms: int = DEFAULT_ONE_SHOT_TIMEOUT_MS


@dataclass(frozen=True)
class ContextConfig:
    command: str
    layers: FrozenDict[str, str]

    def __post_init__(self):
        object.__setattr__(self, 'layers', FrozenDict(self.layers))

    def to_data(self) -> dict:
        return {
            'command': self.command,
            'layers': dict(self.layers),
        }


@dataclass(frozen=True)
class KeyboardConfig:
    bindings: FrozenDict[str, BindingConfig]
    layers: FrozenDict[str, LayerConfig]
    timing: TimingConfig = field(default_factory=TimingConfig)
    context: ContextConfig | None = None

    def __post_init__(self):
        object.__setattr__(self, 'bindings', FrozenDict(self.bindings))
        object.__setattr__(self, 'layers', FrozenDict(self.layers))

    def to_data(self) -> dict:
        data = {
            'bindings': {
                key_name: binding.to_data() for key_name, binding in self.bindings.items()
            },
        }
        if self.layers:
            data['layers'] = {
                layer_name: layer.to_data() for layer_name, layer in self.layers.items()
            }
        if self.context is not None:
            data['context'] = self.context.to_data()
        return data


@dataclass(frozen=True)
class LayerReference:
    name: str
    path: str


@dataclass(frozen=True)
class ProfileConfig:
    device: str
    version: str
    keyboard: KeyboardConfig
    source: str = field(default='<profile>', repr=False, compare=False)
    layer_references: tuple[LayerReference, ...] = field(default=(), repr=False, compare=False)
    timing_fields: frozenset[str] = field(default_factory=frozenset, repr=False, compare=False)
    written_key_paths: Mapping[str, str] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, 'layer_references', tuple(self.layer_references))
        object.__setattr__(self, 'timing_fields', frozenset(self.timing_fields))
        object.__setattr__(self, 'written_key_paths', FrozenDict(self.written_key_paths))

    def to_data(self) -> dict:
        data = {
            'device': self.device,
            'version': self.version,
        } | self.keyboard.to_data()
        if self.timing_fields:
            data['timing'] = {
                field_name: getattr(self.keyboard.timing, field_name)
                for field_name in ('multi_tap_ms', 'hold_ms', 'one_shot_timeout_ms')
                if field_name in self.timing_fields
            }
        return data
