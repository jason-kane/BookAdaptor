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
    let lastJob = '';
    let submitting = false;
    let polling = false;
    let requestError = '';
    async function refresh() {
        if (polling) return;
        polling = true;
        try {
            const response = await fetch(panel.dataset.statusUrl, {cache: 'no-store'});
            if (!response.ok) throw new Error('Could not check book video status');
            const data = await response.json();
            const job = data.job || {};
            const busy = ['queued', 'running', 'cancelling'].includes(job.state);
            const updates = data.chapter_updates || [];
            const updateStatus = document.getElementById('book-video-chapter-updates');
            const changed = updates.filter(item => item.state === 'updated').map(item => item.number);
            const added = updates.filter(item => item.state === 'new').map(item => item.number);
            const removed = updates.filter(item => item.state === 'removed').map(item => item.number);
            const setup = updates.some(item => item.state === 'segment_setup');
            if (setup) updateStatus.textContent = 'This existing book video predates chapter segments. Rebuild it once to enable chapter-only replacement.';
            else if (changed.length) updateStatus.textContent = `Updated chapter${changed.length === 1 ? '' : 's'}: ${changed.join(', ')}. Create Book Video will replace only these chapters.`;
            else if (!data.ready && added.length) updateStatus.textContent = `Initial assembly will include chapters ${added.join(', ')}.`;
            else if (added.length || removed.length) updateStatus.textContent = `${added.length ? `New chapters: ${added.join(', ')}. ` : ''}${removed.length ? `Removed chapters: ${removed.join(', ')}. ` : ''}Create Book Video will update the chapter list.`;
            else updateStatus.textContent = data.ready ? 'Book video is up to date.' : '';
            document.getElementById('book-textoviva-tab').disabled = !data.enabled;
            showVideoAvailability(data);
            button.disabled = submitting || busy || !data.enabled || (data.ready && !updates.length);
            button.loading = submitting || busy;
            button.textContent = data.ready && updates.length ? 'Update book video' : 'Create book video';
            const updateNumbers = [...changed,...added].join(', ');
            status.textContent = requestError || (job.state === 'queued' ? 'Queued in CPU Queue' :
                job.state === 'running' ? (updateNumbers ? `Updating chapter${changed.length + added.length === 1 ? '' : 's'} ${updateNumbers} and remuxing the unchanged segments…` : 'Assembling chapter segments from saved frames and narration…') :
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
    button.addEventListener('click', async () => {
        submitting = true;
        requestError = '';
        button.disabled = true;
        button.loading = true;
        status.textContent = 'Submitting…';
        try {
            const response = await fetch(panel.dataset.statusUrl, {method: 'POST'});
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
