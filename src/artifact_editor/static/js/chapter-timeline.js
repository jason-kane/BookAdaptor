// Replacing the phrase list temporarily collapses its scrollable height.
// Keep the insertion phrase at the same viewport offset through that swap.
const timelineInsertionPositions = new WeakMap();
document.addEventListener('htmx:beforeRequest', event => {
    const {target, xhr, requestConfig} = event.detail;
    const button = requestConfig?.elt?.closest('[data-preserve-timeline-position]');
    const viewport = document.getElementById('chapter-timeline-scroll');
    if (target?.id !== 'chapter-phrase-list' || !button || !viewport || !xhr) return;
    const phrase = button.closest('[data-timeline-type="phrase"]');
    const phraseRows = Array.from(document.querySelectorAll(
        '#chapter-phrase-list > [data-timeline-type="phrase"]'));
    const phraseIndex = phraseRows.indexOf(phrase);
    const anchor = button.dataset.preserveTimelinePosition === 'previous-phrase' && phraseIndex > 0
        ? phraseRows[phraseIndex - 1]
        : phrase;
    timelineInsertionPositions.set(xhr, {
        top: viewport.scrollTop,
        anchorId: anchor?.id,
        offset: anchor ? anchor.getBoundingClientRect().top - viewport.getBoundingClientRect().top : 0,
    });
});
function restoreTimelineInsertionPosition(event) {
    const position = timelineInsertionPositions.get(event.detail.xhr);
    if (!position) return;
    const viewport = document.getElementById('chapter-timeline-scroll');
    const anchor = document.getElementById(position.anchorId);
    if (viewport) {
        viewport.scrollTop = anchor
            ? viewport.scrollTop + anchor.getBoundingClientRect().top - viewport.getBoundingClientRect().top - position.offset
            : position.top;
    }
    if (event.type === 'htmx:afterSettle') {
        // Custom elements finish sizing after HTMX settles. Keep the anchor
        // fixed while those asynchronous layout changes resize the list.
        const list = document.getElementById('chapter-phrase-list');
        let frame;
        const restore = () => {
            cancelAnimationFrame(frame);
            frame = requestAnimationFrame(() => restoreTimelineInsertionPosition({detail: event.detail}));
        };
        const observer = new ResizeObserver(restore);
        if (list) {
            observer.observe(list);
            for (const row of list.children) observer.observe(row);
        }
        const finish = () => {
            observer.disconnect();
            cancelAnimationFrame(frame);
            timelineInsertionPositions.delete(event.detail.xhr);
            viewport?.removeEventListener('wheel', finish);
            viewport?.removeEventListener('pointerdown', finish);
            viewport?.removeEventListener('keydown', finish);
        };
        // Stop preserving immediately when the user moves the timeline.
        viewport?.addEventListener('wheel', finish, {passive: true});
        viewport?.addEventListener('pointerdown', finish);
        viewport?.addEventListener('keydown', finish);
        restore();
        setTimeout(finish, 1500);
    }
}
document.addEventListener('htmx:afterSwap', restoreTimelineInsertionPosition);
document.addEventListener('htmx:afterSettle', restoreTimelineInsertionPosition);

let timelineHideComplete = false;
try {
    timelineHideComplete = localStorage.getItem('chapter-timeline-hide-complete') === 'true';
} catch (_) { /* Storage may be unavailable. Keep the page-local preference. */ }

function initializeTimelineCompletionFilter(list) {
    const checkbox = document.getElementById('chapter-timeline-hide-complete');
    if (!checkbox) return;
    checkbox.checked = timelineHideComplete;
    if (list.dataset.completionFilterInitialized) return;
    list.dataset.completionFilterInitialized = 'true';
    const apply = () => {
        for (const panel of list.children) {
            const type = panel.dataset.timelineType;
            if (!type) continue;
            const timing = panel.querySelector('.chapter-timeline-timing');
            const complete = ['silence', 'dinkus'].includes(type)
                || (type === 'sound' && panel.dataset.soundReady === 'true')
                || (type === 'scene' && panel.querySelector('[data-view-type="scene"]:not([disabled])') !== null)
                || (type === 'phrase' && timing?.dataset.missingAudio === 'false')
                || (type === 'image' && timing?.dataset.missingImage === 'false'
                    && timing.dataset.animationReady === 'true');
            panel.hidden = timelineHideComplete && complete
                && !(type === 'sound' && panel.classList.contains('selected'));
        }
    };
    const change = () => {
        timelineHideComplete = checkbox.checked;
        try {
            localStorage.setItem('chapter-timeline-hide-complete', String(timelineHideComplete));
        } catch (_) { /* The filter also works without persistent storage. */ }
        apply();
    };
    checkbox.addEventListener('change', change);
    const observer = new MutationObserver(records => {
        if (records.some(r => r.attributeName !== 'class' || r.target.dataset.timelineType === 'sound')) apply();
    });
    observer.observe(list, {childList: true, subtree: true, attributes: true,
        attributeFilter: ['data-missing-audio', 'data-missing-image', 'data-animation-ready', 'disabled', 'class']});
    document.addEventListener('htmx:beforeCleanupElement', function cleanup(event) {
        if (event.detail.elt !== list && !event.detail.elt.contains?.(list)) return;
        observer.disconnect();
        checkbox.removeEventListener('change', change);
        document.removeEventListener('htmx:beforeCleanupElement', cleanup);
    });
    apply();
}

function updateTimelineSegmentOwnership(list) {
    let owner = null;
    for (const panel of list.children) {
        if (panel.dataset.timelineType === 'image') {
            owner = panel;
        } else if (['phrase', 'silence', 'dinkus'].includes(panel.dataset.timelineType)) {
            if (owner) {
                panel.dataset.imageSegment = owner.dataset.timelineIndex;
                panel.dataset.sequenceRoot = owner.dataset.sequenceRoot || owner.dataset.timelineIndex;
            } else {
                delete panel.dataset.imageSegment;
                delete panel.dataset.sequenceRoot;
            }
            panel.toggleAttribute('data-sequence-extension', Boolean(owner?.hasAttribute('data-sequence-extension')));
        }
    }
}

// Focused Director correction: bind the modal to the clicked image before the
// user types so later timeline navigation cannot change the target.
if (typeof document !== 'undefined') {
document.addEventListener('click', event => {
    const button = event.target.closest('[data-director-correction-open]');
    if (!button) return;
    const dialog = document.getElementById('director-correction-dialog');
    const form = document.getElementById('director-correction-form');
    form.dataset.submitUrl = button.dataset.submitUrl;
    form.elements.image_index.value = button.dataset.imageIndex;
    form.elements.request_id.value = crypto.randomUUID();
    document.getElementById('director-correction-target').textContent = button.dataset.imageLabel;
    document.getElementById('director-correction-status').textContent = '';
    form.elements.feedback.value = '';
    form.querySelector('[name="scope_image"]').checked = true;
    form.querySelector('[name="scope_animation"]').checked = button.dataset.animationDisabled !== 'true';
    form.querySelector('[name="scope_animation"]').disabled = button.dataset.animationDisabled === 'true';
    dialog.show();
});
document.addEventListener('click', event => {
    if (event.target.closest('[data-director-cancel]')) document.getElementById('director-correction-dialog').hide();
});
document.addEventListener('submit', async event => {
    const form = event.target.closest('#director-correction-form');
    if (!form) return;
    event.preventDefault();
    const status = document.getElementById('director-correction-status');
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    status.textContent = 'Submitting correction…';
    try {
        const body = new FormData(form);
        body.set('action', 'director_correction');
        body.set('scope_image', String(form.querySelector('[name="scope_image"]').checked));
        body.set('scope_animation', String(form.querySelector('[name="scope_animation"]').checked));
        const response = await fetch(form.dataset.submitUrl, {method: 'POST', body});
        const record = await response.json();
        if (!response.ok) throw new Error(record.error || 'Director request failed');
        status.textContent = record.message || 'Correction queued';
        const poll = async () => {
            const url = new URL(form.dataset.submitUrl, location.href);
            url.searchParams.set('director_correction', record.id);
            const latestResponse = await fetch(url, {cache: 'no-store'});
            const latest = await latestResponse.json();
            status.textContent = latest.error || latest.message || latest.status;
            if (latest.status === 'queued' || latest.status === 'running') return setTimeout(poll, 1500);
            if (latest.status === 'complete') {
                const editor = document.getElementById(`timeline-image-editor-${form.elements.image_index.value}`);
                if (editor) htmx.ajax('GET', form.dataset.submitUrl,
                    {target: editor, swap: 'innerHTML'});
                status.textContent = `${latest.reason || 'Correction applied.'} Prompts saved; rebuild the affected media when ready.`;
            } else if (latest.status === 'failed') {
                form.elements.request_id.value = crypto.randomUUID();
            }
            submit.disabled = false;
        };
        setTimeout(poll, 1500);
    } catch (error) {
        status.textContent = error.message;
        submit.disabled = false;
    }
});
}

