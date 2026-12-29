(() => {
    const panel = document.getElementById('navbar-disk-capacity');
    const trigger = document.querySelector('.navbar-disk-trigger');
    const queues = document.getElementById('navbar-queue-details');
    if (!panel || !trigger) return;

    document.addEventListener('click', event => {
        if (!panel.matches(':popover-open')) return;
        // Queue controls and panels can be used while disk capacity is open.
        const insideNavbarPanels = event.composedPath().some(node =>
            node === panel || node === trigger || node.matches?.('.navbar-queues'));
        if (!insideNavbarPanels) panel.hidePopover();
    }, {capture: true});

    document.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || event.defaultPrevented || !panel.matches(':popover-open')) return;
        if (queues?.matches(':popover-open') && document.activeElement?.closest('.navbar-queues')) return;
        const focusWasInside = panel.contains(document.activeElement);
        panel.hidePopover();
        if (focusWasInside) trigger.focus({preventScroll: true});
        event.preventDefault();
    });
})();
