(() => {
    function initializePlayers() {
        if (!window.videojs) return;
        document.querySelectorAll('video.textoviva-video').forEach(video => {
            if (videojs.getPlayer(video.id)) return;
            const videoUrl = video.dataset.videoUrl || video.src;
            const pauseUrl = video.dataset.pauseUrl;
            const timelineUrl = video.dataset.timelineUrl;
            const player = videojs(video, {
                controls: false,
                fluid: false,
                responsive: true,
                preload: 'metadata',
                loop: false,
            });
            const stack = player.el().closest('#player-stack');
            const playerElement = player.el();
            const surface = document.createElement('div');
            surface.className = 'textoviva-player-surface';
            playerElement.before(surface);
            surface.append(playerElement);
            const transport = stack?.querySelector('[data-video-transport]');
            if (transport) surface.append(transport);
            const transportStatus = stack?.querySelector('[data-video-status]');
            const action = name => transport?.querySelector(`[data-video-action="${name}"]`);
            function setAction(name, label, icon, pressed) {
                const button = action(name);
                if (!button) return;
                button.setAttribute('aria-label', label);
                button.title = label;
                button.querySelector('wa-icon').name = icon;
                if (pressed !== undefined) button.setAttribute('aria-pressed', String(pressed));
            }
            function syncTransport() {
                setAction('play', player.paused() ? 'Play' : 'Pause', player.paused() ? 'play' : 'pause');
                const muted = player.muted() || player.volume() === 0;
                setAction('mute', muted ? 'Unmute' : 'Mute', muted ? 'volume-xmark' : 'volume-high', muted);
                const pip = document.pictureInPictureElement === video;
                setAction('pip', pip ? 'Exit picture-in-picture' : 'Picture-in-picture', 'clone', pip);
                const fullscreen = document.fullscreenElement === surface;
                setAction('fullscreen', fullscreen ? 'Exit fullscreen' : 'Fullscreen', fullscreen ? 'compress' : 'expand', fullscreen);
                if (action('pip')) action('pip').hidden = !document.pictureInPictureEnabled || !video.requestPictureInPicture;
                if (action('fullscreen')) action('fullscreen').hidden = !document.fullscreenEnabled;
            }
            transport?.addEventListener('click', async event => {
                const button = event.target.closest('[data-video-action]');
                if (!button) return;
                try {
                    if (transportStatus) transportStatus.hidden = true;
                    switch (button.dataset.videoAction) {
                        case 'play': if (player.paused()) await player.play(); else player.pause(); break;
                        case 'mute':
                            const wasMuted = player.muted() || player.volume() === 0;
                            if (player.volume() === 0) player.volume(1);
                            player.muted(!wasMuted); break;
                        case 'pip':
                            if (document.pictureInPictureElement === video) await document.exitPictureInPicture();
                            else await video.requestPictureInPicture();
                            break;
                        case 'fullscreen':
                            if (document.fullscreenElement === surface) await document.exitFullscreen();
                            else await surface.requestFullscreen();
                            break;
                    }
                    syncTransport();
                } catch (error) {
                    if (transportStatus) {
                        transportStatus.hidden = false;
                        const messages = {
                            pip: 'Picture-in-picture is unavailable in this browser or window.',
                            fullscreen: 'Fullscreen is unavailable in this browser or window.',
                            play: 'The video could not play. Check that it has finished loading.',
                            mute: 'Could not change the sound. Try again.',
                        };
                        transportStatus.textContent = messages[button.dataset.videoAction];
                    }
                }
            });
            ['play', 'pause', 'ended', 'volumechange', 'loadedmetadata'].forEach(name => player.on(name, syncTransport));
            document.addEventListener('fullscreenchange', syncTransport);
            video.addEventListener('enterpictureinpicture', syncTransport);
            video.addEventListener('leavepictureinpicture', syncTransport);
            syncTransport();
            player.on('dispose', () => {
                document.removeEventListener('fullscreenchange', syncTransport);
                video.removeEventListener('enterpictureinpicture', syncTransport);
                video.removeEventListener('leavepictureinpicture', syncTransport);
            });
            const controls = stack
                ? Array.from(stack.children).filter(child => child !== surface)
                : [];
            function fitPlayer() {
                if (!stack || player.isDisposed() || document.fullscreenElement === surface) return;
                const bounds = stack.getBoundingClientRect();
                if (bounds.width <= 0) return;
                const controlsHeight = controls.reduce((height, element) => height + element.getBoundingClientRect().height, 0);
                const gap = parseFloat(getComputedStyle(stack).rowGap) || 0;
                const panelHeight = bounds.height - controlsHeight - gap - 16;
                const viewportHeight = window.innerHeight - Math.max(0, bounds.top) - controlsHeight - gap - 16;
                // Keep a useful preview; the column can scroll to its inspector and actions.
                const availableHeight = Math.max(Math.min(260, window.innerHeight * 0.45),
                    Math.min(panelHeight, viewportHeight));
                if (!availableHeight) return;
                const ratio = player.videoWidth() && player.videoHeight()
                    ? player.videoWidth() / player.videoHeight() : 16 / 9;
                const width = Math.min(bounds.width, availableHeight * ratio);
                player.dimensions(bounds.width, width / ratio);
                player.el().style.marginInline = 'auto';
            }
            const sizeObserver = new ResizeObserver(fitPlayer);
            if (stack) sizeObserver.observe(stack);
            controls.forEach(element => sizeObserver.observe(element));
            window.addEventListener('resize', fitPlayer);
            document.addEventListener('column-expanded', fitPlayer);
            ['loadedmetadata', 'resize', 'fullscreenchange'].forEach(name => player.on(name, fitPlayer));
            player.ready(fitPlayer);
            player.on('dispose', () => {
                sizeObserver.disconnect();
                window.removeEventListener('resize', fitPlayer);
                document.removeEventListener('column-expanded', fitPlayer);
            });
            let timeline = null;
            const inspector = stack?.querySelector('[data-frame-inspector]');
            const field = name => stack?.querySelector(`[data-frame-${name}]`);
            const metadataDisplay = field('metadata');
            const slider = field('slider');
            let metadataRequest = 0;
            const lastFrame = () => {
                const duration = player.duration();
                return timeline && Number.isFinite(duration) && duration > 0
                    ? Math.max(0, Math.ceil(duration * timeline.fps) - 1) : 0;
            };
            const currentFrame = () => Math.max(0, Math.min(lastFrame(), Math.floor(player.currentTime() * timeline.fps)));
            function updateFramePosition() {
                if (!slider || !timeline) return;
                const frame = currentFrame();
                const last = lastFrame();
                slider.max = String(last);
                slider.disabled = !last;
                slider.value = String(frame);
                slider.setAttribute('aria-valuetext', `Frame ${frame} of ${last}`);
                field('number').textContent = `Frame ${frame.toLocaleString()}`;
                slider.parentElement.style.setProperty('--frame-position', `${last ? frame / last * 100 : 0}%`);
                const milliseconds = Math.round(frame / timeline.fps * 1000);
                const minutes = Math.floor(milliseconds / 60000);
                const seconds = Math.floor(milliseconds / 1000) % 60;
                field('time').textContent = `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}.${String(milliseconds % 1000).padStart(3, '0')}`;
                field('total').textContent = `${(last + 1).toLocaleString()} frames · ${timeline.fps} fps`;
                inspector.querySelectorAll('[data-frame-step]').forEach(button => {
                    button.disabled = !last || (Number(button.dataset.frameStep) < 0 ? frame === 0 : frame === last);
                });
            }
            function seekFrame(frame) {
                if (!timeline || !lastFrame()) return;
                player.pause();
                frame = Math.max(0, Math.min(lastFrame(), frame));
                // Seek inside the selected frame rather than on a floating-point boundary.
                player.currentTime((frame + 0.25) / timeline.fps);
                updateFramePosition();
            }
            slider?.addEventListener('input', () => seekFrame(Number(slider.value)));
            inspector?.querySelectorAll('[data-frame-step]').forEach(button => {
                button.addEventListener('click', () => seekFrame(currentFrame() + Number(button.dataset.frameStep)));
            });
            function refreshFrameMetadata() {
                if (!metadataDisplay || !timeline || player.isDisposed()) return;
                updateFramePosition();
                const frame = currentFrame();
                const request = ++metadataRequest;
                const url = new URL(video.dataset.frameMetadataUrl, window.location.href);
                url.searchParams.set('frame', frame);
                field('source').hidden = true;
                metadataDisplay.textContent = 'Finding original image…';
                fetch(url, { cache: 'no-store' }).then(response => {
                    if (!response.ok) throw new Error('Could not load frame metadata');
                    return response.json();
                }).then(data => {
                    if (request !== metadataRequest || player.isDisposed()) return;
                    const info = data.metadata;
                    if (!info) {
                        metadataDisplay.textContent = 'This video has no saved source for this frame. New renders include it.';
                        return;
                    }
                    const animation = /(?:^|[/\\])animation[/\\]/.test(info.image_path || '');
                    const image = timeline.images.filter(item => item.start <= frame).at(-1);
                    field('kind').textContent = animation ? 'Animation' : info.source_motion ? 'Camera motion' : 'Still image';
                    field('image').textContent = image ? `Image ${image.index}` : '';
                    const sourceFrame = (info.image_filename || '').match(/(?:frame_)?(\d+)\.[^.]+$/);
                    field('source-title').textContent = animation && sourceFrame
                        ? `Original frame ${Number(sourceFrame[1]).toLocaleString()}` : 'Original artwork';
                    const parts = [];
                    if (info.phrase_id != null) parts.push(`Phrase ${info.phrase_id}`);
                    if (Number.isFinite(info.first_frame_index) && Number.isFinite(info.max_frame_index)) {
                        parts.push(`Frames ${info.first_frame_index.toLocaleString()}–${info.max_frame_index.toLocaleString()}`);
                    }
                    field('span').textContent = parts.join(' · ');
                    const original = new URL(video.dataset.originalFrameUrl, window.location.href);
                    original.searchParams.set('time', (frame + 0.25) / timeline.fps);
                    const preview = field('original');
                    preview.onload = () => {
                        if (request !== metadataRequest) return;
                        metadataDisplay.textContent = `${preview.naturalWidth} × ${preview.naturalHeight} · Before text composition`;
                    };
                    preview.onerror = () => {
                        if (request !== metadataRequest) return;
                        metadataDisplay.textContent = 'The original image is no longer on disk.';
                        field('source').hidden = true;
                    };
                    preview.src = original.href;
                    field('original-link').href = original.href;
                    field('source').hidden = false;
                    metadataDisplay.textContent = 'Loading original image…';
                }).catch(() => {
                    if (request === metadataRequest && !player.isDisposed()) {
                        metadataDisplay.textContent = 'Could not inspect this frame. Move one frame and try again.';
                    }
                });
            }
            ['loadeddata', 'pause', 'seeked', 'ended'].forEach(name => player.on(name, refreshFrameMetadata));
            let centeredPhrase = null;
            let pauseRequested = false;
            function syncTimeline(forceScroll = false) {
                if (!timeline || player.isDisposed()) return;
                updateFramePosition();
                const frame = Math.floor(player.currentTime() * timeline.fps);
                const phrase = timeline.phrases.find(item => item.start <= frame && frame <= item.end);
                // Images begin at their XML positions and persist until the next image.
                const image = timeline.images.filter(item => item.start <= frame).at(-1);
                document.documentElement.dataset.playbackFrame = String(frame);
                document.documentElement.dataset.playbackImageIndex = image ? String(image.index) : '';
                let activePhrase = null;
                document.querySelectorAll('[data-timeline-type]').forEach(item => {
                    const current = item.dataset.timelineType === 'phrase' ? phrase : image;
                    const active = Boolean(current && item.dataset.timelineIndex === String(current.index));
                    item.classList.toggle('playback-current', active);
                    if (active) item.setAttribute('aria-current', 'true');
                    else item.removeAttribute('aria-current');
                    if (active && item.dataset.timelineType === 'phrase') activePhrase = item;
                });
                const scroller = activePhrase && activePhrase.closest('#chapter-timeline-scroll');
                if (scroller && scroller.getClientRects().length) {
                    if (activePhrase !== centeredPhrase && (forceScroll === true || !player.paused())) {
                        const bounds = scroller.getBoundingClientRect();
                        const phraseBounds = activePhrase.getBoundingClientRect();
                        scroller.scrollTo({
                            top: scroller.scrollTop + phraseBounds.top - bounds.top - scroller.clientTop
                                + phraseBounds.height / 2 - scroller.clientHeight / 2,
                            behavior: 'instant',
                        });
                        centeredPhrase = activePhrase;
                    }
                } else {
                    centeredPhrase = null;
                }
                document.querySelectorAll('#phrase_accordion wa-accordion-item').forEach(item => {
                    const active = Boolean(phrase && item.id === `phrase_${phrase.index}`);
                    item.classList.toggle('playback-current', active);
                });
            }
            let animationFrame = null;
            function followPlayback() {
                syncTimeline();
                if (!player.isDisposed() && !player.paused() && !player.ended()) {
                    animationFrame = requestAnimationFrame(followPlayback);
                }
            }
            function stopFollowing() {
                if (animationFrame !== null) cancelAnimationFrame(animationFrame);
                animationFrame = null;
            }
            let timelineRequest = 0;
            function loadTimeline() {
                if (!timelineUrl) return;
                const request = ++timelineRequest;
                return fetch(timelineUrl, { cache: 'no-store' }).then(response => {
                    if (!response.ok) throw new Error('Could not load playback timeline');
                    return response.json();
                }).then(data => {
                    if (request !== timelineRequest || player.isDisposed()) return;
                    timeline = data;
                    syncTimeline();
                    refreshFrameMetadata();
                    if (pauseRequested) reportPausedFrame();
                })
                    .catch(error => console.error(error));
            }
            function refreshVideo() {
                if (player.isDisposed()) return;
                stopFollowing();
                timeline = null;
                centeredPhrase = null;
                // A completed render can replace the first frame while keeping
                // the poster URL unchanged. Bust its cache alongside the video
                // so Video.js doesn't keep a stale (or missing) poster.
                const poster = player.poster();
                if (poster) {
                    const posterUrl = new URL(poster, window.location.href);
                    posterUrl.searchParams.set('render', Date.now());
                    player.poster(posterUrl.href);
                }
                // The failed initial request may leave Video.js without a current source.
                const url = new URL(videoUrl, window.location.href);
                url.searchParams.set('render', Date.now());
                player.error(null);
                player.src({ src: url.href, type: 'video/mp4' });
                loadTimeline();
            }
            document.addEventListener('textoviva:render-complete', refreshVideo);
            player.on('dispose', () => {
                document.removeEventListener('textoviva:render-complete', refreshVideo);
            });
            if (timelineUrl) {
                loadTimeline();
                ['timeupdate', 'loadedmetadata', 'play', 'pause', 'ended'].forEach(name => {
                    player.on(name, syncTimeline);
                });
                player.on('seeked', () => { centeredPhrase = null; syncTimeline(true); });
                player.on('play', () => { stopFollowing(); followPlayback(); });
                function reportPausedFrame() {
                    stopFollowing();
                    pauseRequested = true;
                    if (!timeline) return;
                    syncTimeline();
                    const frameIndex = Math.floor(player.currentTime() * timeline.fps);
                    const image = timeline.images.filter(item => item.start <= frameIndex).at(-1);
                    if (image) {
                        pauseRequested = false;
                        document.dispatchEvent(new CustomEvent('textoviva:paused', {
                            detail: {frameIndex, imageIndex: image.index}
                        }));
                    }
                }
                player.on('pause', reportPausedFrame);
                player.on('seeked', () => {
                    if (player.paused()) reportPausedFrame();
                });
                player.on('ended', stopFollowing);
                const timingSignature = () => JSON.stringify(Array.from(
                    document.querySelectorAll('#chapter-phrase-list > [data-timeline-type]'),
                    row => [row.dataset.timelineType, row.dataset.timelineIndex,
                        row.querySelector('.chapter-timeline-time')?.textContent.trim()],
                ));
                let previousTimingSignature = timingSignature();
                let timingRefreshTimer;
                const refreshEditedTimeline = event => {
                    const target = event.detail.target || event.detail.elt;
                    if (target?.id !== 'chapter-phrase-list'
                        && !target?.closest?.('#chapter-phrase-list')) return;
                    const signature = timingSignature();
                    if (signature === previousTimingSignature) return;
                    previousTimingSignature = signature;
                    centeredPhrase = null;
                    clearTimeout(timingRefreshTimer);
                    timingRefreshTimer = setTimeout(loadTimeline, 80);
                };
                document.addEventListener('htmx:afterSettle', refreshEditedTimeline);
                document.addEventListener('column-expanded', syncTimeline);
                player.on('dispose', () => {
                    stopFollowing();
                    clearTimeout(timingRefreshTimer);
                    document.removeEventListener('htmx:afterSettle', refreshEditedTimeline);
                    document.removeEventListener('column-expanded', syncTimeline);
                    document.querySelectorAll('.playback-current').forEach(item => {
                        item.classList.remove('playback-current');
                        item.removeAttribute('aria-current');
                    });
                });
            }
            // The full Textoviva page synchronizes its workshop on pause.
            // The chapter column contains only the player.
            if (pauseUrl) {
                player.on('pause', () => {
                    if (player.isFullscreen()) player.exitFullscreen();
                    htmx.ajax('GET', pauseUrl + '?pauseTime=' + encodeURIComponent(player.currentTime()), {
                        swap: 'none',
                    });
                });
                player.on('play', () => {
                    Promise.resolve(player.requestFullscreen()).catch(() => {});
                });
            }
        });
    }

    const directorActions = new Set(['textoviva_six_shooter', 'textoviva_score']);
    const completedJobs = new Set();
    // A long run can outlive its original progress element or socket. The CPU
    // snapshot retains both the encoder result and the parent render result.
    let receivedPlan = false;
    document.addEventListener('cpu:queue-plan', ({detail: plan}) => {
        const stage = document.querySelector('[data-frame-aspect][data-chapter-identity]');
        if (!stage) return;
        const identity = JSON.parse(stage.dataset.chapterIdentity);
        let refresh = false;
        for (const task of [...(plan.completed || []), ...(plan.renders || [])]) {
            if (task.state !== 'complete') continue;
            const encoder = task.action === 'encode_video';
            if (!encoder && !directorActions.has(task.action)) continue;
            const job = encoder ? task.parent_job_id : task.job_id;
            if (!job || completedJobs.has(job)) continue;
            const status = document.getElementById(`video-progress-${job}`);
            // Other workflows have their own completion effects (including PDF updates).
            if (encoder && !directorActions.has(status?.dataset.videoAction) &&
                !plan.renders?.some(parent => parent.job_id === job &&
                    directorActions.has(parent.action))) continue;
            const chapter = encoder ? task.chapter : task;
            if (!chapter || !Object.entries(identity).every(([key, value]) =>
                String(chapter[key]) === String(value))) continue;
            if (encoder && chapter.aspect !== stage.dataset.frameAspect) continue;
            completedJobs.add(job);
            // Ignore history on page open unless we were waiting for this job.
            if (receivedPlan || status) refresh = true;
        }
        receivedPlan = true;
        if (refresh) document.dispatchEvent(new Event('textoviva:render-complete'));
    });
    document.addEventListener('htmx:wsAfterSend', event => {
        const oneShot = event.detail.elt?.closest('#textoviva-one-shot')
            ?.querySelector('[data-workflow-action="textoviva_one_shot"]');
        if (oneShot) {
            oneShot.disabled = true;
            oneShot.dataset.workflowBusy = 'true';
        }
        const button = event.detail.elt?.closest('#video-generation-notice')
            ?.querySelector('wa-button');
        if (button && !button.hasAttribute('data-workflow-action')) button.disabled = true;
    });
    document.addEventListener('htmx:wsAfterMessage', () => {
        let refresh = false;
        document.querySelectorAll('[data-video-job][data-video-state]').forEach(status => {
            const job = status.dataset.videoJob;
            const action = status.dataset.videoAction;
            const state = status.dataset.videoState;
            const oneShot = document.querySelector(
                '#textoviva-one-shot [data-workflow-action="textoviva_one_shot"]'
            );
            if (oneShot && ['complete', 'failed', 'cancelled'].includes(state)) {
                oneShot.disabled = false;
                oneShot.dataset.workflowBusy = 'false';
                if (action === 'textoviva_one_shot') {
                    if (sessionStorage.getItem('textoviva-one-shot-job') === job) {
                        sessionStorage.removeItem('textoviva-one-shot-job');
                    }
                    try {
                        const task = JSON.parse(oneShot.getAttribute('hx-vals'));
                        const nextJobId = crypto.randomUUID();
                        task.job_id = nextJobId;
                        oneShot.setAttribute('hx-vals', JSON.stringify(task));
                        status.id = `video-progress-${nextJobId}`;
                        status.removeAttribute('data-video-job');
                        status.removeAttribute('data-video-action');
                        status.removeAttribute('data-video-state');
                        status.replaceChildren();
                    } catch (error) {
                        console.error('Could not prepare the next One Shot job', error);
                    }
                }
            }
            if (status.closest('#video-generation-notice') &&
                ['complete', 'failed'].includes(status.dataset.videoState)) {
                const button = status.closest('#video-generation-notice').querySelector('wa-button');
                if (button && !button.hasAttribute('data-workflow-action')) button.disabled = false;
            }
            if (state !== 'complete') {
                // Six Shooter uses a fresh ID per run. Its progress may lag the encoder.
                if (!directorActions.has(action)) completedJobs.delete(job);
            } else if (!completedJobs.has(job) &&
                       ['textoviva_rerender', 'textoviva_one_shot', 'textoviva_six_shooter', 'textoviva_score'].includes(action)) {
                completedJobs.add(job);
                if (action === 'textoviva_one_shot') {
                    const pdfUrl = document.getElementById('chapter-pdf-scroll')?.dataset.pdfUrl;
                    if (pdfUrl) {
                        document.dispatchEvent(new CustomEvent('chapter-typeset-complete', {
                            detail: {pdf_url: pdfUrl},
                        }));
                    }
                }
                refresh = true;
            }
        });
        if (refresh) document.dispatchEvent(new Event('textoviva:render-complete'));
    });

    document.addEventListener('DOMContentLoaded', initializePlayers);
    document.addEventListener('htmx:afterSwap', initializePlayers);
    document.addEventListener('htmx:beforeCleanupElement', event => {
        if (!window.videojs) return;
        const player = videojs.getPlayer('chapter-video');
        if (!player || player.isDisposed()) return;
        const element = event.detail.elt;
        if (element === player.el() || element.contains(player.el())) player.dispose();
    });
})();
