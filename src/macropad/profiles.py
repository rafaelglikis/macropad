from collections.abc import Mapping
from dataclasses import dataclass

import yaml

from .config import (
    BindingConfig,
    ContextConfig,
    KeyboardConfig,
    LayerConfig,
    LayerReference,
    ProfileConfig,
    ProfileValidationError,
    TimingConfig,
)
from .keycodes import PRIMARY_KEY_NAMES

PROFILE_FIELDS = {'device', 'version', 'timing', 'context', 'bindings', 'layers'}
EVENT_NAMES = {'up', 'down', 'hold', 'double_tap', 'triple_tap'}
TOGGLE_EVENT_NAMES = {'up', 'double_tap', 'triple_tap'}
TIMING_BOUNDS = {
    'multi_tap_ms': (1, 5000),
    'hold_ms': (1, 5000),
    'one_shot_timeout_ms': (1, 3_600_000),
}


@dataclass(frozen=True)
class PreparedProfile:
    paths: tuple[str, ...]
    config: ProfileConfig

    @property
    def device_name(self) -> str:
        return self.config.device


class StrictSafeLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.nodes.MappingNode):
            return super().construct_mapping(node, deep=deep)

        self.flatten_mapping(node)
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                hash(key)
            except TypeError as error:
                raise yaml.constructor.ConstructorError(
                    'while constructing a mapping',
                    node.start_mark,
                    'found an unhashable key',
                    key_node.start_mark,
                ) from error
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    'while constructing a mapping',
                    node.start_mark,
                    f'found duplicate key {key!r}',
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_yml(filename: str) -> ProfileConfig:
    try:
        with open(filename, 'r', encoding='utf-8') as file:
            profile_data = yaml.load(file, Loader=StrictSafeLoader)
    except yaml.YAMLError as error:
        raise ProfileValidationError(str(filename), '', f'invalid YAML: {error}') from error

    return validate_profile_data(profile_data, source=str(filename))


def validate_profile_data(profile_data, source: str = '<profile>') -> ProfileConfig:
    if not isinstance(profile_data, dict):
        raise ProfileValidationError(source, '', 'expected a YAML mapping')

    for field_name in profile_data:
        if not isinstance(field_name, str):
            raise ProfileValidationError(source, '', 'profile field names must be strings')

    unknown_fields = set(profile_data) - PROFILE_FIELDS
    if unknown_fields:
        field_name = sorted(unknown_fields)[0]
        raise ProfileValidationError(source, field_name, 'unsupported profile field')

    device = profile_data.get('device')
    if not isinstance(device, str) or not device.strip():
        raise ProfileValidationError(source, 'device', 'expected a non-empty string')

    version = profile_data.get('version', '1')
    if isinstance(version, bool) or not isinstance(version, (str, int)):
        raise ProfileValidationError(source, 'version', 'expected 1 or "1"')
    version = str(version)
    if version != '1':
        raise ProfileValidationError(source, 'version', f'unsupported profile version {version!r}')

    bindings, inline_layers = _parse_bindings(
        profile_data.get('bindings', {}),
        source,
        'bindings',
    )
    layers = _parse_layers(profile_data.get('layers', {}), source, 'layers')
    written_key_paths = _collect_written_key_paths(profile_data)
    layers = _merge_layers(layers, inline_layers, source, written_key_paths)
    if 'timing' in profile_data:
        timing, timing_fields = _parse_timing(profile_data['timing'], source)
    else:
        timing, timing_fields = TimingConfig(), frozenset()
    context = _parse_context(profile_data['context'], source) if 'context' in profile_data else None

    return ProfileConfig(
        device=device,
        version=version,
        keyboard=KeyboardConfig(
            bindings=bindings,
            layers=layers,
            timing=timing,
            context=context,
        ),
        source=source,
        layer_references=_collect_layer_references(profile_data),
        timing_fields=timing_fields,
        written_key_paths=written_key_paths,
    )