function updateInsertionTarget(panel) {
    const form = panel.querySelector('.chapter-timeline-insert');
    if (!form) return;
    const type = form.querySelector('[name=item_type]').value;
    const word = panel.querySelector('.is-word-cut') || panel.querySelector('[data-word-cut]');
    form.querySelector('[name=word_index]').value = Number(word?.dataset.wordCut || 1) - 1;
    const label = form.querySelector('.timeline-word-target');
    label.hidden = type !== 'sound' && type !== 'image';
    label.textContent = type === 'sound' ? 'At “' + (word?.textContent || '') + '”' : 'At phrase start';
    const location = form.querySelector('[name=location]');
    location.hidden = !label.hidden;
    if (location.hidden) location.value = 'above';
}

function chooseTimelineWord(panel, word) {
    panel.querySelectorAll('[data-word-cut]').forEach(item => {
        const selected = item === word;
        item.classList.toggle('is-word-cut', selected);
        item.setAttribute('aria-pressed', String(selected));
    });
    updateInsertionTarget(panel);
    const input = panel.querySelector('[data-split-cut]');
    const button = panel.querySelector('[data-word-split]');
    if (input) input.value = word.dataset.wordCut;
    if (button) button.disabled = Number(word.dataset.wordCut) >= Number(word.dataset.wordCount);
    const hint = panel.querySelector('.chapter-phrase-word-hint');
    if (hint) hint.textContent = `Selected boundary after “${word.textContent.trim()}”.`;
}

