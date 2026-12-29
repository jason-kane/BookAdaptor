(() => {
    const home = document.querySelector('.navbar-queue-home');
    const trigger = home?.querySelector('.navbar-queue-trigger');
    const popup = document.getElementById('navbar-queue-details');
    if (!trigger || !popup) return;

    function showUtilization(utilization) {
        if (utilization === null) {
            delete home.dataset.gpuUtilization;
            home.style.removeProperty('--queue-gpu-color');
            home.title = 'Task queues · GPU utilization unavailable';
            return;
        }
        const percent = Math.round(utilization);
        const hue = 145 - 137 * utilization / 100;
        home.dataset.gpuUtilization = percent;
        home.style.setProperty('--queue-gpu-color', `hsl(${hue} 75% 55%)`);
        home.title = `Task queues · GPU utilization ${percent}%`;
    }

    showUtilization(null);
    document.addEventListener('task:gpu-utilization', ({detail}) => showUtilization(detail));

    for (const label of home.querySelectorAll('[data-model-source]')) {
        const model = popup.querySelector(label.dataset.modelSource);
        function updateModel() {
            label.textContent = model.textContent.trim();
        }
        updateModel();
        new MutationObserver(updateModel).observe(model, {childList: true});
    }

    for (const chart of home.querySelectorAll('.navbar-queue-sparkline')) {
        const count = document.getElementById(chart.dataset.countSource);
        const context = chart.getContext('2d');
        const label = chart.getAttribute('aria-label');
        const history = [];

        function updateSparkline() {
            const total = Number(count.dataset.queueTotal);
            const available = Number.isFinite(total);
            const description = available ? `${label} · ${total} active or queued` : `${label} unavailable`;
            chart.setAttribute('aria-label', description);
            chart.title = description;
            context.clearRect(0, 0, chart.width, chart.height);
            if (!available) {
                history.length = 0;
                return;
            }
            if (history.at(-1) !== total) {
                history.push(total);
                if (history.length > 24) history.shift();
            }

            const samples = history.length === 1 ? [total, total] : history;
            const max = Math.max(4, ...samples);
            const inset = 3;
            context.beginPath();
            samples.forEach((value, index) => {
                const x = inset + index * (chart.width - 2 * inset) / (samples.length - 1);
                const y = chart.height - inset - value / max * (chart.height - 2 * inset);
                if (index === 0) context.moveTo(x, y);
                else context.lineTo(x, y);
            });
            context.strokeStyle = getComputedStyle(chart).color;
            context.lineWidth = 3;
            context.lineJoin = 'round';
            context.lineCap = 'round';
            context.stroke();
        }
        updateSparkline();
        new MutationObserver(updateSparkline).observe(count, {attributeFilter: ['data-queue-total']});
    }

    const viewers = [...home.querySelectorAll('.navbar-queue-stat')].map(button => ({
        button,
        panel: document.getElementById(button.getAttribute('aria-controls')),
    }));

    function reposition() {
        const bounds = home.getBoundingClientRect();
        const top = Math.max(8, Math.min(bounds.bottom + 6, window.innerHeight / 2));
        popup.style.setProperty('--queue-popup-top', `${top}px`);
        popup.style.setProperty('--queue-popup-right', `${Math.max(8, window.innerWidth - bounds.right)}px`);
    }

    function updateExpanded() {
        for (const {button, panel} of viewers) {
            button.setAttribute('aria-expanded', String(!panel.hidden));
        }
        const anyOpen = viewers.some(({panel}) => !panel.hidden);
        trigger.setAttribute('aria-expanded', String(anyOpen));
        trigger.title = anyOpen ? 'Close queues' : 'Open both queues at their starting positions';
        trigger.setAttribute('aria-label', trigger.title);
    }

    function bringForward(panel) {
        for (const viewer of viewers) viewer.panel.toggleAttribute('data-queue-front', viewer.panel === panel);
    }

    function showAtHome(panel) {
        panel.dispatchEvent(new Event('queue-panel:home'));
        panel.hidden = false;
        bringForward(panel);
    }

    function hidePanel(panel) {
        panel.hidden = true;
        panel.dispatchEvent(new Event('queue-panel:home'));
        if (viewers.every(viewer => viewer.panel.hidden)) popup.hidePopover();
        updateExpanded();
    }

    function showPopup() {
        reposition();
        if (!popup.matches(':popover-open')) popup.showPopover();
        updateExpanded();
    }

    for (const {button, panel} of viewers) {
        panel.hidden = true;
        button.addEventListener('click', () => {
            if (!panel.hidden) {
                hidePanel(panel);
                return;
            }
            showAtHome(panel);
            showPopup();
            popup.scrollTop = panel.offsetTop;
        });
        panel.querySelector('.navbar-queue-close').addEventListener('click', () => {
            hidePanel(panel);
            button.focus({preventScroll: true});
        });
        panel.addEventListener('pointerdown', () => bringForward(panel), true);
        panel.addEventListener('focusin', () => bringForward(panel));
    }

    trigger.addEventListener('click', () => {
        if (viewers.some(({panel}) => !panel.hidden)) {
            popup.hidePopover();
            return;
        }
        for (const {panel} of viewers) showAtHome(panel);
        showPopup();
        popup.scrollTop = 0;
    });
    popup.addEventListener('beforetoggle', event => {
        if (event.newState === 'closed') {
            for (const {panel} of viewers) {
                panel.hidden = true;
                panel.dispatchEvent(new Event('queue-panel:home'));
            }
            updateExpanded();
        }
    });
    window.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !event.defaultPrevented && popup.matches(':popover-open')) {
            const focusWasInside = popup.contains(document.activeElement);
            popup.hidePopover();
            if (focusWasInside) trigger.focus({preventScroll: true});
        }
    });

    function repositionIfOpen() {
        if (popup.matches(':popover-open')) reposition();
    }
    window.addEventListener('resize', repositionIfOpen);
    window.addEventListener('scroll', repositionIfOpen, {capture: true, passive: true});
    window.addEventListener('navbar:position-changed', repositionIfOpen);
})();
