"""Resolve catalog styles while preserving chapter/book inheritance."""
import logging

log = logging.getLogger(__name__)


def catalog_style(value):
    """Return a registered canonical ID, following merged-style aliases."""
    if not isinstance(value, str) or not value.strip():
        return None
    from styler import styles
    key = styles.resolve_style_key(styles.r, value)
    return key if styles.r.type(key) in ('hash', b'hash') else None


def resolve_image_style(chapter, image):
    """Ignore unavailable overrides and inherit an existing selected style."""
    from artifact_editor import config
    from styler import styles

    def candidates():
        yield 'image', image.get('style')
        try:
            yield 'chapter', chapter.get_chapter_style()
        except ValueError:
            pass
        yield 'book', config.get_config(chapter.bookdir).get('default_style')
        yield 'default', 'none'

    checked = []
    for origin, value in candidates():
        checked.append((origin, value))
        resolved = catalog_style(value)
        if resolved is not None:
            return resolved
        if value:
            log.warning('Image %s: unavailable %s style %r; checking inherited styles',
                        image.get('index'), origin, value)
    # Retain the existing first-use catalog bootstrap, but do not attempt an
    # upgrade for each prose value accidentally left by older director reviews.
    styles.check_upgrade()
    for origin, value in checked:
        resolved = catalog_style(value)
        if resolved is not None:
            return resolved
    raise ValueError('No registered image, chapter, book, or default style is available; select a catalog style before rebuilding')
