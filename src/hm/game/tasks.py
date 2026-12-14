def _tasks(conf):
    return dict(conf.get('tasks') or {})


def schedule_game_tasks():
    """Rebuild the live schedule from the component configuration files."""
    from ..tasks.catalog import component_specs
    from ..tasks import helper

    for spec in component_specs():
        helper.register_spec(spec)