def _parse_timing(timing, source: str) -> tuple[TimingConfig, frozenset[str]]:
    if not isinstance(timing, dict):
        raise ProfileValidationError(source, 'timing', 'expected a timing mapping')

    for field_name in timing:
        if not isinstance(field_name, str):
            raise ProfileValidationError(source, 'timing', 'timing field names must be strings')
    unknown_fields = set(timing) - TIMING_BOUNDS.keys()
    if unknown_fields:
        field_name = sorted(unknown_fields)[0]
        raise ProfileValidationError(source, f'timing.{field_name}', 'unsupported timing field')

    values = {}
    for field_name, (minimum, maximum) in TIMING_BOUNDS.items():
        if field_name not in timing:
            continue
        value = timing[field_name]
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ProfileValidationError(
                source,
                f'timing.{field_name}',
                f'expected an integer from {minimum} to {maximum}',
            )
        values[field_name] = value
    return TimingConfig(**values), frozenset(timing)


def _parse_context(context, source: str) -> ContextConfig:
    if not isinstance(context, dict):
        raise ProfileValidationError(source, 'context', 'expected a context mapping')

    unknown_fields = set(context) - {'command', 'layers'}
    if unknown_fields:
        field_name = sorted(unknown_fields)[0]
        raise ProfileValidationError(source, f'context.{field_name}', 'unsupported context field')

    command = context.get('command')
    if not isinstance(command, str) or not command.strip():
        raise ProfileValidationError(source, 'context.command', 'expected a non-empty string')

    context_layers = context.get('layers')
    if not isinstance(context_layers, dict) or not context_layers:
        raise ProfileValidationError(
            source,
            'context.layers',
            'expected a non-empty mapping of command output to layer names',
        )

    parsed_layers = {}
    for context_name, layer_name in context_layers.items():
        if not isinstance(context_name, str) or not context_name.strip():
            raise ProfileValidationError(
                source,
                'context.layers',
                'command outputs must be non-empty strings',
            )
        if not isinstance(layer_name, str) or not layer_name.strip():
            raise ProfileValidationError(
                source,
                f'context.layers.{context_name}',
                'layer names must be non-empty strings',
            )
        parsed_layers[context_name] = layer_name
    return ContextConfig(command=command, layers=parsed_layers)


def _parse_bindings(
    bindings,
    source: str,
    path: str,
    allow_inline_layers: bool = True,
) -> tuple[dict[str, BindingConfig], dict[str, LayerConfig]]:
    if not isinstance(bindings, dict):
        raise ProfileValidationError(source, path, 'expected a mapping of key names')

    parsed_bindings = {}
    inline_layer_bindings = {}
    written_names = {}
    for key_name, binding in bindings.items():
        key_path = f'{path}.{key_name}'
        if not isinstance(key_name, str) or not key_name.strip():
            raise ProfileValidationError(source, path, 'key names must be non-empty strings')
        if key_name not in PRIMARY_KEY_NAMES:
            raise ProfileValidationError(source, key_path, 'unknown evdev key name')
        # Bindings are stored under the primary name, which is how the handler names a key event.
        primary_name = PRIMARY_KEY_NAMES[key_name]
        if primary_name in written_names:
            raise ProfileValidationError(
                source,
                key_path,
                f'names the same key as {written_names[primary_name]}',
            )
        written_names[primary_name] = key_name

        parsed_binding, binding_layers = _parse_binding(
            binding,
            source,
            key_path,
            allow_inline_layers=allow_inline_layers,
        )
        parsed_bindings[primary_name] = parsed_binding
        for layer_name, layer_binding in binding_layers.items():
            inline_layer_bindings.setdefault(layer_name, {})[primary_name] = layer_binding

    return parsed_bindings, {
        layer_name: LayerConfig(bindings=layer_bindings)
        for layer_name, layer_bindings in inline_layer_bindings.items()
    }


