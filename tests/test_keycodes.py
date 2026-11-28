import unittest
from unittest.mock import patch

from evdev import ecodes

from macropad import keycodes


class KeyNamesTests(unittest.TestCase):
    def test_key_names_normalizes_every_evdev_shape(self):
        cases = {
            'single name': ('KEY_A', ('KEY_A',)),
            'tuple of aliases': (
                ('KEY_COFFEE', 'KEY_SCREENLOCK'),
                ('KEY_COFFEE', 'KEY_SCREENLOCK'),
            ),
            'list of aliases': (['KEY_COFFEE', 'KEY_SCREENLOCK'], ('KEY_COFFEE', 'KEY_SCREENLOCK')),
            'empty list': ([], ()),
        }
        for name, (evdev_value, expected) in cases.items():
            with self.subTest(name), patch.object(ecodes, 'KEY', {152: evdev_value}):
                self.assertEqual(expected, keycodes.key_names(152))

    def test_codes_without_a_key_name_have_no_names(self):
        self.assertEqual((), keycodes.key_names(ecodes.BTN_LEFT))

    def test_installed_evdev_aliases_resolve_to_one_primary_name(self):
        names = keycodes.key_names(ecodes.KEY_MUTE)

        self.assertIn('KEY_MUTE', names)
        self.assertIn('KEY_MIN_INTERESTING', names)
        self.assertEqual(
            {names[0]},
            {keycodes.PRIMARY_KEY_NAMES[name] for name in names},
        )

    def test_primary_names_are_all_strings(self):
        for name, primary_name in keycodes.PRIMARY_KEY_NAMES.items():
            self.assertIsInstance(name, str)
            self.assertIsInstance(primary_name, str)


if __name__ == '__main__':
    unittest.main()
