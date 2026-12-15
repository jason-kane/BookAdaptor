(() => {
    if (window.youtubeUploadBound) return;
    window.youtubeUploadBound = true;

    // The embedded upload form can be open for the entire editing session.
    // Refresh unchanged generated paragraphs only. Keep handwritten edits intact.
    const blocks = ({book, cast, sounds}) => [book, cast, sounds && 'Sound effects:\n' + sounds];
    let refreshId = 0;
    async function refreshCredits() {
        const form = document.getElementById('youtube-upload-form');
        if (!form?.dataset.creditsUrl || form.dataset.uploading) return;
        const id = ++refreshId;
        const warning = form.querySelector('[data-credits-warning]');
        try {
            const response = await fetch(form.dataset.creditsUrl, {cache: 'no-store'});
            if (!response.ok) throw new Error('Credits unavailable');
            const latest = await response.json();
            if (id !== refreshId || !form.isConnected || form.dataset.uploading) return;
            const previous = blocks(JSON.parse(form.dataset.credits));
            const next = blocks(latest);
            const field = form.querySelector('[name="description"]');
            const paragraphs = field.value.replace(/\r\n/g, '\n').split('\n\n');
            let conflict = false;
            for (const [i, old] of previous.entries()) {
                if (old === next[i]) continue;
                const index = paragraphs.indexOf(old);
                if (old && index >= 0) {
                    paragraphs.splice(index, 1, ...(next[i] ? [next[i]] : []));
                } else if (old) {
                    // The user edited or removed this paragraph while the source changed.
                    conflict = true;
                } else if (next[i] && !paragraphs.includes(next[i])) {
                    const after = paragraphs.findIndex(p => p && previous.slice(i + 1).includes(p));
                    paragraphs.splice(after < 0 ? paragraphs.length : after, 0, next[i]);
                }
            }
            warning.hidden = !conflict;
            if (conflict) return;
            const updated = paragraphs.join('\n\n');
            if (updated !== field.value) field.value = updated;
            form.dataset.credits = JSON.stringify(latest);
        } catch {
            if (id === refreshId) warning.hidden = false;
        }
    }
    document.addEventListener('wa-tab-show', event => {
        if (['publish', 'publish-youtube'].includes(event.detail?.name || event.target.active)) {
            refreshCredits();
        }
    });
    document.addEventListener('htmx:afterRequest', event => {
        const {successful, requestConfig} = event.detail;
        if (successful && /\/timeline\/(?:delete\/)?sound\/\d+$/.test(requestConfig?.path)) {
            refreshCredits();
        }
    });

    document.addEventListener('wa-change', (event) => {
        const control = event.target;
        if (!['title_category', 'title_format'].includes(control.name)) return;
        const form = control.closest('#youtube-upload-form');
        if (!form) return;
        const title = form.querySelector('[name="title"]');
        const tags = ['booktok', form.querySelector('[name="title_category"]').value,
            form.dataset.authorHashtag, form.querySelector('[name="title_format"]').value];
        const generated = `${form.dataset.titleTitle} by ${form.dataset.titleAuthor} ` +
            tags.filter(Boolean).map(tag => `#${tag}`).join(' ');
        if (title.value === form.dataset.generatedTitle) title.value = generated;
        form.dataset.generatedTitle = generated;
        const uploadTags = form.querySelector('[name="tags"]');
        const generatedTags = 'book,literature,story,audiobook' +
            (form.querySelector('[name="title_format"]').value === 'poem' ? ',poem' : '');
        if (uploadTags.value === uploadTags.dataset.generatedTags) uploadTags.value = generatedTags;
        uploadTags.dataset.generatedTags = generatedTags;
    });
    document.addEventListener('submit', async (event) => {
        const form = event.target;
        if (form.id !== 'youtube-upload-form') return;
        event.preventDefault();
        if (form.dataset.uploading === 'true') return;
        const button = form.querySelector('#youtube-upload');
        const status = form.querySelector('#youtube-upload-status');
        const values = new FormData(form);
        form.dataset.uploading = 'true';
        button.disabled = true;
        button.loading = true;
        status.textContent = 'Uploading video to YouTube… Keep this tab open until it finishes.';
        try {
            const response = await fetch(form.action, {
                method: 'POST', body: values,
                headers: {'X-Requested-With': 'XMLHttpRequest'}
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || 'YouTube upload failed.');
            const link = document.createElement('a');
            link.href = `https://www.youtube.com/watch?v=${encodeURIComponent(result.video_id)}`;
            link.textContent = 'View on YouTube';
            link.target = '_blank';
            link.rel = 'noopener';
            status.replaceChildren(result.warning ? `${result.warning} ` : 'Upload complete! ', link);
            // Keep disabled after success to prevent an accidental duplicate upload.
        } catch (error) {
            status.textContent = error instanceof SyntaxError || error instanceof TypeError
                ? 'Upload could not be confirmed. Check YouTube Studio before retrying to avoid a duplicate.'
                : error.message;
            button.disabled = false;
        } finally {
            button.loading = false;
            delete form.dataset.uploading;
        }
    });
})();
