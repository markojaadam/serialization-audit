# Changelog

This project follows [Semantic Versioning](https://semver.org). Before 1.0, minor releases may break the API.

## 0.1.2 - 2026-12-24

- Package metadata: added links to the repository, issues and changelog. No code changes.

## 0.1.1 - 2026-12-22

- Fixed a false `ok` when a `time` lost a `tzinfo` without a fixed offset (such as `ZoneInfo`),
  also for such values used as dictionary keys or set members.
- Fixed a false `ok` when a `defaultdict` came back with another `None` or class
  `default_factory`.
- Fixed `include_values=True` output depending on the hash seed for large values containing sets.
- Documented which container type changes are compared inside, and what is not compared.

## 0.1.0 - 2026-12-22

- Initial release: `audit`, `tuple_as_list`, `AuditReport`, `Finding`, `LimitExceeded`.
