from rems.command_policy import commands_enabled


def test_master_permission_requires_explicit_boolean():
    assert commands_enabled({'commands_enabled': True})
    for value in (False, None, 0, 1, 'true', 'false', [], {}):
        assert not commands_enabled({'commands_enabled': value})
    assert not commands_enabled({})
