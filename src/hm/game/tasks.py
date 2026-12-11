def _tasks(conf):
    return dict(conf.get('tasks') or {})


def schedule_game_tasks():
    from ..tasks.helper import schedule_from_config
    # the import order matters for the order in which the scheduled tasks are being ran for each module
    from .lobby import tasks

    from .heroes import config as heroes_config
    from .guild import config as guild_config
    from .grow import config as grow_config
    from .chat import config as chat_config
    from .social import config as social_config
    from . import config as game_config

    # Social tasks moved to social.json. Drop legacy copies from configuration
    # rows persisted before the move so they cannot win or duplicate.
    game_tasks = _tasks(game_config())
    game_tasks.pop('game.social.check_bonus_links', None)
    chat_tasks = _tasks(chat_config())
    chat_tasks.pop('game.chat.announce_bonus_links', None)

    # from db json config
    schedule_from_config(_tasks(heroes_config()))
    schedule_from_config(_tasks(guild_config()))
    schedule_from_config(_tasks(grow_config()))
    schedule_from_config(game_tasks)
    schedule_from_config(chat_tasks)
    schedule_from_config(_tasks(social_config()))


