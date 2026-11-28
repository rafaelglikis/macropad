# Changelog

All notable user-facing changes to Macropad are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Added the `timing.hold_ms` profile setting for the hold threshold, 250 ms by default.

### Changed

- `hold` now runs while the key is still down, once it has been held for the hold threshold, instead of after the
  release. It no longer depends on keyboard key repeat.
- A binding with `hold` and no `double_tap` or `triple_tap` now runs `up` on release without waiting for the multi-tap
  window.
- A long press on a key without a `hold` action now counts as a tap instead of running nothing.
- `down` now runs on every press in bindings that also contain `hold`, `double_tap`, or `triple_tap`.
- A key now keeps the binding its press resolved to until it is released, so a layer change while the key is down no
  longer changes what its repeats and release run.

### Fixed

- Ran `down` and `up` immediately when a binding contains both, so push-to-talk bindings always get a paired press and
  release action instead of losing one of them.
- Accepted keys with two evdev names, such as `KEY_MUTE`, in profiles, `macropad monitor`, and `macropad init`.
- Stopped mouse-button events from crashing a keyboard worker; they are now ignored.
- Rejected a momentary layer key that gains another event from a second profile fragment, which left the layer active
  after the key was released.

## [0.4.1] - 2026-11-22

### Changed

- Moved detailed documentation from the README into `docs/`; CLI messages now link to the online profile reference.

## [0.4.0] - 2026-11-22

### Added

- Added command-selected application context layers with manual-layer priority and safe fallback.

### Fixed

- Automatically reacquire reconnected pads while other same-name devices remain attached, using
  udev events instead of continuous device scans.

## [0.3.0] - 2026-08-02

### Added

- Marked devices with profiles in `macropad monitor` listings.
- Added `macropad service install --action-path` for persisting an explicit profile-action `PATH`.

### Fixed

- Started the user service with the graphical session so desktop actions inherit display access.

## [0.2.1] - 2026-07-20

### Fixed

- Made guided key detection select the primary key from modifier key combinations.

## [0.2.0] - 2026-07-19

### Added

- Added optional profile timing settings for multi-tap resolution and one-shot layer timeouts.
- Added a global `--no-notifications` option that can be persisted in the generated systemd service.
- Added first-class momentary and toggle layer modes.
- Added inline layer command shorthand equivalent to an `up` action.

### Changed

- Moved desktop notification dependencies to the optional `notifications` package extra.
- Made notification backend loading lazy and stopped retrying after a backend failure.
- Changed active layers to fall back to base bindings by default, with per-layer `fallback: none`
  available to preserve layer-only behavior.

### Fixed

- Prevented disabled notifications from producing misleading remediation in `macropad doctor`.

## [0.1.0] - 2026-07-19

### Added

- Added Linux evdev keyboard interception by exact device name, including multi-node devices,
  disconnect handling, hotplug recovery, and per-device worker processes.
- Added strict version 1 YAML profiles with shorthand commands, `down`, `up`, `hold`, `double_tap`,
  and `triple_tap` events, persistent and one-shot layers, inline layers, and mergeable fragments.
- Added transactional profile loading, editor-safe automatic reloads, per-device restart backoff, and
  graceful bounded shutdown while preserving the last valid configuration after reload failures.
- Added detached trusted-shell action execution with an eight-action per-worker limit, contextual
  runtime logging, and opt-in action output debugging.
- Added `validate`, `doctor`, `monitor`, `init`, `status`, and `service` command workflows alongside
  foreground listening and global verbose/debug logging controls.
- Added XDG-aware profile discovery with the `~/.config/macropad/profiles/` default and legacy
  fallback behavior.
- Added desktop notifications for layer transitions and profile reload results, with nonfatal
  backend initialization for headless sessions.
- Added atomic systemd user-service installation and removal, live journal access, runtime worker
  status over a protected local socket, and cooperative SIGTERM handling.
- Added isolated wheel, service, guided-initialization, and systemd smoke tests plus CI coverage for
  Python 3.10 through 3.14.
- Published the `poor-mans-macropad` distribution to PyPI with `macropad` console and module entry
  points, MIT licensing, release automation, and artifact verification.

[Unreleased]: https://github.com/rafaelglikis/macropad/compare/v0.4.1...HEAD
[0.4.1]: https://github.com/rafaelglikis/macropad/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/rafaelglikis/macropad/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/rafaelglikis/macropad/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/rafaelglikis/macropad/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/rafaelglikis/macropad/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/rafaelglikis/macropad/releases/tag/v0.1.0