def _parse_binding(
    binding,
    source: str,
    path: str,
    allow_inline_layers: bool,
) -> tuple[BindingConfig, dict[str, BindingConfig]]:
    if isinstance(binding, str):
        return BindingConfig(actions={'up': (_parse_action(binding, source, path, 'up'),)}), {}

    if not isinstance(binding, dict):
        raise ProfileValidationError(source, path, 'expected a command string or event mapping')
    if not binding:
        raise ProfileValidationError(source, path, 'binding cannot be empty')

    actions = {}
    inline_layers = {}
    for event_name, event_actions in binding.items():
        event_path = f'{path}.{event_name}'
        if not isinstance(event_name, str):
            raise ProfileValidationError(source, path, 'event names must be strings')
        if event_name == 'layers':
            if not allow_inline_layers:
                raise ProfileValidationError(source, event_path, 'nested layers are not supported')
            inline_layers = _parse_inline_layers(event_actions, source, event_path)
            continue
        if event_name not in EVENT_NAMES:
            supported_events = ', '.join(sorted(EVENT_NAMES))
            raise ProfileValidationError(
                source,
                event_path,
                f'unsupported event; expected one of: {supported_events}',
            )
        actions[event_name] = _parse_actions(event_actions, source, event_path, event_name)

    _require_down_only_momentary(actions, source, f'{path}.down')
    return BindingConfig(actions=actions), inline_layers


def _require_down_only_momentary(actions: dict, source: str, path: str) -> None:
    if len(actions) > 1 and any(
        _is_layer_mode_command(command, 'momentary') for command in actions.get('down', ())
    ):
        raise ProfileValidationError(
            source,
            path,
            'momentary layer command requires a down-only binding',
        )


def _parse_inline_layers(layers, source: str, path: str) -> dict[str, BindingConfig]:
    if not isinstance(layers, dict):
        raise ProfileValidationError(source, path, 'expected a mapping of layer names')

    parsed_layers = {}
    for layer_name, binding in layers.items():
        layer_path = f'{path}.{layer_name}'
        _validate_layer_name(layer_name, source, path)
        parsed_binding, _ = _parse_binding(
            binding,
            source,
            layer_path,
            allow_inline_layers=False,
        )
        parsed_layers[layer_name] = parsed_binding
    return parsed_layers


def _parse_layers(layers, source: str, path: str) -> dict[str, LayerConfig]:
    if not isinstance(layers, dict):
        raise ProfileValidationError(source, path, 'expected a mapping of layer names')

    parsed_layers = {}
    for layer_name, layer in layers.items():
        layer_path = f'{path}.{layer_name}'
        _validate_layer_name(layer_name, source, path)
        if not isinstance(layer, dict):
            raise ProfileValidationError(source, layer_path, 'expected a layer mapping')
        unknown_fields = set(layer) - {'bindings', 'fallback'}
        if unknown_fields:
            field_name = sorted(unknown_fields)[0]
            raise ProfileValidationError(
                source, f'{layer_path}.{field_name}', 'unsupported layer field'
            )
        if 'bindings' not in layer and 'fallback' not in layer:
            raise ProfileValidationError(source, layer_path, 'missing bindings')
        fallback = layer.get('fallback', 'base')
        if not isinstance(fallback, str) or fallback not in {'base', 'none'}:
            raise ProfileValidationError(
                source,
                f'{layer_path}.fallback',
                'expected "base" or "none"',
            )
        bindings, _ = _parse_bindings(
            layer.get('bindings', {}),
            source,
            f'{layer_path}.bindings',
            allow_inline_layers=False,
        )
        parsed_layers[layer_name] = LayerConfig(
            bindings=bindings,
            fallback=fallback,
            fallback_configured='fallback' in layer,
        )
    return parsed_layers


