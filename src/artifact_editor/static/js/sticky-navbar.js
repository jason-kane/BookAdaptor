(() => {
    const navbar = document.querySelector('.app-navbar');
    const toggle = document.getElementById('sticky-navbar-toggle');
    if (!navbar || !toggle) return;
    const key = 'bookadaptor:sticky-navbar';
    const spacer = document.createElement('div');
    spacer.className = 'app-navbar-spacer';
    spacer.hidden = true;
    spacer.setAttribute('aria-hidden', 'true');
    if (navbar.hasAttribute('slot')) spacer.setAttribute('slot', navbar.getAttribute('slot'));
    navbar.before(spacer);

    function measure() {
        if (!navbar.classList.contains('is-fixed')) return;
        const height = navbar.getBoundingClientRect().height;
        spacer.style.height = `${height}px`;
        document.documentElement.style.setProperty('--app-navbar-height', `${height}px`);
    }
    function apply(pinned) {
        navbar.classList.toggle('is-fixed', pinned);
        toggle.setAttribute('aria-pressed', String(pinned));
        toggle.title = pinned ? 'Unpin navigation bar' : 'Pin navigation bar';
        spacer.hidden = !pinned;
        if (pinned) measure();
        else document.documentElement.style.removeProperty('--app-navbar-height');
        window.dispatchEvent(new Event('navbar:position-changed'));
    }
    try { apply(localStorage.getItem(key) === 'on'); } catch (_) { apply(false); }
    toggle.addEventListener('click', () => {
        const pinned = !navbar.classList.contains('is-fixed');
        apply(pinned);
        try { localStorage.setItem(key, pinned ? 'on' : 'off'); } catch (_) { /* storage is optional */ }
    });
    window.addEventListener('storage', event => { if (event.key === key) apply(event.newValue === 'on'); });
    window.addEventListener('resize', measure);
    if ('ResizeObserver' in window) new ResizeObserver(measure).observe(navbar);
})();