function initializeChapterTimeline(event) {
    const list = document.getElementById('chapter-phrase-list');
    if (!list) return;
    const target = event?.detail?.elt;
    if (list.dataset.initialized && target !== list && !target?.contains(list) && !list.contains(target)) return;
    if (!list.dataset.initialized || target === list || target?.parentElement === list) {
        updateTimelineSegmentOwnership(list);
    }
    initializeTimelineCompletionFilter(list);
    initializeTimelineImageNavigation(list);
    initializeTimelineStreams(list);
    const phraseSelector = '[data-timeline-type="phrase"]';
    const activePhrase = target?.closest(phraseSelector);
    const phrases = activePhrase ? [activePhrase] : target && target !== list && list.contains(target)
        ? [] : list.querySelectorAll(phraseSelector);
    phrases.forEach(panel => {
        const word = panel.querySelector('.is-word-cut');
        if (word) chooseTimelineWord(panel, word);
        else updateInsertionTarget(panel);
    });
    if (list.dataset.initialized) return;
    list.dataset.initialized = 'true';
    const status = document.getElementById('chapter-timeline-status');
    const selectPanel = event => {
        const panel = event.target.closest('[data-timeline-type]');
        if (!panel || panel.parentElement !== list) return;
        const timeLabel = event.target.closest('.chapter-timeline-time');
        if (event.type === 'click' && panel.dataset.timelineType === 'phrase') {
            const word = event.target.closest('[data-word-cut]');
            const control = event.target.closest('wa-button, wa-select, wa-slider, wa-textarea, button, a, input, audio, details, .chapter-extend-controls');
            if (word || !control) {
                event.stopPropagation();
                if (word) chooseTimelineWord(panel, word);
                if (word && panel.classList.contains('selected') && panel.querySelector('[data-phrase-word-tools]')) return;
                if (panel.dataset.editorLoading) return;
                const collapse = !word && panel.classList.contains('selected');
                panel.dataset.editorLoading = 'true';
                list.querySelectorAll(':scope > .selected').forEach(item => item.classList.remove('selected'));
                panel.classList.toggle('selected', !collapse);
                htmx.ajax('GET', panel.dataset.editorUrl, {
                    source: panel,
                    target: panel,
                    swap: 'none',
                    values: {
                        previous_phrase_index: window.previous_phrase_index ?? -1,
                        ...(collapse ? {collapse: '1'} : {}),
                    },
                }).then(() => {
                    window.previous_phrase_index = collapse ? -1 : panel.dataset.timelineIndex;
                    const selected = panel.querySelector('.is-word-cut');
                    if (selected) chooseTimelineWord(panel, selected);
                }).catch(error => { if (status) status.textContent = error.message; })
                  .finally(() => { delete panel.dataset.editorLoading; });
                return;
            }
        }
        const soundLink = event.target.closest('.chapter-sound-edit');
        if (soundLink) event.preventDefault();
        const deselect = (timeLabel || soundLink) && panel.classList.contains('selected');
        list.querySelectorAll(':scope > .selected').forEach(item => {
            if (item !== panel) item.classList.remove('selected');
        });
        if (!panel.matches('details')) panel.classList.toggle('selected', !deselect);
        const editor = panel.querySelector('[data-silence-editor-url]');
        if (editor && panel.classList.contains('selected') && !editor.firstElementChild && !editor.dataset.loading) {
            editor.dataset.loading = 'true';
            htmx.ajax('GET', editor.dataset.silenceEditorUrl, {target: editor, swap: 'innerHTML'})
                .catch(error => { editor.textContent = 'Could not load the silence editor. Select the panel to retry.'; })
                .finally(() => { delete editor.dataset.loading; });
        }
        // Image labels live inside summary, whose default click toggles open.
    };
    list.addEventListener('change', async event => {
        if (event.target.matches('.chapter-timeline-insert [name=item_type]')) {
            updateInsertionTarget(event.target.closest('[data-timeline-type]'));
            return;
        }
        const form = event.target.closest('[data-dinkus-style-form]');
        if (!form || !event.target.matches('wa-select')) return;
        const select = event.target;
        select.disabled = true;
        try {
            if (form.dataset.sourcePosition !== '') {
                await window.setChapterDinkusStyle(form.dataset.sourceSection, form.dataset.sourcePosition, select.value);
            }
            const response = await fetch(form.action, {
                method: 'POST', body: new URLSearchParams({style: select.value})
            });
            if (!response.ok) throw new Error(await response.text());
            const preview = form.closest('[data-timeline-type="dinkus"]').querySelector('.chapter-dinkus-preview');
            preview.src = `/static/images/dinkus_${select.value}.svg`;
            preview.alt = `${select.value} dinkus`;
        } catch (error) {
            if (status) { status.hidden = false; status.textContent = error.message; }
        } finally { select.disabled = false; }
    });
    // Expanding on pointer focus would move the word before its click.
    list.addEventListener('click', selectPanel, true);
    list.addEventListener('click', event => {
        const button = event.target.closest('[data-show-phrase-source]');
        if (!button) return;
        try { window.showPhraseSource(JSON.parse(button.dataset.sourceSpans), button.dataset.sourceText); }
        catch (error) { if (status) status.textContent = error.message; }
    });
    list.addEventListener('keydown', event => {
        const word = event.target.closest('[data-word-cut]');
        if (word && ['Enter', ' '].includes(event.key)) {
            event.preventDefault(); word.click(); return;
        }
        const label = event.target.closest('.chapter-timeline-time');
        if (!label || !['Enter', ' '].includes(event.key)) return;
        event.preventDefault();
        label.click();
    });
    list.addEventListener('input', event => {
        const silenceControl = event.target.closest('wa-slider.silence, input[name="duration"]');
        const silencePanel = silenceControl?.closest('[data-timeline-type="silence"]');
        if (silencePanel && (!silenceControl.checkValidity || silenceControl.checkValidity())) {
            const duration = Number(silenceControl.value);
            if (Number.isFinite(duration) && duration >= 0 && duration <= 5) {
                silencePanel.querySelector('.chapter-silence-summary').dataset.seconds = duration.toFixed(3);
                silencePanel.querySelector('.chapter-silence-summary').textContent =
                    `${duration.toFixed(3)} Seconds of Silence`;
            }
        }
        const slider = event.target.closest('[data-boundary-slider]');
        const form = slider?.closest('[data-phrase-boundary-form]');
        if (!form) return;
        const words = JSON.parse(form.dataset.boundaryWords);
        const cut = Number(slider.value);
        form.querySelector('[name="cut"]').value = String(cut);
        form.querySelector('[data-boundary-left]').textContent = words.slice(0, cut).join(' ');
        form.querySelector('[data-boundary-right]').textContent = words.slice(cut).join(' ');
    });
    list.addEventListener('toggle', event => {
        const expanded = event.target;
        if (!expanded.matches('details.chapter-timeline-image')) return;
        if (!expanded.open) {
            const player = window.videojs?.getPlayer(`timeline-animation-player-${expanded.dataset.timelineIndex}`);
            if (player) player.pause();
            else expanded.querySelector('video')?.pause();
            return;
        }
        list.querySelectorAll('details.chapter-timeline-image[open]').forEach(item => {
            if (item !== expanded) item.open = false;
        });
    }, true);
    list.addEventListener('htmx:responseError', () => {
        status.hidden = false;
        status.textContent = 'Timeline action failed. Please try again.';
    });
    let dragged = null;
    let saving = false;
    const clear = () => list.querySelectorAll('.drop-before, .drop-after, .drop-inside')
        .forEach(item => item.classList.remove('drop-before', 'drop-after', 'drop-inside'));
    const destination = event => {
        const item = event.target.closest('[data-timeline-type]');
        if (dragged?.dataset.timelineType === 'sound' && !event.target.closest('[data-word-cut]')) return null;
        if (dragged?.dataset.timelineType === 'image' && item?.dataset.timelineType !== 'phrase') return null;
        return item && item.parentElement === list ? item : null;
    };
    list.addEventListener('dragstart', event => {
        const item = destination(event);
        if (saving || !item || !['image', 'scene', 'silence', 'sound', 'phrase'].includes(item.dataset.timelineType)
                || (item.dataset.timelineType === 'phrase' && !event.target.closest('[data-phrase-drag-handle]'))) {
            event.preventDefault();
            return;
        }
        dragged = item;
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', item.dataset.timelineIndex);
        if (item.dataset.timelineType === 'phrase') {
            status.hidden = false;
            status.textContent = 'Drop onto an adjacent image or extension. Spoken order stays unchanged.';
        }
    });
    list.addEventListener('dragover', event => {
        if (!dragged || saving) return;
        const target = destination(event);
        clear();
        if (!target || target === dragged) return;
        if (dragged.dataset.timelineType === 'phrase' && target.dataset.timelineType !== 'image') return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
        if (dragged.dataset.timelineType === 'sound') {
            event.target.closest('[data-word-cut]').classList.add('drop-inside');
            return;
        }
        if (dragged.dataset.timelineType === 'image') {
            target.classList.add('drop-before');
            return;
        }
        if (dragged.dataset.timelineType === 'phrase') {
            target.classList.add('drop-inside');
            return;
        }
        const rect = target.getBoundingClientRect();
        target.classList.add(event.clientY < rect.top + rect.height / 2 ? 'drop-before' : 'drop-after');
    });
    list.addEventListener('dragend', () => { clear(); dragged = null; });
    list.addEventListener('drop', async event => {
        if (!dragged || saving) return;
        event.preventDefault();
        const target = destination(event);
        if (!target || target === dragged) { clear(); return; }
        const item = dragged;
        if (item.dataset.timelineType === 'phrase' && target.dataset.timelineType !== 'image') { clear(); return; }
        const rect = target.getBoundingClientRect();
        const sound = item.dataset.timelineType === 'sound';
        const position = sound || item.dataset.timelineType === 'image' ||
            event.clientY < rect.top + rect.height / 2 ? 'before' : 'after';
        clear();
        saving = true;
        const assigningPhrase = item.dataset.timelineType === 'phrase';
        status.hidden = false;
        status.textContent = assigningPhrase ? 'Saving phrase range…' : 'Saving panel position…';
        try {
            const response = await fetch(assigningPhrase ? list.dataset.assignPhraseUrl : list.dataset.moveUrl, {
                method: 'POST',
                body: new URLSearchParams(assigningPhrase ? {
                    phrase_index: item.dataset.timelineIndex,
                    image_index: target.dataset.timelineIndex,
                } : {
                    image_index: item.dataset.timelineIndex,
                    item_type: item.dataset.timelineType,
                    target_type: target.dataset.timelineType,
                    target_index: target.dataset.timelineIndex,
                    ...(sound ? {word_index: Number(event.target.closest('[data-word-cut]').dataset.wordCut) - 1} : {}),
                    position,
                }),
            });
            if (!response.ok) throw new Error(await response.text());
            if (assigningPhrase || sound) {
                const viewport = document.getElementById('chapter-timeline-scroll');
                const top = viewport?.scrollTop;
                window.previous_phrase_index = -1;
                htmx.swap(list, await response.text(), { swapStyle: 'innerHTML' });
                if (viewport && top !== undefined) viewport.scrollTop = top;
                if (sound) {
                    status.textContent = 'Sound attached to word.';
                    return;
                }
                scrollToTimelineImage(Number(target.dataset.timelineIndex));
                status.textContent = 'Phrase range saved. Spoken order is unchanged; re-render the affected animations.';
            } else {
                if (position === 'before') target.before(item);
                else target.after(item);
                updateTimelineSegmentOwnership(list);
                htmx.swap(list, await response.text(), { swapStyle: 'none' });
                status.textContent = 'Panel position saved.';
            }
        } catch (error) {
            status.textContent = (assigningPhrase ? 'Could not assign phrase. ' : 'Could not move panel. ') + error.message;
        } finally {
            saving = false;
            dragged = null;
        }
    });
}
document.addEventListener('DOMContentLoaded', initializeChapterTimeline);
document.addEventListener('htmx:confirm', event => {
    const deletePhrase = event.detail.elt?.closest('[data-delete-phrase-text]');
    if (!deletePhrase && !event.detail.elt?.closest('[data-phrase-word-tools]')) return;
    if (!window.saveChapterSectionsNow) return;
    event.preventDefault();
    if (deletePhrase && !window.confirm(event.detail.question)) return;
    window.saveChapterSectionsNow().then(() => event.detail.issueRequest(true)).catch(error => {
        const status = document.getElementById('chapter-timeline-status');
        if (status) { status.hidden = false; status.textContent = `Could not save ${window.chapterTextName || 'Text'} sections: ${error.message}`; }
    });
});
document.addEventListener('htmx:responseError', event => {
    if (!event.detail.elt?.closest('[data-phrase-word-tools], [data-delete-phrase-text]')) return;
    const status = document.getElementById('chapter-timeline-status');
    if (status) {
        status.hidden = false;
        status.textContent = event.detail.xhr.responseText || 'Could not save the phrase change.';
    }
});
document.addEventListener('htmx:afterSettle', initializeChapterTimeline);
function openChangedTimelineImage(event) {
    const index = String(event.detail.index);
    if (!/^\d+$/.test(index)) return;
    window.previous_phrase_index = -1;
    const panel = document.getElementById(`timeline-image-${index}`);
    if (!panel) return;
    if (!panel.open) panel.querySelector('summary')?.click();
    panel.scrollIntoView({block: 'nearest', behavior: 'smooth'});
}
document.addEventListener('chapter:extension-added', openChangedTimelineImage);
document.addEventListener('chapter:image-detached', openChangedTimelineImage);

function refreshTimelineSoundPicker() {
    const picker = document.getElementById('timeline-sound-picker');
    if (!picker) return;
    const sounds = [...document.querySelectorAll('#chapter-phrase-list > [data-timeline-type="sound"]')];
    const missing = sounds.filter(sound => sound.dataset.soundReady === 'false').length;
    picker.hidden = !sounds.length;
    picker.toggleAttribute('data-missing', missing > 0);
    picker.replaceChildren(new Option(missing ? `Sounds · ${missing} missing` : `Sounds (${sounds.length})`, ''));
    for (const sound of sounds) {
        const timing = sound.querySelector('.chapter-timeline-timing');
        const seconds = Math.floor(Number(timing.dataset.start));
        const time = Number.isFinite(seconds) ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}` : '';
        const label = sound.querySelector('.sound-clip-label').textContent;
        const fields = [`#${sound.dataset.timelineIndex}`, sound.dataset.soundReady === 'false' ? 'Missing' : '',
            time, label, timing.querySelector('.timeline-anchor')?.textContent.trim()];
        picker.add(new Option(fields.filter(Boolean).join(' · '), sound.id));
    }
}

