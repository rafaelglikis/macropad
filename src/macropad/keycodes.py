from evdev import ecodes


def key_names(code: int) -> tuple[str, ...]:
    """Return every evdev KEY_* name of a key code, primary name first.

    evdev gives a code with aliases a sequence of names instead of one string. Codes without a KEY_*
    name, such as BTN_* buttons, have none.
    """
    names = ecodes.KEY.get(code, ())
    return (names,) if isinstance(names, str) else tuple(names)


PRIMARY_KEY_NAMES = {name: key_names(code)[0] for code in ecodes.KEY for name in key_names(code)}