def _validate_layer_name(layer_name, source: str, path: str) -> None:
    if not isinstance(layer_name, str) or not layer_name.strip():
        raise ProfileValidationError(source, path, 'layer names must be non-empty strings')


def _parse_actions(actions, source: str, path: str, event_name: str) -> tuple[str, ...]:
    if isinstance(actions, str):
        return (_parse_action(actions, source, path, event_name),)
    if not isinstance(actions, list) or not actions:
        raise ProfileValidationError(
            source, path, 'expected a command string or non-empty list of commands'
        )
    return tuple(
        _parse_action(action, source, f'{path}[{index}]', event_name)
        for index, action in enumerate(actions)
    )


def _parse_action(action, source: str, path: str, event_name: str) -> str:
    if not isinstance(action, str) or not action.strip():
        raise ProfileValidationError(source, path, 'commands must be non-empty strings')
    if not action.startswith('^'):
        return action

    command_parts = action[1:].split()
    if command_parts == ['default_layer']:
        return action
    if len(command_parts) in (2, 3) and command_parts[0] == 'layer':
        mode = command_parts[2] if len(command_parts) == 3 else 'persistent'
        if len(command_parts) == 3 and mode not in {'once', 'momentary', 'toggle'}:
            raise ProfileValidationError(source, path, f'invalid handler command {action!r}')
        if mode == 'momentary' and event_name != 'down':
            raise ProfileValidationError(
                source,
                path,
                'momentary layer command requires a down event',
            )
        if mode == 'toggle' and event_name not in TOGGLE_EVENT_NAMES:
            expected_events = ', '.join(sorted(TOGGLE_EVENT_NAMES))
            raise ProfileValidationError(
                source,
                path,
                f'toggle layer command requires one of: {expected_events}',
            )
        return action
    raise ProfileValidationError(source, path, f'invalid handler command {action!r}')


def _is_layer_mode_command(command: str, mode: str) -> bool:
    if not command.startswith('^'):
        return False
    command_parts = command[1:].split()
    return len(command_parts) == 3 and command_parts[0] == 'layer' and command_parts[2] == mode


def _collect_layer_references(profile_data: dict) -> tuple[LayerReference, ...]:
    references = []
    _collect_binding_references(profile_data.get('bindings', {}), 'bindings', references)
    for layer_name, layer in profile_data.get('layers', {}).items():
        _collect_binding_references(
            layer.get('bindings', {}),
            f'layers.{layer_name}.bindings',
            references,
        )
    context = profile_data.get('context')
    if context is not None:
        references.extend(
            LayerReference(name=layer_name, path=f'context.layers.{context_name}')
            for context_name, layer_name in context['layers'].items()
        )
    return tuple(references)


def _collect_written_key_paths(profile_data: dict) -> dict[str, str]:
    """Map the binding path under a key's primary name to the path with the name the profile wrote.

    Merged bindings are stored under primary names, and a diagnostic must name the key as written.
    """
    bindings = profile_data.get('bindings', {})
    written_keys = [
        *(('bindings', key_name) for key_name in bindings),
        *(
            (f'layers.{layer_name}.bindings', key_name)
            for key_name, binding in bindings.items()
            if isinstance(binding, dict)
            for layer_name in binding.get('layers', {})
        ),
        *(
            (f'layers.{layer_name}.bindings', key_name)
            for layer_name, layer in profile_data.get('layers', {}).items()
            for key_name in layer.get('bindings', {})
        ),
    ]
    return {
        f'{section}.{PRIMARY_KEY_NAMES[key_name]}': f'{section}.{key_name}'
        for section, key_name in written_keys
        if PRIMARY_KEY_NAMES[key_name] != key_name
    }