function openTimelineSound(id) {
    const panel = document.getElementById(id);
    if (!panel || panel.dataset.timelineType !== 'sound') return false;
    panel.parentElement.querySelectorAll(':scope > .selected').forEach(item => item.classList.remove('selected'));
    panel.hidden = false;
    panel.classList.add('selected');
    // Expanding a zero-duration marker inserts a full editor row in the grid.
    requestAnimationFrame(() => {
        const viewport = panel.closest('#chapter-timeline-scroll');
        const header = viewport.querySelector('.timeline-headings');
        viewport.scrollTop += panel.getBoundingClientRect().top - viewport.getBoundingClientRect().top
            - (header?.offsetHeight || 0);
        panel.querySelector('.chapter-sound-heading strong').focus({preventScroll: true});
    });
    return true;
}

document.addEventListener('DOMContentLoaded', refreshTimelineSoundPicker);
document.addEventListener('htmx:afterSettle', refreshTimelineSoundPicker);
document.addEventListener('htmx:afterRequest', event => {
    const form = event.detail.elt;
    if (!event.detail.successful || !form?.matches?.('.sound-request form')) return;
    const panel = form.closest('[data-sound-ready="false"]');
    if (!panel) return;
    const description = form.querySelector('[name="requested_description"]').value.trim();
    panel.querySelector('.sound-clip-label').textContent = description;
    const edit = panel.querySelector('.chapter-sound-edit');
    edit.title = `Missing sound #${panel.dataset.timelineIndex} · ${description}`;
    edit.setAttribute('aria-label', `Edit sound #${panel.dataset.timelineIndex} · ${description}`);
    refreshTimelineSoundPicker();
});
document.addEventListener('change', event => {
    if (event.target.id !== 'timeline-sound-picker' || !event.target.value) return;
    openTimelineSound(event.target.value);
    event.target.value = '';
});
document.addEventListener('click', event => {
    const link = event.target.closest('a[data-missing-sound-link][href^="#timeline-sound-"]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const drawer = link.closest('wa-drawer');
    if (drawer) drawer.open = false;
    document.querySelector('#phrase-stack.is-collapsed .chapter-column-toggle')?.click();
    const tabs = document.querySelector('#chapter-timeline-content > wa-tab-group');
    // Switching back to the timeline replaces the list via HTMX.
    if (tabs && tabs.active !== 'timeline') tabs.active = 'timeline';
    else if (openTimelineSound(link.hash.slice(1))) return;
    location.hash = link.hash;
});

function timelineImageHashValue() {
    const value = new URLSearchParams(location.hash.slice(1)).get('image');
    const match = value?.trim().replace(/^['"]|['"]$/g, '').match(/^image\s+(\d+)$/i);
    return match ? Number(match[1]) : null;
}

function setTimelineImageHash(index) {
    if (timelineImageHashValue() === Number(index)) return;
    const fields = new URLSearchParams(location.hash.startsWith('#timeline-sound-') ? '' : location.hash.slice(1));
    fields.set('image', `image ${index}`);
    history.replaceState(history.state, '', `${location.pathname}${location.search}#${fields}`);
}

function scrollToTimelineImage(index) {
    const viewport = document.getElementById('chapter-timeline-scroll');
    const list = document.getElementById('chapter-phrase-list');
    const image = list && Array.from(list.children).find(item =>
        item.dataset.timelineType === 'image' && Number(item.dataset.timelineIndex) === Number(index)
    );
    if (!viewport || !image) return false;
    image.open = true;
    const editor = image.querySelector('.chapter-mini-image-editor');
    const summary = image.querySelector(':scope > summary[hx-get]');
    if (editor?.textContent.includes('Loading image editor') && summary && window.htmx) {
        htmx.ajax('GET', summary.getAttribute('hx-get'), { target: editor, swap: 'innerHTML' });
    }
    requestAnimationFrame(() => {
        const offset = image.getBoundingClientRect().top - viewport.getBoundingClientRect().top
            - (viewport.querySelector('.timeline-headings')?.offsetHeight || 0);
        viewport.scrollTop += offset;
    });
    return true;
}

function initializeTimelineImageHash() {
    const viewport = document.getElementById('chapter-timeline-scroll');
    const list = document.getElementById('chapter-phrase-list');
    if (!viewport || !list || viewport.dataset.imageHashInitialized) return;
    viewport.dataset.imageHashInitialized = 'true';
    let updateTimer;
    const updateHashFromScroll = () => {
        const viewportTop = viewport.getBoundingClientRect().top + 1
            + (viewport.querySelector('.timeline-headings')?.offsetHeight || 0);
        const images = Array.from(list.children).filter(item => item.dataset.timelineType === 'image');
        if (!images.length) return;
        const current = images.filter(image => image.getBoundingClientRect().top <= viewportTop).at(-1)
            || images.find(image => image.getBoundingClientRect().bottom > viewportTop)
            || images[0];
        setTimelineImageHash(current.dataset.timelineIndex);
    };
    viewport.addEventListener('scroll', () => {
        clearTimeout(updateTimer);
        updateTimer = setTimeout(updateHashFromScroll, 80);
    }, { passive: true });
    window.addEventListener('pagehide', updateHashFromScroll);
    window.addEventListener('hashchange', () => {
        if (location.hash.startsWith('#timeline-sound-') && openTimelineSound(location.hash.slice(1))) return;
        const imageIndex = timelineImageHashValue();
        if (imageIndex !== null) scrollToTimelineImage(imageIndex);
    });
    if (location.hash.startsWith('#timeline-sound-') && openTimelineSound(location.hash.slice(1))) return;
    const requestedImage = timelineImageHashValue();
    if (requestedImage !== null && scrollToTimelineImage(requestedImage)) return;
    // Migrate the scroll bookmark saved by the previous timeline script so
    // its first reload lands at the same image before the URL hash takes over.
    try {
        const key = `chapter-timeline-scroll:${location.pathname}`;
        const previous = JSON.parse(sessionStorage.getItem(key) || 'null');
        sessionStorage.removeItem(key);
        const match = previous?.anchorId?.match(/^timeline-image-(\d+)$/);
        if (match && scrollToTimelineImage(Number(match[1]))) {
            setTimelineImageHash(Number(match[1]));
            return;
        }
        if (previous && Number.isFinite(Number(previous.scrollTop))) {
            viewport.scrollTop = Number(previous.scrollTop);
        }
    } catch (_) {
        // Ignore unavailable browser storage and fall back to the current view.
    }
    requestAnimationFrame(updateHashFromScroll);
}

document.addEventListener('DOMContentLoaded', initializeTimelineImageHash);
document.addEventListener('htmx:afterSettle', initializeTimelineImageHash);

function refreshExtensionRedrawControls(imageIndex) {
    const panel = document.getElementById(`timeline-image-${imageIndex}`);
    const controls = document.getElementById(`timeline-extension-redraw-${imageIndex}`);
    if (!controls?.dataset.refreshUrl) return;
    htmx.ajax('GET', controls.dataset.refreshUrl, {target: controls, swap: 'outerHTML'})
        .catch(error => console.error(error));
}

document.addEventListener('chapter-image-selected', event => {
    const detail = event.detail || {};
    const panel = document.getElementById(`timeline-image-${detail.image_index}`);
    if (!panel) return;
    refreshExtensionRedrawControls(detail.image_index);
    panel.querySelectorAll('.chapter-mini-image-preview').forEach(preview => {
        if (detail.preview_url) preview.src = detail.preview_url;
        preview.alt = detail.alt || 'Chapter image';
    });
    panel.querySelector('.chapter-image-viewer-open')?.removeAttribute('disabled');
    if (detail.full_image_url) {
        panel.dataset.timelineBackgroundUrl = detail.full_image_url;
        panel.dataset.fullImageUrl = detail.full_image_url;
        panel.dataset.imageAlt = detail.alt || 'Chapter image';
        const marker = panel.querySelector('[data-timeline-background-marker]');
        if (marker) {
            marker.dataset.backgroundUrl = detail.full_image_url;
            marker.dataset.fullImageUrl = detail.full_image_url;
            marker.dataset.imageAlt = detail.alt || 'Chapter image';
        }
    }
});

document.addEventListener('chapter:image-event', ({detail: event}) => {
    if (event?.state !== 'chapter_image_complete' || !event.image?.url) return;
    const stage = document.querySelector('[data-library-image-leaves]');
    const identity = stage?.dataset.chapterIdentity;
    if (!identity) return;
    let chapter;
    try { chapter = JSON.parse(identity); } catch (_) { return; }
    if (!Object.keys(chapter).every(key => String(event[key]) === String(chapter[key]))) return;

    const imageIndex = Number(event.image.index);
    if (!Number.isInteger(imageIndex)) return;
    const panel = document.getElementById(`timeline-image-${imageIndex}`);
    const marker = document.getElementById(`timeline-image-background-${imageIndex}`);
    if (!panel || !marker) return;
    refreshExtensionRedrawControls(imageIndex);

    const previewUrl = new URL(event.image.url, window.location.href);
    const fullUrl = new URL(previewUrl.href);
    fullUrl.pathname = fullUrl.pathname.replace(/\/640\//, '/0/');
    const thumbUrl = new URL(previewUrl.href);
    thumbUrl.pathname = thumbUrl.pathname.replace(/\/640\//, '/96/');
    const alt = panel.dataset.imageAlt || 'Chapter image';
    panel.dataset.timelineThumbnailUrl = thumbUrl.href;
    panel.dataset.timelineBackgroundUrl = fullUrl.href;
    panel.dataset.fullImageUrl = fullUrl.href;
    marker.dataset.backgroundUrl = fullUrl.href;
    marker.dataset.fullImageUrl = fullUrl.href;
    marker.dataset.imageAlt = alt;

    const timing = panel.querySelector('.chapter-timeline-timing');
    if (timing) timing.dataset.missingImage = 'false';
    panel.querySelectorAll('.chapter-image-warning-badges wa-badge').forEach(badge => {
        if (badge.textContent.trim() === 'Image') badge.remove();
    });
    const label = panel.querySelector(`#timeline-image-label-${imageIndex}`);
    if (label) {
        label.textContent = `Image ${imageIndex}`;
        const note = event.image.note;
        if (note) {
            const badge = document.createElement('wa-badge');
            badge.className = 'chapter-still-note';
            badge.setAttribute('variant', {held: 'danger', checking: 'neutral'}[note.state] || 'warning');
            badge.title = note.reason;
            badge.textContent = note.label;
            label.append(' ', badge);
        }
    }

    // An already opened image editor contains the visible preview; update it
    // in place while preserving the current prompt and controls.
    const editor = document.getElementById(`timeline-image-editor-${imageIndex}`);
    panel.querySelectorAll('.chapter-mini-image-preview').forEach(preview => {
        preview.src = previewUrl.href.replace(/\/640\//, '/360/');
    });
    editor?.querySelector('.chapter-image-viewer-open')?.removeAttribute('disabled');
});

// Keep document order for HTMX swaps and editing. Both columns share the very
// same grid lines, including sub-second sound starts inside a spoken phrase.
function layoutTimelineStreams(list, scale) {
    const panels = Array.from(list.querySelectorAll(':scope > [data-timeline-type]'));
    const items = [];
    const pauses = new Map(Array.from(list.querySelectorAll(':scope > [data-pause-for]'),
        el => [el.dataset.pauseFor, el]));
    const anchors = new Set();
    let cursor = 0;
    for (const panel of panels) {
        const type = panel.dataset.timelineType;
        const data = panel.querySelector('.chapter-timeline-timing')?.dataset || {};
        const start = Number(data.start ?? cursor);
        const duration = Number(data.duration || 0);
        const cause = ['phrase', 'silence', 'dinkus'].includes(type);
        const expanded = panel.matches('details[open], .selected');
        items.push({panel, type, start, end: start + duration, cause, expanded,
            untimed: data.start == null && ['phrase', 'image'].includes(type)});
        if (cause) cursor = start + duration;
        if (type === 'sound') {
            if (data.anchorPhrase != null) {
                const word = list.querySelector('#phrase_' + CSS.escape(data.anchorPhrase)
                    + ' [data-word-cut="' + (Number(data.anchorWord) + 1) + '"]');
                if (word) anchors.add(word);
            }
            if (Number(data.pauseDuration)) {
                const pause = pauses.get(panel.id) || document.createElement('div');
                pauses.delete(panel.id);
                pause.dataset.pauseFor = panel.id;
                pause.className = 'timeline-pause';
                const label = 'Silence · ' + Number(data.pauseDuration).toFixed(2) + 's';
                if (pause.textContent !== label) pause.textContent = label;
                if (!pause.parentElement) list.append(pause);
                pause.hidden = timelineHideComplete;
                cursor = Number(data.pauseStart) + Number(data.pauseDuration);
                items.push({panel: pause, cause: true, start: Number(data.pauseStart), end: cursor});
            }
        }
        if (type === 'image') {
            const marker = panel.querySelector('[data-timeline-background-marker]');
            if (marker) {
                panel.dataset.fullImageUrl = marker.dataset.fullImageUrl || '';
                panel.dataset.imageAlt = marker.dataset.imageAlt || 'Chapter image';
            }
        }
    }
    for (const pause of pauses.values()) pause.remove();
    for (const word of list.querySelectorAll('[data-sound-anchor]')) {
        if (!anchors.has(word)) word.removeAttribute('data-sound-anchor');
    }
    for (const word of anchors) word.toggleAttribute('data-sound-anchor', true);

    // Clip positions are in seconds, independent of narration waits. Pack
    // simultaneous effects side by side without moving their start times.
    const sounds = items.filter(i => i.type === 'sound' && !i.panel.hidden && i.end > i.start)
        .sort((a, b) => a.start - b.start);
    let lanes = [];
    for (const sound of sounds) {
        if (lanes.every(end => end <= sound.start)) lanes = [];
        let lane = lanes.findIndex(end => end <= sound.start);
        if (lane < 0) lane = lanes.length;
        lanes[lane] = sound.end;
        sound.lane = lane;
        sound.lanes = lanes;
    }
    // Merge occupied intervals so each panel can find a possible overlap
    // without walking every sound cue. Keep the individual lanes above.
    const occupied = [];
    for (const {start, end} of sounds) {
        const last = occupied.at(-1);
        if (last && start <= last.end) last.end = Math.max(last.end, end);
        else occupied.push({start, end});
    }
    const overlapsSound = (start, end) => {
        let first = 0;
        let last = occupied.length;
        while (first < last) {
            const middle = (first + last) >>> 1;
            if (occupied[middle].end <= start) first = middle + 1;
            else last = middle;
        }
        return first < occupied.length && occupied[first].start < end;
    };
    const lines = new Map();
    const line = seconds => {
        const key = Math.round(seconds * 1e6);
        if (!lines.has(key)) lines.set(key, {key, editors: []});
        return lines.get(key);
    };
    for (const item of items) {
        item.first = line(item.start);
        item.last = line(item.end);
        if (!item.panel.hidden && (item.expanded || item.untimed)) item.first.editors.push(item);
    }
    const rows = [];
    const times = [...lines.values()].sort((a, b) => a.key - b.key);
    // Round boundaries, not individual durations, to avoid fractional
    // pixel accumulation in long chapters.
    const pixel = time => Math.round(time.key * scale * 64 / 1e6) / 64;
    for (const [index, point] of times.entries()) {
        point.before = rows.length + 1;
        for (const item of point.editors) {
            item.row = rows.length + 1;
            rows.push('auto');
        }
        point.after = rows.length + 1;
        const next = times[index+1];
        if (next) rows.push(pixel(next) - pixel(point) + 'px');
    }
    list.style.gridTemplateRows = rows.join(' ') || 'none';
    for (const item of items) {
        const {panel, start, end, first, last, cause, expanded, type} = item;
        if (panel.hidden) continue;
        panel.style.gridColumn = expanded ? '1 / -1' : cause ? '1' : '2';
        panel.style.gridRow = item.row ? String(item.row) : first === last
            ? first.after + ' / auto' : first.after + ' / ' + last.before;
        panel.toggleAttribute('data-compact', !expanded && !item.untimed);
        const marker = !expanded && first === last && !item.untimed;
        panel.toggleAttribute('data-marker', marker);
        if (marker) {
            panel.style.setProperty('--marker-offset', (first.markerCount || 0) * 1.6 + 'rem');
            first.markerCount = (first.markerCount || 0) + 1;
        }
        panel.toggleAttribute('data-short', (end-start)*scale < 72);
        panel.toggleAttribute('data-tiny', (end-start)*scale < 45);
        const overlap = !cause && !expanded && end > start && overlapsSound(start, end);
        const width = overlap ? (type === 'image' ? 58 : 42 / item.lanes.length) : 100;
        panel.style.width = width + '%';
        panel.style.marginInlineStart = (overlap && type === 'sound' ? 58 + width * item.lane : 0) + '%';
    }
    list.dispatchEvent(new list.ownerDocument.defaultView.Event('timeline-layout'));
}

function initializeTimelineStreams(list) {
    if (!list.hasAttribute('data-streams') || list.dataset.streamsReady) return;
    list.dataset.streamsReady = 'true';
    const scale = document.getElementById('timeline-scale');
    const layout = () => layoutTimelineStreams(list, Number(scale.value));
    let layoutFrame = 0;
    const scheduleLayout = () => {
        if (layoutFrame) return;
        layoutFrame = requestAnimationFrame(() => {
            layoutFrame = 0;
            layout();
        });
    };
    const observer = new MutationObserver(records => {
        if (records.some(r => r.target === list ||
            (r.type === 'attributes' && r.target.parentElement === list && r.target.hasAttribute('data-timeline-type')
                && (r.attributeName !== 'class' ||
                    (r.oldValue || '').split(/\s+/).includes('selected') !== r.target.classList.contains('selected'))) ||
            (r.type === 'childList' && r.target.closest?.('[data-timeline-type]')
                ?.matches('.selected, details[open]')) ||
            (r.type === 'childList' && [...r.addedNodes].some(node =>
                node.matches?.('.chapter-timeline-timing, [data-timeline-background-marker]'))))) scheduleLayout();
    });
    observer.observe(list, {childList: true, subtree: true, attributes: true,
        attributeOldValue: true, attributeFilter: ['class','open','hidden']});
    const zoom = () => {
        const viewport = list.closest('[data-scroll-viewport]');
        const anchor = [...list.querySelectorAll(':scope > [data-timeline-type]')].find(panel =>
            !panel.hidden && panel.getBoundingClientRect().bottom > viewport.getBoundingClientRect().top);
        const top = anchor?.getBoundingClientRect().top;
        cancelAnimationFrame(layoutFrame);
        layoutFrame = 0;
        layout();
        if (anchor) viewport.scrollTop += anchor.getBoundingClientRect().top - top;
    };
    scale.addEventListener('change', zoom);
    document.addEventListener('htmx:beforeCleanupElement', function cleanup(event) {
        if (event.detail.elt !== list && !event.detail.elt.contains?.(list)) return;
        observer.disconnect();
        cancelAnimationFrame(layoutFrame);
        scale.removeEventListener('change', zoom);
        document.removeEventListener('htmx:beforeCleanupElement', cleanup);
    });
    layout();
}

// Capture play before the summary's lazy-load click and native details toggle.
async function playTimelineAnimation(button) {
    const panel = button.closest('details.chapter-timeline-image');
    const editor = panel.querySelector('.chapter-mini-image-editor');
    panel.open = true;
    if (!panel.querySelector('.chapter-animation-video')) {
        await htmx.ajax('GET', button.dataset.editorUrl, {target: editor, swap: 'innerHTML'});
    }
    const tabs = editor.querySelector('.chapter-image-editor-tabs');
    if (tabs) tabs.active = 'animation';
    initializeChapterAnimationPlayers();
    const video = panel.querySelector('video');
    const player = window.videojs?.getPlayer(`timeline-animation-player-${panel.dataset.timelineIndex}`);
    if (!player && !video) return;
    await (player ? player.play() : video.play());
}
document.addEventListener('click', event => {
    const button = event.target.closest('[data-timeline-play]');
    if (!button) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    playTimelineAnimation(button).catch(error => {
        console.error(error);
        const status = document.getElementById('chapter-timeline-status');
        if (status) status.textContent = 'Could not play the animation. Use the video controls to try again.';
    });
}, true);

function initializeChapterAnimationPlayers() {
    if (!window.videojs) return;
    document.querySelectorAll('.chapter-timeline-image-preview').forEach(preview => {
        if (preview.dataset.videoControlsInitialized) return;
        preview.dataset.videoControlsInitialized = 'true';
        preview.addEventListener('click', event => {
            if (!event.target.closest('.chapter-animation-video')) return;
            // Let player controls handle the click before stopping the summary toggle.
            event.stopPropagation();
            event.preventDefault();
        });
    });
    document.querySelectorAll('video.chapter-animation-video').forEach(video => {
        const existing = videojs.getPlayer(video.id);
        if (existing && !existing.isDisposed()) {
            if (existing.el().contains(video)) return;
            // A completion refresh can replace the preview before HTMX sees
            // it. Release the detached player before reusing its DOM id.
            existing.dispose();
        }
        const panel = video.closest('details.chapter-timeline-image');
        const player = videojs(video, { controls: true, fluid: true, responsive: true, preload: 'metadata' });
        if (panel) player.on('play', () => {
            if (!panel.open) player.pause();
        });
    });
}
document.addEventListener('DOMContentLoaded', initializeChapterAnimationPlayers);
document.addEventListener('htmx:afterSettle', initializeChapterAnimationPlayers);
document.addEventListener('htmx:beforeCleanupElement', event => {
    if (!window.videojs) return;
    const element = event.detail.elt;
    Object.values(videojs.getPlayers()).forEach(player => {
        if (!player || player.isDisposed()) return;
        const playerElement = player.el();
        if (playerElement.classList.contains('chapter-animation-video') &&
            (element === playerElement || element.contains(playerElement))) {
            player.dispose();
        }
    });
});

// Websocket progress replaces the status node; refresh only the completed image's editor.
const completedTimelineImages = new Set();
const completedChapterAnimations = new Set();
let chapterAnimationNoticeTimer;
async function refreshCompletedChapterAnimation(panel, imageIndex, jobId) {
    const response = await fetch(panel.dataset.animationRefreshUrl);
    if (!response.ok) throw new Error('Could not refresh the completed animation panel');
    const updated = new DOMParser().parseFromString(await response.text(), 'text/html');
    const preview = updated.getElementById(`timeline-image-preview-${imageIndex}`);
    const timing = updated.getElementById(`chapter-image-timing-${imageIndex}`);
    const currentPreview = document.getElementById(`timeline-image-preview-${imageIndex}`);
    const currentTiming = document.getElementById(`chapter-image-timing-${imageIndex}`);
    if (!preview || !timing || !currentPreview || !currentTiming) {
        throw new Error('The timeline image panel is not ready to refresh');
    }
    const previousPlayer = window.videojs?.getPlayer(`timeline-animation-player-${imageIndex}`);
    if (previousPlayer && !previousPlayer.isDisposed() && currentPreview.contains(previousPlayer.el())) {
        previousPlayer.dispose();
    }
    preview.removeAttribute('hx-swap-oob');
    timing.removeAttribute('hx-swap-oob');
    currentPreview.replaceWith(preview);
    currentTiming.replaceWith(timing);
    panel.classList.add('animation-just-completed');
    window.setTimeout(() => panel.classList.remove('animation-just-completed'), 5000);
    initializeChapterAnimationPlayers();
    completedChapterAnimations.add(`${jobId}:${imageIndex}`);
}
function refreshCompletedChapterAnimations() {
    document.querySelectorAll('[data-video-action="chapter_missing_animations"][data-animation-completed-indices]')
        .forEach(status => {
            let indices;
            try { indices = JSON.parse(status.dataset.animationCompletedIndices); } catch (_) { return; }
            if (!Array.isArray(indices)) return;
            for (const value of indices) {
                const imageIndex = Number(value);
                if (!Number.isInteger(imageIndex)) continue;
                const key = `${status.dataset.videoJob}:${imageIndex}`;
                if (completedChapterAnimations.has(key)) continue;
                const panel = document.getElementById(`timeline-image-${imageIndex}`);
                if (!panel) continue;
                const notice = document.getElementById('chapter-timeline-status');
                if (notice) {
                    notice.hidden = false;
                    notice.textContent = `Animation complete for image ${imageIndex}.`;
                    window.clearTimeout(chapterAnimationNoticeTimer);
                    chapterAnimationNoticeTimer = window.setTimeout(() => {
                        if (notice.textContent === `Animation complete for image ${imageIndex}.`) notice.hidden = true;
                    }, 6000);
                }
                refreshCompletedChapterAnimation(panel, imageIndex, status.dataset.videoJob)
                    .catch(error => console.error(error));
            }
        });
}
async function refreshTimelineScene(panel) {
    const response = await fetch(panel.dataset.imageEditorUrl);
    if (!response.ok) throw new Error('Could not refresh the scene editor');
    const updated = new DOMParser().parseFromString(await response.text(), 'text/html');
    // Keep the mounted controls, focus, and layout intact during background updates.
    panel.querySelectorAll('[name]').forEach(control => {
        const replacement = updated.querySelector(`[name="${control.name}"]`);
        if (replacement) control.value = replacement.getAttribute('value') ?? '';
    });
    const scene = panel.closest('[data-timeline-type="scene"]');
    const preview = updated.querySelector('img');
    if (preview) {
        scene.querySelectorAll('img').forEach(image => {
            if (image.getAttribute('src') !== preview.getAttribute('src')) {
                image.src = preview.getAttribute('src');
            }
            if (image.hasAttribute('data-full-image-url')) image.dataset.fullImageUrl = preview.getAttribute('src');
        });
        panel.querySelector('[data-view-image]')?.toggleAttribute('disabled',
            updated.querySelector('[data-view-image]').hasAttribute('disabled'));
    }
}
function refreshCompletedTimelineImages() {
    document.querySelectorAll('[data-extension-description-status] [data-video-job]').forEach(status => {
        const container = status.closest('[data-extension-description-status]');
        const form = container.closest('form');
        const button = form?.querySelector('[data-extension-description-button]');
        const target = document.getElementById(container.dataset.extensionDescriptionTarget);
        const busy = ['queued', 'running'].includes(status.dataset.videoState);
        if (button) { button.disabled = busy; button.loading = busy; }
        if (target) target.disabled = busy;
        if (busy || status.dataset.videoState !== 'complete' || status.dataset.descriptionRefreshed || !target) return;
        status.dataset.descriptionRefreshed = 'true';
        htmx.ajax('GET', container.dataset.extensionDescriptionRefreshUrl, { target, swap: 'outerHTML' });
    });
    document.querySelectorAll('[data-animation-description-status] [data-video-job]').forEach(status => {
        const container = status.closest('[data-animation-description-status]');
        const button = container.closest('.chapter-mini-image-editor')
            ?.querySelector('[data-animation-description-button]');
        if (status.dataset.videoState === 'queued' || status.dataset.videoState === 'running') {
            if (button) button.disabled = true;
            return;
        }
        if (button) button.disabled = false;
        if (status.dataset.videoState !== 'complete' || status.dataset.descriptionRefreshed) return;
        status.dataset.descriptionRefreshed = 'true';
        const target = document.getElementById(container.dataset.animationDescriptionTarget);
        if (!target) return;
        htmx.ajax('GET', container.dataset.animationDescriptionRefreshUrl, {
            target,
            swap: 'outerHTML',
        });
    });
    document.querySelectorAll('[data-image-editor-url] [data-video-job]').forEach(status => {
        if (status.closest('[data-animation-description-status], [data-extension-description-status]')) return;
        const editor = status.closest('.chapter-mini-image-editor');
        const redrawButton = editor?.querySelector('[data-redraw-extensions-button]');
        if (redrawButton) redrawButton.disabled = ['queued', 'running'].includes(status.dataset.videoState);
        if (status.dataset.videoState !== 'complete') {
            completedTimelineImages.delete(status.dataset.videoJob);
            return;
        }
        if (completedTimelineImages.has(status.dataset.videoJob)) return;
        completedTimelineImages.add(status.dataset.videoJob);
        const panel = status.closest('[data-image-editor-url]');
        if (panel.closest('[data-timeline-type="scene"]')) {
            refreshTimelineScene(panel).catch(error => {
                completedTimelineImages.delete(status.dataset.videoJob);
                console.error(error);
            });
            return;
        }
        const imageIndex = status.closest('[data-center-generated-image]')?.dataset.centerGeneratedImage;
        htmx.ajax('GET', panel.dataset.imageEditorUrl, {
            target: panel.dataset.imageEditorTarget, swap: 'innerHTML',
        }).then(async () => {
            if (imageIndex === undefined) return;
            const panel = document.getElementById(`timeline-image-${imageIndex}`);
            const viewport = document.getElementById('chapter-timeline-scroll');
            if (!panel || !viewport) return;
            requestAnimationFrame(() => {
                if (!panel.isConnected || !viewport.isConnected) return;
                const panelTop = panel.getBoundingClientRect().top;
                const viewportTop = viewport.getBoundingClientRect().top;
                const target = viewport.scrollTop + panelTop - viewportTop
                    - Math.max(0, (viewport.clientHeight - panel.offsetHeight) / 2);
                viewport.scrollTo({ top: Math.max(0, target), behavior: 'smooth' });
            });
        }).catch(error => {
            completedTimelineImages.delete(status.dataset.videoJob);
            console.error(error);
        });
    });
}
document.addEventListener('htmx:wsAfterMessage', refreshCompletedTimelineImages);
document.addEventListener('htmx:wsAfterMessage', refreshCompletedChapterAnimations);
// HTMX may fire wsAfterMessage before the OOB progress swap is settled. Check
// again after settling so a final completion message cannot be missed.
document.addEventListener('htmx:afterSettle', refreshCompletedTimelineImages);
document.addEventListener('htmx:afterSettle', refreshCompletedChapterAnimations);

// Read the current timeline each time so newly generated and reordered images participate.
let viewedChapterImage = null;
let viewedChapterImageType = 'image';
function navigateChapterImage(direction = 0) {
    const images = Array.from(document.querySelectorAll(
        'details.chapter-timeline-image[data-full-image-url], .chapter-timeline-scene > summary > img[data-full-image-url]'
    )).filter(image => image.dataset.fullImageUrl);
    const position = images.findIndex(image => image.closest('[data-timeline-index]').dataset.timelineIndex === viewedChapterImage && image.closest('[data-timeline-type]').dataset.timelineType === viewedChapterImageType);
    const image = images[position + direction];
    if (position < 0 || !image) return;
    viewedChapterImage = image.closest('[data-timeline-index]').dataset.timelineIndex;
    viewedChapterImageType = image.closest('[data-timeline-type]').dataset.timelineType;
    const fullImage = document.getElementById('chapter-image-full');
    fullImage.src = image.dataset.fullImageUrl;
    fullImage.alt = image.dataset.imageAlt || image.alt || 'Chapter image';
    document.getElementById('chapter-image-viewer').label = `${viewedChapterImageType === 'scene' ? 'Scene' : 'Image'} ${viewedChapterImage}`;
    document.getElementById('chapter-image-previous').disabled = position + direction === 0;
    document.getElementById('chapter-image-next').disabled = position + direction === images.length - 1;
}
document.addEventListener('click', event => {
    const opener = event.target.closest('[data-view-image]');
    if (opener && !opener.disabled) {
        viewedChapterImage = opener.dataset.viewImage;
        viewedChapterImageType = opener.dataset.viewType || 'image';
        navigateChapterImage();
        document.getElementById('chapter-image-viewer').open = true;
    }
    if (event.target.closest('#chapter-image-previous')) navigateChapterImage(-1);
    if (event.target.closest('#chapter-image-next')) navigateChapterImage(1);
});
document.addEventListener('keydown', event => {
    if (!document.getElementById('chapter-image-viewer')?.open) return;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        navigateChapterImage(event.key === 'ArrowLeft' ? -1 : 1);
    }
});


function initializeTimelineImageNavigation(list) {
    if (list.dataset.imageNavigationInitialized) return;
    const viewport = list.closest('[data-scroll-viewport]');
    const nav = viewport?.parentElement.querySelector('.chapter-timeline-image-nav');
    if (!nav) return;
    list.dataset.imageNavigationInitialized = 'true';
    const listeners = new AbortController();
    const options = {signal: listeners.signal};
    let signature = '';
    let images = [];
    let buttons = new Map();
    let selected;
    let positions = null;
    let frame = 0;
    let pausedUntil = 0;
    let resumeTimer;
    const synchronize = () => {
        frame = 0;
        if (!images.length || !viewport.clientHeight || !nav.clientHeight) return;
        const bounds = viewport.getBoundingClientRect();
        const middle = Math.max(bounds.top, Math.min(bounds.bottom, window.innerHeight / 2));
        if (positions === null) {
            const offset = viewport.scrollTop - bounds.top;
            positions = images.map(image => ({image, top: image.getBoundingClientRect().top + offset}))
                .sort((a, b) => a.top - b.top);
        }
        const position = viewport.scrollTop + middle - bounds.top;
        let first = 0;
        let last = positions.length;
        while (first < last) {
            const index = (first + last) >>> 1;
            if (positions[index].top <= position) first = index + 1;
            else last = index;
        }
        const current = positions[Math.max(0, first - 1)].image;
        const index = current.dataset.timelineIndex;
        const next = buttons.get(`${current.dataset.timelineType}:${index}`);
        if (next !== selected) {
            selected?.removeAttribute('aria-current');
            next?.setAttribute('aria-current', 'true');
            selected = next;
        }
        // Highlight follows the timeline even while the user browses the strip.
        if (!selected || performance.now() < pausedUntil) return;
        const firstButton = nav.querySelector('[data-jump-image]');
        const padding = Math.max(4, (nav.clientHeight - firstButton.getBoundingClientRect().height) / 2);
        if (nav.style.paddingBlock !== `${padding}px`) nav.style.paddingBlock = `${padding}px`;
        const thumbnail = selected.getBoundingClientRect();
        const strip = nav.getBoundingClientRect();
        const top = nav.scrollTop + thumbnail.top + thumbnail.height / 2 - strip.top - nav.clientHeight / 2;
        if (Math.abs(nav.scrollTop - top) > 1) nav.scrollTo({top: Math.max(0, top), behavior: 'instant'});
    };
    const schedule = () => {
        if (!frame) frame = requestAnimationFrame(synchronize);
    };
    const positionsChanged = () => {
        positions = null;
        schedule();
    };
    const pauseCentering = () => {
        pausedUntil = performance.now() + 60_000;
        clearTimeout(resumeTimer);
        resumeTimer = setTimeout(schedule, 60_000);
    };
    nav.addEventListener('pointerdown', pauseCentering, options);
    nav.addEventListener('pointermove', event => {
        if (event.buttons) pauseCentering();
    }, options);
    nav.addEventListener('touchstart', pauseCentering, {...options, passive: true});
    nav.addEventListener('touchmove', pauseCentering, {...options, passive: true});
    nav.addEventListener('wheel', pauseCentering, {...options, passive: true});
    nav.addEventListener('keydown', event => {
        if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) pauseCentering();
    }, options);
    viewport.addEventListener('scroll', schedule, {...options, passive: true});
    window.addEventListener('resize', positionsChanged, options);
    list.addEventListener('timeline-layout', positionsChanged, options);
    const rebuild = () => {
        images = Array.from(list.querySelectorAll(':scope > [data-timeline-type="image"], :scope > [data-timeline-type="scene"]')).filter(panel => !panel.hidden);
        const items = images.map(panel => {
            const type = panel.dataset.timelineType;
            const preview = panel.querySelector('summary > img');
            const url = new URL(type === 'scene' ? preview.src : panel.dataset.timelineThumbnailUrl, location.href);
            const marker = panel.querySelector('[data-timeline-background-marker]');
            if (marker?.dataset.backgroundUrl) {
                const version = new URL(marker.dataset.backgroundUrl, location.href).searchParams.get('v');
                if (version) url.searchParams.set('v', version);
            }
            return {type, index: panel.dataset.timelineIndex, root: panel.dataset.sequenceRoot || panel.dataset.timelineIndex, url: url.href};
        });
        const nextSignature = JSON.stringify(items);
        if (nextSignature !== signature) {
            signature = nextSignature;
            const position = nav.scrollTop;
            const groups = [];
            buttons = new Map();
            selected = undefined;
            let group;
            for (const {type, index, root, url} of items) {
                if (!group || group.dataset.sequenceRoot !== root || type === 'scene' || group.dataset.timelineType !== type) {
                    group = document.createElement('div');
                    group.className = 'chapter-timeline-image-group';
                    group.dataset.sequenceRoot = root;
                    group.dataset.timelineType = type;
                    group.setAttribute('role', 'group');
                    group.setAttribute('aria-label', type === 'scene' ? `Scene ${index}` : `Image ${root} and its injections`);
                    groups.push(group);
                }
                const button = document.createElement('button');
                button.type = 'button';
                button.dataset.jumpImage = index;
                button.dataset.jumpType = type;
                button.title = `Jump to ${type} ${index}`;
                button.setAttribute('aria-label', button.title);
                buttons.set(`${type}:${index}`, button);
                const image = document.createElement('img');
                image.src = url;
                image.alt = '';
                image.loading = 'lazy';
                image.decoding = 'async';
                const label = document.createElement('span');
                label.textContent = type === 'scene' ? `Scene ${index}` : index;
                button.append(image, label);
                group.append(button);
            }
            nav.replaceChildren(...groups);
            nav.scrollTop = position;
        }
        positionsChanged();
    };
    nav.addEventListener('click', event => {
        const button = event.target.closest('[data-jump-image]');
        if (!button) return;
        const panel = document.getElementById(`timeline-${button.dataset.jumpType}-${button.dataset.jumpImage}`);
        if (!panel || !list.contains(panel)) return;
        const bounds = viewport.getBoundingClientRect();
        const middle = Math.max(bounds.top, Math.min(bounds.bottom, window.innerHeight / 2));
        const top = viewport.scrollTop + panel.getBoundingClientRect().top - middle;
        viewport.scrollTo({top: Math.max(0, top + 1), behavior: 'instant'});
        schedule();
    }, options);
    const observer = new MutationObserver(rebuild);
    observer.observe(list, {childList: true, subtree: true, attributes: true,
        attributeFilter: ['data-timeline-thumbnail-url', 'data-background-url', 'data-sequence-root', 'src', 'hidden']});
    const sizes = new ResizeObserver(positionsChanged);
    sizes.observe(viewport);
    sizes.observe(nav);
    sizes.observe(list);
    document.addEventListener('htmx:beforeCleanupElement', function cleanup(event) {
        if (event.detail.elt !== list && !event.detail.elt.contains?.(list)) return;
        observer.disconnect();
        sizes.disconnect();
        listeners.abort();
        cancelAnimationFrame(frame);
        clearTimeout(resumeTimer);
        document.removeEventListener('htmx:beforeCleanupElement', cleanup);
    });
    rebuild();
}

document.addEventListener('htmx:responseError', event => {
    const panel = event.detail.elt?.closest('[data-timeline-type="sound"]');
    const error = panel?.querySelector('[data-sound-error]');
    if (!error) return;
    error.hidden = false;
    error.textContent = event.detail.xhr.responseText || 'Could not save sound effect.';
});

// Sound panels are inserted and replaced by HTMX. Keep generation local to the
// clicked row and leave its saved recording and mixer intact until Save.
document.addEventListener('click', async event => {
    const button = event.target.closest('[data-generate-sound]');
    if (!button || button.disabled) return;
    const panel = button.closest('[data-timeline-type="sound"]');
    const description = panel.querySelector('[name="requested_description"]');
    const prompt = description.value.trim();
    const status = panel.querySelector('[data-generation-status]');
    if (!prompt) {
        panel.querySelector('.sound-request').open = true;
        status.textContent = 'Enter a Requested sound description first.';
        description.focus();
        return;
    }
    const save = button.closest('form').querySelector('[type="submit"]');
    button.disabled = true;
    save.disabled = true;
    status.textContent = 'Generating with Stable Audio 3 Medium…';
    try {
        const response = await fetch(button.dataset.generateSound, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({prompt, duration: 6})
        });
        const result = await response.json();
        if (!response.ok || !result.filename) {
            throw new Error(result.error || 'Could not generate a recording.');
        }
        const select = panel.querySelector('[name="sound_file"]');
        const option = document.createElement('wa-option');
        option.value = result.filename;
        option.textContent = prompt.slice(0, 80);
        select.append(option);
        await option.updateComplete;
        select.value = result.filename;
        panel.querySelector('[name="freesound_url"]').value = '';
        const preview = panel.querySelector('[data-generated-preview]');
        const audio = document.createElement('audio');
        audio.controls = true;
        audio.setAttribute('aria-label', 'Generated recording preview');
        audio.src = button.dataset.audioUrl.replace('__filename__', encodeURIComponent(result.filename));
        preview.replaceChildren(audio);
        preview.hidden = false;
        status.textContent = 'Preview the new recording, then choose Save sound effect to use it.';
    } catch (error) {
        status.textContent = error.message || 'Could not generate a recording.';
    } finally {
        button.disabled = false;
        save.disabled = false;
    }
});
