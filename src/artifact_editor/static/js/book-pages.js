import Quill from '/static/js/quill.js';

const sizes = ['12px', '14px', '16px', '18px', '24px', '32px', '48px'];
const sizeFormat = Quill.import('attributors/style/size');
sizeFormat.whitelist = sizes;
Quill.register(sizeFormat, true);
const fonts = ['Helvetica', 'Cardo', 'Roboto Condensed', 'Times New Roman', 'Calibri', 'Calibri Light'];
const fontFormat = Quill.import('attributors/style/font');
fontFormat.whitelist = fonts;
Quill.register(fontFormat, true);

for (const template of document.querySelectorAll('.book-page-template')) {
    const editor = new Quill(template.querySelector('.book-page-editor'), {
        theme: 'snow',
        modules: {toolbar: [[{font: fonts}, {size: sizes}], ['bold', 'italic', 'underline'], [{align: []}], ['clean']]}
    });
    editor.setContents(JSON.parse(template.querySelector('.page-delta').textContent));
    const status = template.querySelector('.page-save-status');
    const disabled = template.querySelector('.disable-chapter-page');
    disabled?.addEventListener('change', () => { status.textContent = 'Unsaved changes'; });
    editor.on('text-change', () => { status.textContent = 'Unsaved changes'; });
    template.querySelector('.save-page-template').addEventListener('click', async event => {
        const button = event.currentTarget;
        button.loading = true;
        const contents = editor.getContents();
        const pageDisabled = disabled?.checked;
        try {
            const response = await fetch(template.dataset.saveUrl, {
                method: 'PUT', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(disabled ? {...contents, disabled: pageDisabled} : contents)
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Could not save page');
            status.textContent = JSON.stringify(editor.getContents()) === JSON.stringify(contents)
                && disabled?.checked === pageDisabled ? 'Saved' : 'Unsaved changes';
        } catch (error) {
            status.textContent = error.message;
        } finally { button.loading = false; }
    });
}

function showVideoAvailability({enabled, missing = []}) {
    const notice = document.getElementById('book-video-availability');
    const limit = Number(notice.dataset.limit);
    const short = notice.querySelector('[data-short]');
    const details = notice.querySelector('details');
    const extra = missing.length - limit;
    const message = 'Textoviva requires a video for every chapter.' +
        (missing.length ? ' Missing: ' + missing.slice(0, limit).join(', ') : '');
    notice.hidden = enabled;
    short.hidden = extra > 0;
    details.hidden = extra <= 0;
    if (extra > 0) {
        details.querySelector('summary').textContent = `${message}… (${extra} more)`;
        details.querySelector('[data-remaining]').textContent = missing.slice(limit).join(', ');
    } else {
        details.open = false;
        short.textContent = message + (missing.length ? '.' : '');
    }
}

const panel = document.getElementById('book-textoviva');
if (panel) {
    const button = document.getElementById('create-book-video');
    const status = document.getElementById('book-textoviva-status');
    const video = document.getElementById('book-video');
    const transitionSelect = document.getElementById('book-video-transition');
    const fadeSettings = document.getElementById('book-video-fade-settings');
    const fadeDuration = document.getElementById('book-video-fade-duration');
    const updateStatus = document.getElementById('book-video-chapter-updates');
    let lastJob = '';
    let submitting = false;
    let polling = false;
    let requestError = '';
    let videoStatus;

    function selectedTransition() {
        const mode = transitionSelect.value ?? transitionSelect.getAttribute('value');
        const duration = Number(fadeDuration.value ?? fadeDuration.getAttribute('value'));
        return mode === 'fade' ? {mode, duration} : {mode: 'cut'};
    }

    function updateAssemblyControls() {
        const {mode, duration} = selectedTransition();
        fadeSettings.hidden = mode !== 'fade';
        if (!videoStatus) return;
        const {ready, enabled, job = {}, chapter_updates: updates = [], chapter_transition: published} = videoStatus;
        const busy = ['queued', 'running', 'cancelling'].includes(job.state);
        const locked = submitting || busy;
        const invalidDuration = mode === 'fade' && (!Number.isFinite(duration) || duration <= 0);
        const transitionChanged = mode !== published.mode || (mode === 'fade' && duration !== published.duration);
        const changed = updates.filter(item => item.state === 'updated').map(item => item.number);
        const added = updates.filter(item => item.state === 'new').map(item => item.number);
        const removed = updates.filter(item => item.state === 'removed').map(item => item.number);
        const setup = updates.some(item => item.state === 'segment_setup');
        if (invalidDuration) updateStatus.textContent = 'Enter a positive transition duration in seconds.';
        else if (ready && transitionChanged) updateStatus.textContent = 'Update the book video to apply the selected chapter transitions.';
        else if (setup) updateStatus.textContent = 'Rebuild this book video once to enable chapter-only replacement.';
        else if (changed.length) updateStatus.textContent = `Updated chapter${changed.length === 1 ? '' : 's'}: ${changed.join(', ')}.`;
        else if (!ready && added.length) updateStatus.textContent = `Initial assembly will include chapters ${added.join(', ')}.`;
        else if (added.length || removed.length) updateStatus.textContent = `${added.length ? `New chapters: ${added.join(', ')}. ` : ''}${removed.length ? `Removed chapters: ${removed.join(', ')}.` : ''}`;
        else updateStatus.textContent = ready ? 'Book video is up to date.' : '';
        transitionSelect.disabled = locked;
        fadeDuration.disabled = locked;
        button.disabled = locked || !enabled || invalidDuration || (ready && !updates.length && !transitionChanged);
        button.loading = locked;
        button.textContent = ready ? 'Update book video' : 'Create book video';
    }

    async function refresh() {
        if (polling) return;
        polling = true;
        try {
            const response = await fetch(panel.dataset.statusUrl, {cache: 'no-store'});
            if (!response.ok) throw new Error('Could not check book video status');
            const data = await response.json();
            videoStatus = data;
            const job = data.job || {};
            const updates = data.chapter_updates || [];
            document.getElementById('book-textoviva-tab').disabled = !data.enabled;
            showVideoAvailability(data);
            updateAssemblyControls();
            const changed = updates.filter(item => ['updated', 'new'].includes(item.state));
            status.textContent = requestError || (job.state === 'queued' ? 'Queued in CPU Queue' :
                job.state === 'running' ? (changed.length ? `Assembling chapter${changed.length === 1 ? '' : 's'} ${changed.map(item => item.number).join(', ')}…` : 'Assembling the book video…') :
                job.state === 'complete' ? 'Book video ready' : job.message || '');
            if (data.ready) {
                video.hidden = false;
                document.getElementById('book-video-download').hidden = false;
                if (job.state === 'complete' && job.job_id !== lastJob) {
                    video.src = `${panel.dataset.videoUrl}?v=${encodeURIComponent(job.job_id)}`;
                    video.load();
                    lastJob = job.job_id;
                }
            }
        } catch (error) {
            status.textContent = error.message;
        } finally { polling = false; }
    }
    transitionSelect.addEventListener('change', updateAssemblyControls);
    fadeDuration.addEventListener('input', updateAssemblyControls);
    button.addEventListener('click', async () => {
        submitting = true;
        requestError = '';
        const transition = selectedTransition();
        button.disabled = true;
        button.loading = true;
        updateAssemblyControls();
        status.textContent = 'Submitting…';
        try {
            const response = await fetch(panel.dataset.statusUrl, {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({chapter_transition: transition})
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Book video could not be queued');
        } catch (error) { requestError = error.message; }
        finally { submitting = false; await refresh(); }
    });
    refresh();
    const bookTabs = document.getElementById('book-tabs');
    bookTabs.addEventListener('wa-tab-show', event => {
        if (event.target.closest('wa-tab-group') === bookTabs && bookTabs.active === 'textoviva') refresh();
    });
    window.setInterval(() => {
        if (!document.hidden && bookTabs.active === 'textoviva') refresh();
    }, 5000);
}
