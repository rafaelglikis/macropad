import signal
import subprocess
import unittest
from unittest.mock import Mock, patch

from evdev import InputEvent, ecodes

from macropad import profiles
from macropad.handlers import KeyboardHandler


class FakeClock:
    def __init__(self):
        self.current_time = 0.0

    def __call__(self):
        return self.current_time

    def advance(self, seconds):
        self.current_time += seconds


class KeyboardHandlerLayerTests(unittest.TestCase):
    def setUp(self):
        self.send_notification = patch('macropad.notifications.send').start()
        self.addCleanup(patch.stopall)
        self.clock = FakeClock()
        self.action_executor = Mock()
        self.run_command = self.action_executor.submit

    @staticmethod
    def _keyboard_config(bindings, timing=None, layers=None, context=None):
        profile_data = {
            'device': 'Test Device',
            'version': 1,
            'bindings': bindings,
        }
        if timing is not None:
            profile_data['timing'] = timing
        if layers is not None:
            profile_data['layers'] = layers
        if context is not None:
            profile_data['context'] = context
        return profiles.validate_profile_data(profile_data).keyboard

    def _create_handler(self, layer_binding, timing=None):
        return KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': {'up': '^layer mod once'},
                    'KEY_T': {
                        'up': 'base-command',
                        'layers': {
                            'mod': layer_binding,
                        },
                    },
                },
                timing,
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

    @staticmethod
    def _event(code, value):
        return InputEvent(0, 0, ecodes.EV_KEY, code, value)

    def _activate_layer(self, handler):
        handler.handle(self._event(ecodes.KEY_SPACE, 1))
        handler.handle(self._event(ecodes.KEY_SPACE, 0))
        self.assertEqual('mod', handler.active_layer)

    def _advance(self, handler, seconds):
        self.clock.advance(seconds)
        handler.tick()

    def _tap(self, handler, key_code):
        handler.handle(self._event(key_code, 1))
        handler.handle(self._event(key_code, 0))

    def assert_submitted_commands(self, *commands):
        self.assertEqual(
            list(commands),
            [submission.args[0] for submission in self.run_command.call_args_list],
        )

    def test_one_shot_up_binding_stays_active_until_key_release(self):
        handler = self._create_handler({'up': ['layer-command-1', 'layer-command-2']})
        self._activate_layer(handler)

        handler.handle(self._event(ecodes.KEY_T, 1))

        self.assertEqual('mod', handler.active_layer)
        self.run_command.assert_not_called()

        handler.handle(self._event(ecodes.KEY_T, 0))

        self.assert_submitted_commands('layer-command-1', 'layer-command-2')
        self.assertIsNone(handler.active_layer)

    def test_action_submission_logs_device_key_and_event_context(self):
        handler = KeyboardHandler(
            self._keyboard_config({'KEY_A': {'up': 'a-command'}}),
            clock=self.clock,
            action_executor=self.action_executor,
            device='Test Device',
        )

        with patch('macropad.handlers.logger') as logger:
            handler.handle(self._event(ecodes.KEY_A, 0))

        logger.info.assert_called_once_with(
            'submitting action',
            extra={
                'key': 'KEY_A',
                'event': 'up',
                'command': 'a-command',
                'layer': 'base',
                'device': 'Test Device',
            },
        )
        self.run_command.assert_called_once_with(
            'a-command',
            key='KEY_A',
            event='up',
            layer='base',
        )

    def test_context_layer_is_selected_on_press_and_latched_until_release(self):
        context_resolver = Mock(side_effect=['org.kde.konsole', 'jetbrains-phpstorm'])
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_A': 'base-command'},
                layers={
                    'konsole': {'bindings': {'KEY_A': 'konsole-command'}},
                    'phpstorm': {'bindings': {'KEY_A': 'phpstorm-command'}},
                },
                context={
                    'command': 'active-window-class',
                    'layers': {
                        'org.kde.konsole': 'konsole',
                        'jetbrains-phpstorm': 'phpstorm',
                    },
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
            context_resolver=context_resolver,
        )

        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_A, 0))
        self.assert_submitted_commands('konsole-command')
        context_resolver.assert_called_once_with('active-window-class')

        self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('konsole-command', 'phpstorm-command')
        self.assertEqual(2, context_resolver.call_count)

    def test_manual_layer_takes_priority_over_context_layer(self):
        context_resolver = Mock(return_value='org.kde.konsole')
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': '^layer manual',
                    'KEY_A': 'base-command',
                },
                layers={
                    'manual': {'bindings': {'KEY_A': 'manual-command'}},
                    'konsole': {'bindings': {'KEY_A': 'konsole-command'}},
                },
                context={
                    'command': 'active-window-class',
                    'layers': {'org.kde.konsole': 'konsole'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
            context_resolver=context_resolver,
        )
        self._tap(handler, ecodes.KEY_SPACE)

        self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('manual-command')

    def test_manual_layer_falls_back_to_context_layer_before_base(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': '^layer manual',
                    'KEY_A': 'base-command',
                },
                layers={
                    'manual': {'fallback': 'base'},
                    'konsole': {'bindings': {'KEY_A': 'konsole-command'}},
                },
                context={
                    'command': 'active-window-class',
                    'layers': {'org.kde.konsole': 'konsole'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
            context_resolver=Mock(return_value='org.kde.konsole'),
        )
        self._tap(handler, ecodes.KEY_SPACE)

        self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('konsole-command')

    def test_unknown_context_falls_back_to_base_binding(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_A': 'base-command'},
                layers={'konsole': {'bindings': {'KEY_A': 'konsole-command'}}},
                context={
                    'command': 'active-window-class',
                    'layers': {'org.kde.konsole': 'konsole'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
            context_resolver=Mock(return_value='unknown-app'),
        )

        self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('base-command')

    def test_context_command_output_selects_layer_with_bounded_lookup(self):
        start_context_command = patch('macropad.handlers.subprocess.Popen').start()
        process = start_context_command.return_value
        process.communicate.return_value = ('org.kde.konsole\n', '')
        process.returncode = 0
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_A': 'base-command'},
                layers={'konsole': {'bindings': {'KEY_A': 'konsole-command'}}},
                context={
                    'command': 'active-window-class',
                    'layers': {'org.kde.konsole': 'konsole'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('konsole-command')
        start_context_command.assert_called_once_with(
            'active-window-class',
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            errors='replace',
            start_new_session=True,
        )
        process.communicate.assert_called_once_with(timeout=0.1)

    def test_context_command_timeout_kills_process_group_and_falls_back(self):
        start_context_command = patch('macropad.handlers.subprocess.Popen').start()
        kill_process_group = patch('macropad.handlers.os.killpg').start()
        process = start_context_command.return_value
        process.pid = 42
        process.communicate.side_effect = subprocess.TimeoutExpired('active-window-class', 0.1)
        process.wait.side_effect = subprocess.TimeoutExpired('active-window-class', 0.1)
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_A': 'base-command'},
                layers={'konsole': {'bindings': {'KEY_A': 'konsole-command'}}},
                context={
                    'command': 'active-window-class',
                    'layers': {'org.kde.konsole': 'konsole'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        with self.assertLogs('macropad.handlers', level='WARNING'):
            self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('base-command')
        kill_process_group.assert_called_once_with(42, signal.SIGKILL)
        process.stdout.close.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=0.1)
        process.communicate.assert_called_once_with(timeout=0.1)

    def test_active_layer_falls_back_to_base_binding_by_default(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': '^layer mod',
                    'KEY_A': 'base-command',
                },
                layers={'mod': {'fallback': 'base'}},
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        self._tap(handler, ecodes.KEY_SPACE)

        self._tap(handler, ecodes.KEY_A)

        self.run_command.assert_called_once_with(
            'base-command',
            key='KEY_A',
            event='up',
            layer='base',
        )
        self.assertEqual('mod', handler.active_layer)

    def test_layer_can_disable_base_fallback(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': '^layer mod',
                    'KEY_A': 'base-command',
                },
                layers={'mod': {'fallback': 'none'}},
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        self._tap(handler, ecodes.KEY_SPACE)

        self._tap(handler, ecodes.KEY_A)

        self.run_command.assert_not_called()
        self.assertEqual('mod', handler.active_layer)

    def test_base_fallback_consumes_one_shot_layer(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': '^layer mod once',
                    'KEY_A': 'base-command',
                },
                layers={'mod': {'fallback': 'base'}},
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        self._tap(handler, ecodes.KEY_SPACE)

        self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('base-command')
        self.assertIsNone(handler.active_layer)

    def test_fallback_disabled_key_does_not_consume_one_shot_layer(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': '^layer mod once',
                    'KEY_A': 'base-command',
                },
                layers={'mod': {'fallback': 'none'}},
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        self._tap(handler, ecodes.KEY_SPACE)

        self._tap(handler, ecodes.KEY_A)

        self.run_command.assert_not_called()
        self.assertEqual('mod', handler.active_layer)

    def test_toggle_activation_key_turns_off_fallback_disabled_layer(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_SPACE': '^layer mod toggle'},
                layers={'mod': {'fallback': 'none'}},
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        self._tap(handler, ecodes.KEY_SPACE)
        self.assertEqual('mod', handler.active_layer)
        self._tap(handler, ecodes.KEY_SPACE)

        self.assertIsNone(handler.active_layer)
        self.assertEqual(2, self.send_notification.call_count)

    def test_momentary_layer_restores_previous_layer_without_notifications(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_P': '^layer persistent',
                    'KEY_SPACE': {'down': '^layer mod momentary'},
                },
                layers={
                    'persistent': {'fallback': 'base'},
                    'mod': {'fallback': 'base'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        self._tap(handler, ecodes.KEY_P)
        self.send_notification.reset_mock()

        handler.handle(self._event(ecodes.KEY_SPACE, 1))
        handler.handle(self._event(ecodes.KEY_SPACE, 2))
        self.assertEqual('mod', handler.active_layer)
        handler.handle(self._event(ecodes.KEY_SPACE, 0))

        self.assertEqual('persistent', handler.active_layer)
        self.send_notification.assert_not_called()

    def test_momentary_release_completes_previous_one_shot_claim(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': '^layer mod once',
                    'KEY_A': {'down': '^layer navigation momentary'},
                },
                layers={
                    'mod': {'fallback': 'base'},
                    'navigation': {'fallback': 'base'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        self._tap(handler, ecodes.KEY_SPACE)

        handler.handle(self._event(ecodes.KEY_A, 1))
        self.assertEqual('navigation', handler.active_layer)
        handler.handle(self._event(ecodes.KEY_A, 0))

        self.assertIsNone(handler.active_layer)

    def test_nested_momentary_release_skips_layer_whose_key_was_released(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {'down': '^layer mod momentary'},
                    'KEY_B': {'down': '^layer navigation momentary'},
                },
                layers={
                    'mod': {
                        'bindings': {
                            'KEY_B': {'down': '^layer navigation momentary'},
                        }
                    },
                    'navigation': {'fallback': 'base'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_B, 1))
        self.assertEqual('navigation', handler.active_layer)
        handler.handle(self._event(ecodes.KEY_A, 0))
        handler.handle(self._event(ecodes.KEY_B, 0))

        self.assertIsNone(handler.active_layer)
        self.send_notification.assert_not_called()

    def test_later_toggle_transition_supersedes_momentary_restoration(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_SPACE': {'down': '^layer mod momentary'},
                    'KEY_T': '^layer navigation toggle',
                },
                layers={
                    'mod': {
                        'bindings': {
                            'KEY_T': '^layer navigation toggle',
                        }
                    },
                    'navigation': {'fallback': 'none'},
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_SPACE, 1))
        self._tap(handler, ecodes.KEY_T)
        handler.handle(self._event(ecodes.KEY_SPACE, 0))

        self.assertEqual('navigation', handler.active_layer)

    def test_momentary_release_invalidates_delayed_layer_action(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_SPACE': {'down': '^layer mod momentary'}},
                layers={
                    'mod': {
                        'fallback': 'none',
                        'bindings': {
                            'KEY_T': {
                                'up': 'layer-command',
                                'double_tap': 'layer-double-command',
                            }
                        },
                    }
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_SPACE, 1))
        self._tap(handler, ecodes.KEY_T)
        handler.handle(self._event(ecodes.KEY_SPACE, 0))
        self._advance(handler, 0.3)

        self.run_command.assert_not_called()
        self.assertIsNone(handler.active_layer)

    def test_delayed_base_action_keeps_base_layer_context_after_layer_activation(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {
                        'up': 'a-command',
                        'double_tap': 'double-a-command',
                    },
                    'KEY_SPACE': {'up': '^layer mod'},
                    'KEY_T': {
                        'up': 'base-command',
                        'layers': {'mod': {'up': 'layer-command'}},
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_A, 0))

        handler.activate_layer('mod', 'KEY_SPACE')
        self._advance(handler, 0.3)

        self.run_command.assert_called_once_with(
            'a-command',
            key='KEY_A',
            event='up',
            layer='base',
        )

    def test_one_shot_down_binding_does_not_fall_through_on_release(self):
        handler = self._create_handler({'down': 'layer-command'})
        self._activate_layer(handler)

        handler.handle(self._event(ecodes.KEY_T, 1))

        self.assert_submitted_commands('layer-command')
        self.assertEqual('mod', handler.active_layer)

        handler.handle(self._event(ecodes.KEY_T, 0))

        self.assert_submitted_commands('layer-command')
        self.assertIsNone(handler.active_layer)

    def test_stale_debounced_event_does_not_affect_reactivated_layer(self):
        handler = self._create_handler(
            {
                'up': 'layer-up-command',
                'double_tap': 'layer-double-tap-command',
            }
        )
        self._activate_layer(handler)
        handler.handle(self._event(ecodes.KEY_T, 1))
        handler.handle(self._event(ecodes.KEY_T, 0))

        handler.deactivate_layer()
        handler.activate_layer('mod', 'KEY_SPACE')
        self._advance(handler, 0.3)

        self.run_command.assert_not_called()
        self.assertEqual('mod', handler.active_layer)

    def test_previous_timeout_does_not_deactivate_reactivated_layer(self):
        handler = self._create_handler({'up': 'layer-command'})
        handler.activate_layer('mod', 'KEY_SPACE', once=True, deactivate_after=0.05)

        handler.activate_layer('mod', 'KEY_SPACE')
        self._advance(handler, 0.1)

        self.assertEqual('mod', handler.active_layer)

    def test_one_shot_layer_deactivates_when_deadline_passes(self):
        handler = self._create_handler({'up': 'layer-command'})
        handler.activate_layer('mod', 'KEY_SPACE', once=True, deactivate_after=0.05)

        self._advance(handler, 0.04)
        self.assertEqual('mod', handler.active_layer)

        self._advance(handler, 0.02)
        self.assertIsNone(handler.active_layer)

    def test_default_one_shot_timeout_preserves_existing_behavior(self):
        handler = self._create_handler({'up': 'layer-command'})
        self._activate_layer(handler)

        self._advance(handler, 4.9)
        self.assertEqual('mod', handler.active_layer)

        self._advance(handler, 0.2)
        self.assertIsNone(handler.active_layer)

    def test_configured_one_shot_timeout_controls_layer_deadline(self):
        handler = self._create_handler(
            {'up': 'layer-command'},
            timing={'one_shot_timeout_ms': 50},
        )
        self._activate_layer(handler)

        self._advance(handler, 0.04)
        self.assertEqual('mod', handler.active_layer)

        self._advance(handler, 0.02)
        self.assertIsNone(handler.active_layer)

    def test_one_shot_hold_binding_keeps_layer_until_key_release(self):
        handler = self._create_handler(
            {
                'up': 'layer-up-command',
                'hold': 'layer-hold-command',
            }
        )
        self._activate_layer(handler)

        handler.handle(self._event(ecodes.KEY_T, 1))
        self._advance(handler, 0.25)

        self.assert_submitted_commands('layer-hold-command')
        self.assertEqual('mod', handler.active_layer)

        handler.handle(self._event(ecodes.KEY_T, 0))

        self.assert_submitted_commands('layer-hold-command')
        self.assertIsNone(handler.active_layer)

    def test_one_shot_layer_supports_debounced_double_tap(self):
        handler = self._create_handler(
            {
                'up': 'layer-up-command',
                'double_tap': 'layer-double-tap-command',
            }
        )
        self._activate_layer(handler)

        handler.handle(self._event(ecodes.KEY_T, 1))
        handler.handle(self._event(ecodes.KEY_T, 0))
        handler.handle(self._event(ecodes.KEY_T, 1))
        handler.handle(self._event(ecodes.KEY_T, 0))
        self._advance(handler, 0.3)

        self.assert_submitted_commands('layer-double-tap-command')
        self.assertIsNone(handler.active_layer)

    def test_one_shot_layer_supports_double_tap_only_binding(self):
        handler = self._create_handler(
            {
                'double_tap': 'layer-double-tap-command',
            }
        )
        self._activate_layer(handler)

        handler.handle(self._event(ecodes.KEY_T, 1))
        handler.handle(self._event(ecodes.KEY_T, 0))
        handler.handle(self._event(ecodes.KEY_T, 1))
        handler.handle(self._event(ecodes.KEY_T, 0))

        self.run_command.assert_not_called()
        self.assertEqual('mod', handler.active_layer)

        self._advance(handler, 0.3)

        self.assert_submitted_commands('layer-double-tap-command')
        self.assertIsNone(handler.active_layer)

    def test_one_shot_layer_supports_triple_tap_only_binding(self):
        handler = self._create_handler(
            {
                'triple_tap': 'layer-triple-tap-command',
            }
        )
        self._activate_layer(handler)

        for _ in range(3):
            handler.handle(self._event(ecodes.KEY_T, 1))
            handler.handle(self._event(ecodes.KEY_T, 0))

        self.run_command.assert_not_called()
        self.assertEqual('mod', handler.active_layer)

        self._advance(handler, 0.3)

        self.assert_submitted_commands('layer-triple-tap-command')
        self.assertIsNone(handler.active_layer)

    def test_one_shot_timeout_is_cancelled_while_key_is_in_progress(self):
        handler = self._create_handler({'up': 'layer-command'})
        handler.activate_layer('mod', 'KEY_SPACE', once=True, deactivate_after=0.05)

        handler.handle(self._event(ecodes.KEY_T, 1))
        self._advance(handler, 0.1)

        self.assertEqual('mod', handler.active_layer)

        handler.handle(self._event(ecodes.KEY_T, 0))

        self.assert_submitted_commands('layer-command')
        self.assertIsNone(handler.active_layer)

    def test_debounce_is_independent_for_each_key(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {
                        'up': 'a-command',
                        'double_tap': 'a-double-tap-command',
                    },
                    'KEY_B': {
                        'up': 'b-command',
                        'double_tap': 'b-double-tap-command',
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_A, 0))
        handler.handle(self._event(ecodes.KEY_B, 1))
        handler.handle(self._event(ecodes.KEY_B, 0))
        self.run_command.assert_not_called()

        self._advance(handler, 0.3)

        self.assertCountEqual(
            ['a-command', 'b-command'],
            [submission.args[0] for submission in self.run_command.call_args_list],
        )

    def test_debounce_deadline_moves_to_latest_event(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {
                        'up': 'a-command',
                        'double_tap': 'a-double-tap-command',
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 0.15)
        handler.handle(self._event(ecodes.KEY_A, 0))
        self._advance(handler, 0.1)

        self.run_command.assert_not_called()

        self._advance(handler, 0.11)
        self.assert_submitted_commands('a-command')

    def test_configured_multi_tap_window_controls_resolution_deadline(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {
                        'up': 'a-command',
                        'double_tap': 'a-double-tap-command',
                    },
                },
                timing={'multi_tap_ms': 500},
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_A, 0))

        self._advance(handler, 0.3)
        self.run_command.assert_not_called()

        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_A, 0))
        self._advance(handler, 0.49)
        self.run_command.assert_not_called()

        self._advance(handler, 0.02)
        self.assert_submitted_commands('a-double-tap-command')

    def test_tap_history_is_independent_for_each_key(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {
                        'up': 'a-command',
                        'double_tap': 'a-double-tap-command',
                    },
                    'KEY_B': {
                        'up': 'b-command',
                        'double_tap': 'b-double-tap-command',
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        for _ in range(2):
            handler.handle(self._event(ecodes.KEY_A, 1))
            handler.handle(self._event(ecodes.KEY_A, 0))
            handler.handle(self._event(ecodes.KEY_B, 1))
            handler.handle(self._event(ecodes.KEY_B, 0))
        self._advance(handler, 0.3)

        self.assertCountEqual(
            ['a-double-tap-command', 'b-double-tap-command'],
            [submission.args[0] for submission in self.run_command.call_args_list],
        )

    def test_down_only_binding_repeats_for_key_hold_events(self):
        handler = KeyboardHandler(
            self._keyboard_config({'KEY_A': {'down': 'repeat-command'}}),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_A, 2))
        handler.handle(self._event(ecodes.KEY_A, 2))
        handler.handle(self._event(ecodes.KEY_A, 0))

        self.assert_submitted_commands(*(['repeat-command'] * 3))

    def test_aliased_key_runs_binding_written_with_either_name(self):
        for key_name in ('KEY_MUTE', 'KEY_MIN_INTERESTING'):
            with self.subTest(key_name):
                self.run_command.reset_mock()
                handler = KeyboardHandler(
                    self._keyboard_config({key_name: 'mute-command'}),
                    clock=self.clock,
                    action_executor=self.action_executor,
                )

                self._tap(handler, ecodes.KEY_MUTE)

                self.assert_submitted_commands('mute-command')

    def test_button_events_are_ignored(self):
        handler = KeyboardHandler(
            self._keyboard_config({'KEY_A': 'a-command'}),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        self._tap(handler, ecodes.BTN_LEFT)
        self._tap(handler, ecodes.KEY_A)

        self.assert_submitted_commands('a-command')

    def test_down_and_up_binding_runs_each_event_immediately(self):
        cases = {
            'quick tap': [1, 0],
            'held with key repeat': [1, 2, 2, 0],
        }
        for name, event_values in cases.items():
            with self.subTest(name):
                self.run_command.reset_mock()
                handler = KeyboardHandler(
                    self._keyboard_config(
                        {
                            'KEY_A': {
                                'down': 'press-command',
                                'up': 'release-command',
                            },
                        }
                    ),
                    clock=self.clock,
                    action_executor=self.action_executor,
                )

                handler.handle(self._event(ecodes.KEY_A, event_values[0]))
                self.assert_submitted_commands('press-command')
                for event_value in event_values[1:]:
                    handler.handle(self._event(ecodes.KEY_A, event_value))

                self.assert_submitted_commands('press-command', 'release-command')
                self._advance(handler, 0.3)
                self.assert_submitted_commands('press-command', 'release-command')

    def _hold_handler(self, binding, timing=None):
        return KeyboardHandler(
            self._keyboard_config({'KEY_A': binding}, timing),
            clock=self.clock,
            action_executor=self.action_executor,
        )

    def test_hold_runs_once_while_held_and_release_runs_nothing(self):
        handler = self._hold_handler({'up': 'up-command', 'hold': 'hold-command'})

        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 0.24)
        self.run_command.assert_not_called()

        self._advance(handler, 0.01)
        self.assert_submitted_commands('hold-command')

        handler.handle(self._event(ecodes.KEY_A, 2))
        self._advance(handler, 1)
        handler.handle(self._event(ecodes.KEY_A, 0))
        self._advance(handler, 1)
        self.assert_submitted_commands('hold-command')

        self._tap(handler, ecodes.KEY_A)
        self.assert_submitted_commands('hold-command', 'up-command')

    def test_hold_does_not_need_key_repeat_events(self):
        cases = {
            'no key repeat': [],
            'key repeat before the threshold': [2, 2],
        }
        for name, repeat_values in cases.items():
            with self.subTest(name):
                self.run_command.reset_mock()
                handler = self._hold_handler({'hold': 'hold-command'})

                handler.handle(self._event(ecodes.KEY_A, 1))
                for repeat_value in repeat_values:
                    handler.handle(self._event(ecodes.KEY_A, repeat_value))
                self.run_command.assert_not_called()

                self._advance(handler, 0.25)
                self.assert_submitted_commands('hold-command')

    def test_release_before_hold_threshold_runs_up_without_waiting(self):
        handler = self._hold_handler({'up': 'up-command', 'hold': 'hold-command'})

        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 0.24)
        handler.handle(self._event(ecodes.KEY_A, 0))

        self.assert_submitted_commands('up-command')
        self._advance(handler, 1)
        self.assert_submitted_commands('up-command')

    def test_configured_hold_threshold_controls_hold(self):
        handler = self._hold_handler(
            {'up': 'up-command', 'hold': 'hold-command'},
            timing={'hold_ms': 600},
        )

        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 0.59)
        self.run_command.assert_not_called()

        self._advance(handler, 0.01)
        self.assert_submitted_commands('hold-command')

    def test_hold_with_multi_tap_binding_resolves_one_event_per_sequence(self):
        binding = {
            'up': 'up-command',
            'double_tap': 'double-tap-command',
            'hold': 'hold-command',
        }
        # Each step is a key event value followed by the seconds to wait after it.
        cases = {
            'held first press': ([(1, 0.25), (0, 0.3)], ['hold-command']),
            'single tap waits for the multi-tap window': ([(1, 0.05), (0, 0.3)], ['up-command']),
            'double tap': ([(1, 0.05), (0, 0.05), (1, 0.05), (0, 0.3)], ['double-tap-command']),
            'tap then long press is a double tap': (
                [(1, 0.05), (0, 0.05), (1, 0.5), (0, 0.3)],
                ['double-tap-command'],
            ),
        }
        for name, (steps, expected_commands) in cases.items():
            with self.subTest(name):
                self.run_command.reset_mock()
                handler = self._hold_handler(binding)

                for event_value, seconds in steps:
                    handler.handle(self._event(ecodes.KEY_A, event_value))
                    self._advance(handler, seconds)

                self.assert_submitted_commands(*expected_commands)

    def test_single_tap_on_multi_tap_binding_is_not_resolved_early(self):
        handler = self._hold_handler({'up': 'up-command', 'double_tap': 'double-tap-command'})

        self._tap(handler, ecodes.KEY_A)
        self._advance(handler, 0.19)
        self.run_command.assert_not_called()

        self._advance(handler, 0.01)
        self.assert_submitted_commands('up-command')

    def test_long_press_without_hold_binding_counts_as_a_tap(self):
        handler = self._hold_handler({'up': 'up-command', 'double_tap': 'double-tap-command'})

        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 1)
        handler.handle(self._event(ecodes.KEY_A, 2))
        handler.handle(self._event(ecodes.KEY_A, 0))
        self._advance(handler, 0.2)

        self.assert_submitted_commands('up-command')

    def test_down_runs_on_press_beside_hold(self):
        handler = self._hold_handler({'down': 'down-command', 'hold': 'hold-command'})

        handler.handle(self._event(ecodes.KEY_A, 1))
        self.assert_submitted_commands('down-command')

        handler.handle(self._event(ecodes.KEY_A, 2))
        self._advance(handler, 0.25)
        handler.handle(self._event(ecodes.KEY_A, 0))

        self.assert_submitted_commands('down-command', 'hold-command')

    def test_layer_activated_by_hold_ignores_the_rest_of_that_press(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_V': {
                        'up': '^layer mod once',
                        'hold': '^layer mod',
                        'layers': {
                            'mod': {'up': '^default_layer'},
                        },
                    },
                    'KEY_A': {
                        'hold': '^layer repeat',
                        'layers': {
                            'repeat': {'down': 'repeat-command'},
                        },
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        for key_code, layer_name in ((ecodes.KEY_V, 'mod'), (ecodes.KEY_A, 'repeat')):
            with self.subTest(layer_name):
                handler.handle(self._event(key_code, 1))
                self._advance(handler, 0.25)
                self.assertEqual(layer_name, handler.active_layer)

                handler.handle(self._event(key_code, 2))
                handler.handle(self._event(key_code, 0))
                self._advance(handler, 0.3)

                self.assertEqual(layer_name, handler.active_layer)
                self.run_command.assert_not_called()
                handler.deactivate_layer()

    def test_hold_is_dropped_when_its_momentary_layer_ends_first(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_M': {'down': '^layer mod momentary'}},
                layers={
                    'mod': {
                        'fallback': 'none',
                        'bindings': {
                            'KEY_A': {'hold': 'layer-hold-command'},
                        },
                    },
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_M, 1))
        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 0.1)
        handler.handle(self._event(ecodes.KEY_M, 0))
        self._advance(handler, 0.3)
        handler.handle(self._event(ecodes.KEY_A, 0))
        self._advance(handler, 0.3)

        self.run_command.assert_not_called()
        self.assertIsNone(handler.active_layer)

    def test_hold_does_not_run_after_a_release_without_a_binding(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {'KEY_A': {'hold': 'hold-command'}},
                layers={
                    'mod': {
                        'fallback': 'none',
                        'bindings': {
                            'KEY_B': 'layer-command',
                        },
                    },
                },
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )

        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.activate_layer('mod', 'KEY_SPACE')
        handler.handle(self._event(ecodes.KEY_A, 0))
        self._advance(handler, 0.3)

        self.run_command.assert_not_called()

    def test_release_runs_up_of_the_binding_its_press_resolved(self):
        push_to_talk = {
            'down': 'unmute-command',
            'up': 'mute-command',
        }
        cases = {
            'momentary layer released first': (
                {
                    'KEY_SPACE': {'down': '^layer mod momentary'},
                    'KEY_M': {
                        'up': 'base-command',
                        'layers': {
                            'mod': push_to_talk,
                        },
                    },
                },
                {'mod': {'fallback': 'base'}},
                (
                    (ecodes.KEY_SPACE, 1),
                    (ecodes.KEY_M, 1),
                    (ecodes.KEY_SPACE, 0),
                    (ecodes.KEY_M, 0),
                ),
            ),
            'layer without fallback activated while down': (
                {
                    'KEY_SPACE': {'down': '^layer mod'},
                    'KEY_M': push_to_talk,
                },
                {'mod': {'fallback': 'none'}},
                (
                    (ecodes.KEY_M, 1),
                    (ecodes.KEY_SPACE, 1),
                    (ecodes.KEY_M, 2),
                    (ecodes.KEY_M, 0),
                ),
            ),
        }
        for name, (bindings, layers, events) in cases.items():
            with self.subTest(name):
                self.run_command.reset_mock()
                handler = KeyboardHandler(
                    self._keyboard_config(bindings, layers=layers),
                    clock=self.clock,
                    action_executor=self.action_executor,
                )

                for key_code, value in events:
                    handler.handle(self._event(key_code, value))

                self.assert_submitted_commands('unmute-command', 'mute-command')

    def test_down_that_changes_the_layer_does_not_drop_its_own_hold(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {
                        'up': 'base-command',
                        'layers': {
                            'mod': {
                                'down': '^default_layer',
                                'hold': 'hold-command',
                            },
                        },
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        handler.activate_layer('mod', 'KEY_SPACE')

        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 0.25)
        handler.handle(self._event(ecodes.KEY_A, 0))

        self.assertIsNone(handler.active_layer)
        self.assert_submitted_commands('hold-command')

    def test_forgotten_pressed_key_runs_no_hold_and_keeps_released_taps(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {'hold': 'hold-command'},
                    'KEY_B': {
                        'up': 'tap-command',
                        'double_tap': 'double-tap-command',
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        handler.handle(self._event(ecodes.KEY_A, 1))
        self._tap(handler, ecodes.KEY_B)

        handler.forget_pressed_keys()
        self._advance(handler, 0.3)

        self.assert_submitted_commands('tap-command')

    def test_press_after_a_lost_release_starts_a_new_press(self):
        handler = KeyboardHandler(
            self._keyboard_config(
                {
                    'KEY_A': {
                        'hold': 'hold-command',
                        'layers': {
                            'mod': {
                                'down': 'unmute-command',
                                'up': 'mute-command',
                            },
                        },
                    },
                }
            ),
            clock=self.clock,
            action_executor=self.action_executor,
        )
        handler.handle(self._event(ecodes.KEY_A, 1))
        self._advance(handler, 0.25)
        handler.activate_layer('mod', 'KEY_SPACE')

        handler.handle(self._event(ecodes.KEY_A, 1))
        handler.handle(self._event(ecodes.KEY_A, 0))

        self.assert_submitted_commands('hold-command', 'unmute-command', 'mute-command')


if __name__ == '__main__':
    unittest.main()
