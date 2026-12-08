"""A build-time smoke check that the toolchain imports."""


def test_toolchain_imports() -> None:
    import json

    assert json.dumps({"ok": 1}) == '{"ok": 1}'