def _collect_binding_references(
    bindings: dict,
    bindings_path: str,
    references: list[LayerReference],
) -> None:
    for key_name, binding in bindings.items():
        binding_path = f'{bindings_path}.{key_name}'
        if isinstance(binding, str):
            _collect_action_references(binding, binding_path, references)
            continue

        for event_name, actions in binding.items():
            event_path = f'{binding_path}.{event_name}'
            if event_name != 'layers':
                _collect_action_references(actions, event_path, references)
                continue
            for layer_name, layer_binding in actions.items():
                if isinstance(layer_binding, str):
                    _collect_action_references(
                        layer_binding,
                        f'{event_path}.{layer_name}',
                        references,
                    )
                    continue
                for layer_event_name, layer_actions in layer_binding.items():
                    _collect_action_references(
                        layer_actions,
                        f'{event_path}.{layer_name}.{layer_event_name}',
                        references,
                    )


def _collect_action_references(
    actions,
    path: str,
    references: list[LayerReference],
) -> None:
    commands = [actions] if isinstance(actions, str) else actions
    for index, command in enumerate(commands):
        command_parts = command[1:].split() if command.startswith('^') else []
        if command_parts[:1] != ['layer']:
            continue
        command_path = path if isinstance(actions, str) else f'{path}[{index}]'
        references.append(LayerReference(name=command_parts[1], path=command_path))


def _merge_layers(
    target_layers: dict[str, LayerConfig],
    source_layers: dict[str, LayerConfig],
    source_name: str,
    written_key_paths: Mapping[str, str],
) -> dict[str, LayerConfig]:
    merged_layers = dict(target_layers)
    for layer_name, source_layer in source_layers.items():
        if layer_name not in merged_layers:
            merged_layers[layer_name] = source_layer
            continue

        merged_bindings = dict(merged_layers[layer_name].bindings)
        for key_name, source_binding in source_layer.bindings.items():
            if key_name not in merged_bindings:
                merged_bindings[key_name] = source_binding
                continue
            path = f'layers.{layer_name}.bindings.{key_name}'
            merged_bindings[key_name] = _merge_binding(
                merged_bindings[key_name],
                source_binding,
                written_key_paths.get(path, path),
                source_name,
            )
        target_layer = merged_layers[layer_name]
        fallback = target_layer.fallback
        fallback_configured = target_layer.fallback_configured
        if source_layer.fallback_configured:
            if fallback_configured and fallback != source_layer.fallback:
                raise ProfileValidationError(
                    source_name,
                    f'layers.{layer_name}.fallback',
                    'conflicts with an earlier profile fragment',
                )
            fallback = source_layer.fallback
            fallback_configured = True
        merged_layers[layer_name] = LayerConfig(
            bindings=merged_bindings,
            fallback=fallback,
            fallback_configured=fallback_configured,
        )
    return merged_layers


def _merge_binding(
    target: BindingConfig,
    source: BindingConfig,
    path: str,
    source_name: str,
) -> BindingConfig:
    actions = dict(target.actions)
    for event_name, commands in source.actions.items():
        if event_name not in actions:
            actions[event_name] = commands
            continue
        if actions[event_name] == commands:
            continue
        raise ProfileValidationError(
            source_name,
            f'{path}.{event_name}',
            'conflicts with an earlier profile fragment',
        )
    _require_down_only_momentary(actions, source_name, path)
    return BindingConfig(actions=actions)


