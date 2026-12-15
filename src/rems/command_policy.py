"""Master equipment command permission; only an explicit JSON boolean enables it."""

def commands_enabled(config):
    return config.get('commands_enabled') is True
