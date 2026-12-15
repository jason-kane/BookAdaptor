(() => {
    const tabs = document.getElementById('director-tabs');
    if (!tabs) return;
    function loadProps() {
        const editor = document.getElementById('director-prop-editor');
        if (editor && window.htmx) window.htmx.trigger(editor, 'director-props-open');
    }
    function showLinkedSection(id) {
        const panel = id.startsWith('event-') || id === 'events' ? 'events'
            : id === 'plot' || id === 'tension' ? 'plot'
            : id === 'characters' || id === 'findings' || id === 'props' ? id : 'process';
        tabs.active = panel;
        if (panel === 'props') loadProps();
        if (id) requestAnimationFrame(() => requestAnimationFrame(() => {
            document.getElementById(id)?.scrollIntoView({ block: 'start' });
        }));
    }
    customElements.whenDefined('wa-tab-group').then(() => showLinkedSection(window.location.hash.slice(1)));
    window.addEventListener('hashchange', () => showLinkedSection(window.location.hash.slice(1)));
    tabs.addEventListener('wa-tab-show', event => {
        if (event.target === tabs && tabs.active === 'props') loadProps();
    });
    tabs.addEventListener('click', event => {
        if (event.target.closest('wa-tab[panel="props"]')) loadProps();
        const link = event.target.closest('a[href^="#event-"]');
        if (link) showLinkedSection(link.getAttribute('href').slice(1));
    });
})();
