import logging
import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

import evdev
from evdev import InputEvent, KeyEvent

from . import notifications
from .actions import ActionExecutor
from .config import BindingConfig, KeyboardConfig
from .keycodes import key_names

MULTI_TAP_EVENTS = {'double_tap', 'triple_tap'}
TAP_EVENT_NAMES = {
    1: 'up',
    2: 'double_tap',
}
SEQUENCE_EVENTS = {'hold'} | MULTI_TAP_EVENTS
CONTEXT_COMMAND_TIMEOUT_SECONDS = 0.1
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LayerSnapshot:
    name: str
    activation_key: str
    mode: str
    used: bool
    one_shot_key: str | None
    deadline: float | None
    previous: 'LayerSnapshot | None'


@dataclass(frozen=True)
class KeyState:
    """A key's latest press or release, the binding it resolved to, and its unresolved sequence."""

    event: KeyEvent
    binding: BindingConfig
    layer_generation: int | None
    resolved_layer: str | None
    taps: int = 0
    deadline: float | None = None
    held: bool = False

    @property
    def pressed(self) -> bool:
        return self.event.event.value == self.event.key_down


class KeyboardHandler:
    """
    Handles keyboard events
    """

    def __init__(
        self,
        config: KeyboardConfig,
        clock=time.monotonic,
        action_executor: ActionExecutor | None = None,
        device: str | None = None,
        context_resolver: Callable[[str], str | None] | None = None,
    ):
        self._clock = clock
        self.config = config
        self.device = device
        self.action_executor = (
            action_executor if action_executor is not None else ActionExecutor(device=device)
        )
        self._multi_tap_seconds = config.timing.multi_tap_ms / 1000
        self._hold_seconds = config.timing.hold_ms / 1000
        self._one_shot_timeout_seconds = config.timing.one_shot_timeout_ms / 1000
        self._context_resolver = context_resolver or self._run_context_command

        self.active_layer = None
        self.layer_activation_key = None
        self.layer_used = False
        self.layer_once = False
        self._layer_mode = None
        self._layer_once_key = None
        self._layer_deadline = None
        self._momentary_previous = None
        self._layer_generation = 0
        self._key_states: dict[str, KeyState] = {}
        self._key_context_layers = {}

    def handle(self, e: InputEvent):
        event = evdev.categorize(e)
        if not isinstance(event, KeyEvent):
            return

        names = key_names(e.code)
        if not names:
            logger.debug(
                'ignoring input event without a key name',
                extra=self._context(code=e.code),
            )
            return

        code = names[0]
        try:
            if self._swallow_held_key_event(event, code):
                return

            if self._handle_activation_key_event(event, code):
                return

            state = self._state_for_event(event, code)
            if state is None:
                return

            if state.binding.actions.keys().isdisjoint(SEQUENCE_EVENTS):
                self._handle_immediate_event(code, state)
            else:
                self._handle_sequence_event(code, state)
        finally:
            if event.event.value == event.key_up:
                self._key_context_layers.pop(code, None)
                # Whichever binding the release resolved to, a released key no longer times a hold.
                state = self._key_states.get(code)
                if state is not None and state.pressed:
                    del self._key_states[code]

    def _state_for_event(self, event: KeyEvent, code) -> KeyState | None:
        """Resolve a press to its binding, and a repeat or release to the binding of its press.

        A layer may change while a key is down, and the key must still finish the press it started.
        """
        pressed = self._key_states.get(code)
        if pressed is not None and pressed.pressed:
            if event.event.value != event.key_down:
                return replace(pressed, event=event)
            # A second press without a release means that release was lost, so the state is stale.
            del self._key_states[code]

        context_layer = self._context_layer_for_event(event, code)
        binding, resolved_layer = self._resolve_binding(code, context_layer)
        if binding is None:
            logger.debug(
                'no key binding for input event',
                extra=self._context(key=code, event=str(event)),
            )
            return None

        layer_generation = self._layer_generation if self.active_layer else None
        if not self._claim_one_shot_layer(code):
            return None

        return KeyState(
            event=event,
            binding=binding,
            layer_generation=layer_generation,
            resolved_layer=resolved_layer,
        )

    def forget_pressed_keys(self):
        """Drop the keys that were down on a device that disappeared, as their releases are lost."""
        self._key_states = {
            code: state for code, state in self._key_states.items() if not state.pressed
        }

    def _resolve_binding(self, code, context_layer=None):
        if self.active_layer:
            layer = self.config.layers[self.active_layer]
            if code in layer.bindings:
                logger.debug(
                    'using layer binding',
                    extra=self._context(layer=self.active_layer, key=code),
                )
                return layer.bindings[code], self.active_layer
            if layer.fallback == 'none':
                return None, None

        if context_layer and context_layer != self.active_layer:
            layer = self.config.layers[context_layer]
            if code in layer.bindings:
                logger.debug(
                    'using context layer binding',
                    extra=self._context(layer=context_layer, key=code),
                )
                return layer.bindings[code], context_layer
            if layer.fallback == 'none':
                return None, None

        if code in self.config.bindings:
            if self.active_layer or context_layer:
                logger.debug(
                    'using base fallback binding',
                    extra=self._context(layer=self.active_layer or context_layer, key=code),
                )
            else:
                logger.debug('using base binding', extra=self._context(key=code))
            return self.config.bindings[code], 'base'
        return None, None

    def _context_layer_for_event(self, event, code):
        context = self.config.context
        if context is None:
            return None
        if event.event.value == event.key_down or code not in self._key_context_layers:
            context_name = self._context_resolver(context.command)
            self._key_context_layers[code] = context.layers.get(context_name)
        return self._key_context_layers[code]

    def _run_context_command(self, command):
        try:
            process = subprocess.Popen(
                command,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding='utf-8',
                errors='replace',
                start_new_session=True,
            )
        except OSError as error:
            logger.warning(
                'context command failed',
                extra=self._context(command=command, error=str(error)),
            )
            return None
        try:
            stdout, _ = process.communicate(timeout=CONTEXT_COMMAND_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as error:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                if process.stdout is not None:
                    process.stdout.close()
            except OSError:
                pass
            try:
                process.wait(timeout=CONTEXT_COMMAND_TIMEOUT_SECONDS)
            except (OSError, subprocess.TimeoutExpired):
                pass
            logger.warning(
                'context command failed',
                extra=self._context(command=command, error=str(error)),
            )
            return None
        if process.returncode != 0:
            logger.warning(
                'context command failed',
                extra=self._context(command=command, exit_status=process.returncode),
            )
            return None
        return stdout.strip() or None

    def _swallow_held_key_event(self, event: KeyEvent, code) -> bool:
        """Drop the repeats and the release of a key whose hold already ran.

        The hold may have changed the layer, so these events must not reach the key's new binding.
        """
        state = self._key_states.get(code)
        if state is None or not state.held or event.event.value == event.key_down:
            return False
        if event.event.value == event.key_up:
            del self._key_states[code]
            self._finish_one_shot_layer(event, code, self._layer_generation)
        return True

    def _handle_immediate_event(self, code, state: KeyState):
        event = state.event
        if event.event.value == event.key_up:
            self._run_event(code, state, 'up')
        elif event.event.value == event.key_down:
            self._key_states[code] = state
            self._run_event(code, state, 'down')
        # Only a binding with nothing but `down` repeats while its key is held.
        elif state.binding.actions.keys() == {'down'}:
            self._run_event(code, state, 'down')

    def _handle_sequence_event(self, code, state: KeyState):
        event = state.event
        if event.event.value == event.key_hold:
            # A hold is timed from the press, so kernel key repeat says nothing new.
            return

        previous = self._key_states.get(code)
        if event.event.value == event.key_down:
            taps = previous.taps if previous else 0
            if 'down' in state.binding.actions:
                self._run_event(code, state, 'down')
                if state.layer_generation is not None:
                    # The key's own `down` may change the layer, which must not drop its hold.
                    state = replace(state, layer_generation=self._layer_generation)
            # Only the first press of a sequence can become a hold; later ones count taps.
            times_hold = 'hold' in state.binding.actions and taps == 0
            self._key_states[code] = replace(
                state,
                taps=taps,
                deadline=self._clock() + self._hold_seconds if times_hold else None,
            )
            return

        if state.binding.actions.keys().isdisjoint(MULTI_TAP_EVENTS):
            self._key_states.pop(code, None)
            self._run_event(code, state, 'up')
            return

        self._key_states[code] = replace(
            state,
            taps=(previous.taps if previous else 0) + 1,
            deadline=self._clock() + self._multi_tap_seconds,
        )

    def tick(self):
        self.action_executor.tick()
        now = self._clock()
        due_codes = sorted(
            (
                code
                for code, state in self._key_states.items()
                if state.deadline is not None and state.deadline <= now
            ),
            key=lambda code: self._key_states[code].deadline,
        )
        for code in due_codes:
            state = self._key_states[code]
            if state.pressed:
                # The state stays until the release, which must not run anything more.
                self._key_states[code] = replace(state, deadline=None, held=True)
                event_name = 'hold'
            else:
                del self._key_states[code]
                event_name = TAP_EVENT_NAMES.get(state.taps, 'triple_tap')
            # A delayed event is dropped once the layer it was resolved in has ended.
            if state.layer_generation in (None, self._layer_generation):
                self._run_event(code, state, event_name)

        if self._layer_deadline is not None and self._layer_deadline <= now:
            self.deactivate_layer()

    def shutdown(self):
        self.action_executor.shutdown()

    def _run_event(self, code, state: KeyState, event_name: str):
        try:
            if event_name not in state.binding.actions:
                logger.debug(
                    'no binding for resolved event',
                    extra=self._context(key=code, event=event_name),
                )
                return

            logger.debug(
                'actions resolved for input event',
                extra=self._context(key=code, event=event_name),
            )
            for command in state.binding.actions[event_name]:
                if command.startswith('^'):
                    self.execute_handler_command(command[1:], code)
                else:
                    logger.info(
                        'submitting action',
                        extra=self._context(
                            key=code,
                            event=event_name,
                            command=command,
                            layer=state.resolved_layer,
                        ),
                    )
                    self.action_executor.submit(
                        command,
                        key=code,
                        event=event_name,
                        layer=state.resolved_layer,
                    )
        finally:
            self._finish_one_shot_layer(state.event, code, state.layer_generation)

    def _claim_one_shot_layer(self, code):
        if not self.active_layer or not self.layer_once or code == self.layer_activation_key:
            return True

        if self._layer_once_key is None:
            self._layer_once_key = code
            self.layer_used = True
            self._cancel_layer_deadline()
            return True

        if code == self._layer_once_key:
            return True

        logger.debug(
            'one-shot layer already claimed',
            extra=self._context(layer=self.active_layer, key=self._layer_once_key),
        )
        return False

    def _finish_one_shot_layer(self, event, code, layer_generation):
        if (
            event.event.value == event.key_up
            and self.active_layer
            and self.layer_once
            and code == self._layer_once_key
            and layer_generation == self._layer_generation
        ):
            self.deactivate_layer()

    def activate_layer(
        self,
        layer_name,
        activation_key_code,
        once=False,
        deactivate_after=None,
        mode=None,
    ):
        if layer_name in self.config.layers:
            mode = mode or ('once' if once else 'persistent')
            if (
                mode == 'toggle'
                and self.active_layer == layer_name
                and self._layer_mode == 'toggle'
            ):
                self.deactivate_layer()
                return

            previous = self._snapshot_layer() if mode == 'momentary' else None
            self._cancel_layer_deadline()
            self._layer_generation += 1
            self.active_layer = layer_name
            self.layer_activation_key = activation_key_code
            self.layer_used = False
            self.layer_once = mode == 'once'
            self._layer_mode = mode
            self._layer_once_key = None
            self._momentary_previous = previous
            timeout = (
                self._one_shot_timeout_seconds if deactivate_after is None else deactivate_after
            )
            if self.layer_once and timeout > 0:
                self._layer_deadline = self._clock() + timeout
            logger.info(
                'layer activated',
                extra=self._context(
                    layer=layer_name,
                    mode=mode,
                ),
            )
            if mode != 'momentary':
                notifications.send('Layer Activated', f"Layer '{layer_name}' is now active")
        else:
            logger.warning(
                'layer not found',
                extra=self._context(layer=layer_name),
            )

    def deactivate_layer(self):
        self._cancel_layer_deadline()
        layer = self.active_layer
        mode = self._layer_mode
        self._layer_generation += 1
        self.active_layer = None
        self.layer_activation_key = None
        self.layer_used = False
        self.layer_once = False
        self._layer_mode = None
        self._layer_once_key = None
        self._momentary_previous = None
        logger.info('layer deactivated', extra=self._context(layer=layer))
        if mode != 'momentary':
            if layer:
                notifications.send('Layer Deactivated', f"Layer '{layer}' is now deactivated")
            else:
                notifications.send('Layer Deactivated', 'No layer was active')

    def _handle_activation_key_event(self, event, code):
        event_value = event.event.value
        if self._layer_mode == 'momentary' and code == self.layer_activation_key:
            if event_value == event.key_up:
                self._restore_momentary_layer(code)
            return True
        if self._layer_mode == 'toggle' and code == self.layer_activation_key:
            if event_value == event.key_up:
                self.deactivate_layer()
            return True
        if event_value != event.key_up or self._momentary_previous is None:
            return False

        previous, removed = self._remove_released_momentary(self._momentary_previous, code)
        if removed:
            self._momentary_previous = previous
        return removed

    def _snapshot_layer(self):
        if self.active_layer is None:
            return None
        return LayerSnapshot(
            name=self.active_layer,
            activation_key=self.layer_activation_key,
            mode=self._layer_mode,
            used=self.layer_used,
            one_shot_key=self._layer_once_key,
            deadline=self._layer_deadline,
            previous=self._momentary_previous,
        )

    def _restore_momentary_layer(self, released_key):
        previous = self._momentary_previous
        layer = self.active_layer
        self._layer_generation += 1
        if previous is None:
            self.active_layer = None
            self.layer_activation_key = None
            self.layer_used = False
            self.layer_once = False
            self._layer_mode = None
            self._layer_once_key = None
            self._layer_deadline = None
            self._momentary_previous = None
            restored_layer = None
        else:
            self.active_layer = previous.name
            self.layer_activation_key = previous.activation_key
            self.layer_used = previous.used
            self.layer_once = previous.mode == 'once'
            self._layer_mode = previous.mode
            self._layer_once_key = previous.one_shot_key
            self._layer_deadline = previous.deadline
            self._momentary_previous = previous.previous
            restored_layer = previous.name
        logger.info(
            'momentary layer released',
            extra=self._context(layer=layer, restored_layer=restored_layer),
        )
        if self.layer_once and self._layer_once_key == released_key:
            self.deactivate_layer()

    def _remove_released_momentary(self, snapshot, released_key):
        if snapshot.mode == 'momentary' and snapshot.activation_key == released_key:
            previous = snapshot.previous
            if (
                previous is not None
                and previous.mode == 'once'
                and previous.one_shot_key == released_key
            ):
                previous = previous.previous
            return previous, True
        if snapshot.previous is None:
            return snapshot, False
        previous, removed = self._remove_released_momentary(snapshot.previous, released_key)
        if not removed:
            return snapshot, False
        return replace(snapshot, previous=previous), True

    def _cancel_layer_deadline(self):
        self._layer_deadline = None

    def execute_handler_command(self, command, code):
        command_with_args = command.split()
        command = command_with_args[0]
        if command == 'layer':
            layer_name = command_with_args[1]
            mode = command_with_args[2] if len(command_with_args) > 2 else 'persistent'
            self.activate_layer(layer_name, code, mode=mode)
        elif command == 'default_layer':
            self.deactivate_layer()
        else:
            logger.warning(
                'handler command not found',
                extra=self._context(command=command, key=code),
            )

    def _context(self, **values) -> dict:
        if self.device is not None:
            values['device'] = self.device
        return values
