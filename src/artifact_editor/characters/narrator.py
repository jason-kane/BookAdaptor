"""The narrator has a visual identity only when enabled for this book."""


def narrator_is_character(chapter):
    bookdir = getattr(chapter, 'bookdir', None)
    if not bookdir:
        return False
    from artifact_editor import config
    # Read the book setting directly: chapter settings must not override it,
    # and queued work must see changes made since its Chapter was constructed.
    return config.get_config(bookdir).get('narrator_is_character', False) is True