def merge_data(profile_datas: list[ProfileConfig]) -> ProfileConfig:
    if not profile_datas:
        raise ValueError('No profile data to merge')

    device = profile_datas[0].device
    version = profile_datas[0].version
    merged_bindings = {}
    merged_layers = {}
    merged_context = None
    default_timing = TimingConfig()
    merged_timing_values = {
        field_name: getattr(default_timing, field_name) for field_name in TIMING_BOUNDS
    }
    merged_timing_fields = set()

    for config in profile_datas:
        if config.device != device:
            raise ProfileValidationError(
                config.source,
                'device',
                f'cannot merge with profile for {device!r}',
            )
        if config.version != version:
            raise ProfileValidationError(
                config.source,
                'version',
                f'cannot merge version {config.version!r} with version {version!r}',
            )

        for field_name in TIMING_BOUNDS:
            if field_name not in config.timing_fields:
                continue
            value = getattr(config.keyboard.timing, field_name)
            if field_name in merged_timing_fields and merged_timing_values[field_name] != value:
                raise ProfileValidationError(
                    config.source,
                    f'timing.{field_name}',
                    'conflicts with an earlier profile fragment',
                )
            merged_timing_values[field_name] = value
            merged_timing_fields.add(field_name)

        for key_name, source_binding in config.keyboard.bindings.items():
            if key_name not in merged_bindings:
                merged_bindings[key_name] = source_binding
                continue
            path = f'bindings.{key_name}'
            merged_bindings[key_name] = _merge_binding(
                merged_bindings[key_name],
                source_binding,
                config.written_key_paths.get(path, path),
                config.source,
            )
        merged_layers = _merge_layers(
            merged_layers,
            config.keyboard.layers,
            config.source,
            config.written_key_paths,
        )
        if config.keyboard.context is not None:
            merged_context = _merge_context(
                merged_context,
                config.keyboard.context,
                config.source,
            )

    merged_profile = ProfileConfig(
        device=device,
        version=version,
        keyboard=KeyboardConfig(
            bindings=merged_bindings,
            layers=merged_layers,
            timing=TimingConfig(**merged_timing_values),
            context=merged_context,
        ),
        source='<merged profile>',
        timing_fields=merged_timing_fields,
    )
    _validate_merged_profile(profile_datas, merged_profile)
    return merged_profile


def _merge_context(
    target: ContextConfig | None,
    source: ContextConfig,
    source_name: str,
) -> ContextConfig:
    if target is None:
        return source
    if target.command != source.command:
        raise ProfileValidationError(
            source_name,
            'context.command',
            'conflicts with an earlier profile fragment',
        )

    layers = dict(target.layers)
    for context_name, layer_name in source.layers.items():
        if context_name in layers and layers[context_name] != layer_name:
            raise ProfileValidationError(
                source_name,
                f'context.layers.{context_name}',
                'conflicts with an earlier profile fragment',
            )
        layers[context_name] = layer_name
    return ContextConfig(command=target.command, layers=layers)


def prepare_profiles(profile_paths: list[str]) -> list[PreparedProfile]:
    loaded_profiles = []
    for profile_path in profile_paths:
        loaded_profiles.append((profile_path, load_yml(profile_path)))

    return prepare_loaded_profiles(loaded_profiles)


def prepare_loaded_profiles(
    loaded_profiles: list[tuple[str, ProfileConfig]],
) -> list[PreparedProfile]:
    profiles_by_device = {}

    for profile_path, profile_data in loaded_profiles:
        profiles_by_device.setdefault(profile_data.device, []).append((profile_path, profile_data))

    prepared_profiles = []
    for profile_fragments in profiles_by_device.values():
        paths = tuple(profile_path for profile_path, _ in profile_fragments)
        config = merge_data([profile_data for _, profile_data in profile_fragments])
        prepared_profiles.append(PreparedProfile(paths, config))

    return prepared_profiles


def _validate_merged_profile(
    profile_fragments: list[ProfileConfig], merged_profile: ProfileConfig
) -> None:
    has_base_action = any(binding.actions for binding in merged_profile.keyboard.bindings.values())
    if not has_base_action:
        raise ProfileValidationError(
            f'device {merged_profile.device!r}',
            'bindings',
            'expected at least one reachable base action',
        )

    layer_names = set(merged_profile.keyboard.layers)
    for profile_fragment in profile_fragments:
        for reference in profile_fragment.layer_references:
            if reference.name in layer_names:
                continue
            raise ProfileValidationError(
                profile_fragment.source,
                reference.path,
                f'references unknown layer {reference.name!r}',
            )
