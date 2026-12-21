// Times on the graph and in the envelope are relative to the trimmed recording.
(() => {
    let context, active;
    const clamp = (x, min, max) => Math.max(min, Math.min(max, x));
    const round = n => Math.round(n * 1000) / 1000;
    const seconds = n => round(n) + 's';
    const svgPlay = 'M6 3L17 10 6 17Z';
    const svgPause = 'M5 3H9V17H5ZM12 3H16V17H12Z';

    class SoundMixer extends HTMLElement {
        connectedCallback() {
            if (this.ready) {
                this.observer.observe(this.canvas);
                return;
            }
            this.ready = true;
            this.$ = selector => this.querySelector(selector);
            this.field = name => this.$('[name="' + name + '"]');
            this.value = name => Number(this.field(name).value);
            this.set = (name, value) => { this.field(name).value = round(value); };
            this.savedMix = this.mixSnapshot();
            this.canvas = this.$('canvas');
            this.position = 0;
            this.zoom = true;
            this.generation = 0;
            this.sources = [];
            this.buffers = new Map();
            this.$('[data-out]').value = this.length;
            this.addEventListener('click', e => this.clickControl(e.target.closest('button')));
            this.addEventListener('input', e => this.changeControl(e.target));
            this.addEventListener('pointerdown', e => this.drag(e));
            this.addEventListener('keydown', e => this.keys(e));
            const expand = this.$('[data-action="expand"]');
            expand.hidden = !this.showPopover;
            this.addEventListener('toggle', event => {
                if (event.target !== this) return;
                const open = event.newState === 'open';
                const label = open ? 'Back to panel' : 'Expand mixer';
                expand.setAttribute('aria-label', label);
                expand.title = label;
                if (!open) this.removeAttribute('popover');
            });
            this.observer = new ResizeObserver(() => this.draw());
            this.observer.observe(this.canvas);
            this.refresh();
        }
        disconnectedCallback() {
            this.pause();
            this.observer?.disconnect();
            this.buffers.clear();
        }
        mixSnapshot() {
            return JSON.stringify([this.field('cue').value,this.wait,
                ...['start','stop','volume','end_volume','hold','fade'].map(name => this.value(name))]);
        }
        get length() { return Math.max(0, round(this.value('stop') - this.value('start'))); }
        get wait() {
            const cue = this.field('cue').value;
            return {end:this.length, together:0, fade:this.value('hold'), custom:this.value('delay')}[cue];
        }
        get span() {
            const focus = Math.max(16, this.value('hold') + this.value('fade') + 2, this.wait + 1);
            return Math.max(.001, this.zoom ? Math.min(this.length, focus) : this.length);
        }
        get from() { return this.loop ? Number(this.$('[data-in]').value) : 0; }
        get until() { return this.loop ? Number(this.$('[data-out]').value) : this.length; }
        level(t) {
            const start = this.value('volume'), end = this.value('end_volume');
            const elapsed = t - this.value('hold'), fade = this.value('fade');
            const ratio = fade ? clamp(elapsed / fade, 0, 1) : Number(elapsed >= 0);
            return (start + (end - start) * ratio) / 100;
        }
        message(text = '') {
            const status = this.$('[data-message]');
            status.hidden = !text;
            status.textContent = text;
        }
        refresh() {
            const length = this.length, hold = this.value('hold'), fade = this.value('fade');
            this.querySelectorAll('.sm-level').forEach(row => {
                const knob = row.querySelector('.sm-knob'), level = Number(row.querySelector('input').value);
                knob.style.setProperty('--arc', level * 2.7 + 'deg');
                knob.setAttribute('aria-valuenow', level);
                knob.setAttribute('aria-valuetext', level + '%');
                row.querySelector('output').textContent = level + '%';
            });
            for (const range of this.querySelectorAll('[data-time]')) {
                const name = range.dataset.time;
                const max = name === 'hold' ? length - fade : name === 'fade' ? length - hold : length;
                this.field(name).max = Math.max(0, round(max));
                // Keep short fades easy to adjust even on long recordings.
                range.max = Math.min(Math.max(0, round(max)), Math.max(20, this.value(name)));
                range.value = this.value(name);
            }
            this.$('[data-unsaved]').hidden = this.mixSnapshot() === this.savedMix;
            const cue = this.field('cue').value;
            this.field('delay').disabled = cue !== 'custom';
            for (const input of this.querySelectorAll('.sm-loop input')) input.disabled = !this.loop;
            this.field('blocking').checked = cue === 'end';
            this.$('[data-custom]').hidden = cue !== 'custom';
            this.querySelectorAll('[data-cue]').forEach(b => b.setAttribute('aria-pressed', b.dataset.cue === cue));
            this.$('[data-delay]').textContent = this.wait ? '+' + seconds(this.wait) : 'Immediately';
            this.$('[data-length]').textContent = seconds(length);
            this.$('.sm-loop').hidden = !this.loop;
            for (const key of ['loop','voice']) this.$('[data-action="'+key+'"]').setAttribute('aria-pressed', !!this[key]);
            const zoom = this.$('[data-action="zoom"]');
            zoom.hidden = this.zoom && this.span >= length;
            zoom.textContent = this.zoom ? 'Full clip' : 'Focus fade';
            this.$('.sm-ruler').replaceChildren(...[0, .25, .5, .75, 1].map(f => {
                const label = document.createElement('span');
                label.textContent = seconds(this.span * f);
                return label;
            }));
            this.draw();
        }
        draw() {
            const canvas = this.canvas, w = canvas.clientWidth, h = canvas.clientHeight;
            if (!w || !h) return;
            const scale = window.devicePixelRatio || 1;
            if (canvas.width !== Math.round(w*scale) || canvas.height !== Math.round(h*scale)) {
                canvas.width = Math.round(w * scale); canvas.height = Math.round(h * scale);
            }
            const c = canvas.getContext('2d'), span = this.span;
            c.setTransform(scale,0,0,scale,0,0);
            c.clearRect(0,0,w,h);
            const x = t => 10 + t / span * (w-20), y = gain => h-28 - gain * (h-42);
            const line = (points, color, width=1) => {
                c.beginPath();
                for (const [px,py] of points) c.lineTo(px,py);
                c.strokeStyle = color; c.lineWidth = width; c.stroke();
            };
            for (const step of [0,.25,.5,.75,1]) {
                line([[x(span*step),9],[x(span*step),h-10]],'#242b38');
                line([[10,y(step)],[w-10,y(step)]],'#202733');
            }
            if (this.wave) {
                c.fillStyle = '#324454';
                const base = this.value('start');
                for (let i=0;i<w-20;i+=2) {
                    const peak = this.wave[Math.floor((base + span*i/(w-20))*50)] || 0;
                    c.fillRect(i+10, y(.5)-peak*(h-42)*.5, 1, peak*(h-42));
                }
            }
            const points = [this.value('hold'), this.value('hold')+this.value('fade')];
            this.handles = points.map((t,i) => [x(t),y(this.value(i?'end_volume':'volume')/100)]);
            const [a,b] = this.handles;
            const shape = [[10,a[1]],a,b,[w-10,b[1]]];
            line(shape,'#68e5c0',2.3);
            c.lineTo(w-10,y(0)); c.lineTo(10,y(0)); c.closePath();
            const fill = c.createLinearGradient(0,10,0,h-20);
            fill.addColorStop(0,'#63e6c047'); fill.addColorStop(1,'#63e6c007');
            c.fillStyle = fill; c.fill();
            if (this.loop) {
                c.fillStyle='#a4a8ff20'; c.fillRect(x(this.from),0,x(this.until)-x(this.from),h);
            }
            const marker = x(this.wait);
            c.setLineDash([3,3]); line([[marker,6],[marker,h-15]],'#ffc475'); c.setLineDash([]);
            line([[marker,h-13],[w-10,h-13]],'#ffc475',3);
            c.fillStyle='#ffc475';c.beginPath();c.moveTo(marker-5,h-18);c.lineTo(marker+5,h-18);c.lineTo(marker,h-9);c.fill();
            for (const [px,py] of this.handles) {
                c.beginPath(); c.arc(px,py,5,0,2*Math.PI); c.fillStyle='#10191a';c.fill();
                c.strokeStyle='#86ffdc'; c.lineWidth=2.5; c.stroke();
            }
            this.cursor();
        }
        cursor() {
            this.$('[data-clock]').textContent = this.position.toFixed(1)+'s';
            this.$('[data-live-level]').textContent = Math.round(this.level(this.position)*100)+'%';
            const graph = this.$('.sm-graph');
            graph.style.setProperty('--cursor', (10 + (this.canvas.clientWidth-20)*this.position/this.span)+'px');
            graph.classList.toggle('sm-seeking', this.position>0 && this.position<=this.span);
        }
        changeControl(input) {
            if (input.dataset.time) this.set(input.dataset.time, Number(input.value));
            if (input.matches('[data-in],[data-out]')) {
                if (this.playing || this.loading) this.play(this.from);
                this.draw(); return;
            }
            if (['start','stop'].includes(input.name)) {
                this.pause(); this.position = 0;
                this.$('[data-in]').value = 0; this.$('[data-out]').value = this.length;
            }
            this.adjust(input.name || input.dataset.time);
        }
        adjust(name) {
            this.refresh();
            if (this.playing) this.automate();
            if (this.voice && (this.playing || this.loading) &&
                (name === 'delay' || (name === 'hold' && this.field('cue').value === 'fade'))) {
                // Leave the effect playing while a timing handle is moving.
                clearTimeout(this.recue);
                this.recue = setTimeout(() => this.play(this.position), 100);
            }
        }
        clickControl(button) {
            if (!button) return;
            const {action,cue} = button.dataset;
            if (!action && !cue) return;
            if (action === 'play') {
                if (this.playing || this.loading) this.pause();
                else {
                    this.narration = null;
                    this.play(this.position);
                }
                return;
            }
            if (action === 'expand') {
                if (this.matches(':popover-open')) this.hidePopover();
                else {
                    this.popover = 'auto';
                    this.showPopover();
                }
                return;
            }
            if (action === 'rewind') {this.seek(this.from); return;}
            if (action === 'zoom') {this.zoom = !this.zoom; this.refresh(); return;}
            if (cue) {
                if (cue === 'custom') this.set('delay',this.wait);
                this.field('cue').value = cue;
            }
            if (action === 'preset' || action === 'reset') {
                const preset = action === 'preset';
                const hold = preset ? round(Math.min(3, this.length * .25)) : 0;
                this.set('volume',100); this.set('end_volume',preset?20:100);
                this.set('hold',hold); this.set('fade',preset?Math.min(10,this.length-hold):0);
                this.set('delay',0); this.field('cue').value = preset && !this.hasAttribute('data-word-anchored')?'fade':'together';
                this.zoom = true;
                this.$('[data-in]').value = 0; this.$('[data-out]').value = Math.min(this.length, this.span);
            }
            if (action === 'voice' || action === 'loop') this[action] = !this[action];
            this.refresh();
            if (this.playing || this.loading) this.play(this.position);
        }
        setLevel(name, next) {
            this.set(name,clamp(next,0,100));
            // A flat clip needs only one knob. Moving End starts a gentle ramp.
            if (!this.value('hold') && !this.value('fade')) {
                if (name === 'volume') this.set('end_volume', this.value(name));
                else if (this.value(name) !== this.value('volume')) this.set('fade',Math.min(10,this.length));
            }
        }
        keys(e) {
            const knob = e.target.closest('.sm-knob');
            if (!knob) return;
            const name = knob.parentElement.querySelector('input').name;
            const n = this.value(name);
            const next = {ArrowUp:n+1, ArrowRight:n+1, ArrowDown:n-1, ArrowLeft:n-1,
                          PageUp:n+10,PageDown:n-10,Home:0,End:100}[e.key];
            if (next === undefined) return;
            e.preventDefault();
            this.setLevel(name,next);
            this.adjust(name);
        }
        drag(e) {
            const knob = e.target.closest('.sm-knob'), graph = e.target === this.canvas;
            if ((!knob && !graph) || e.button !== 0) return;
            e.preventDefault();
            const target = knob || this.canvas;
            const rect = target.getBoundingClientRect(), span = this.span;
            const t = event => round(clamp((event.clientX-rect.left-10)/(rect.width-20)*span,0,this.length));
            let index = graph ? this.handles.findIndex(([x,y]) => Math.hypot(x+rect.left-e.clientX,y+rect.top-e.clientY)<13) : -1;
            const marker = graph && !this.hasAttribute('data-word-anchored') && Math.abs(e.clientY-rect.bottom+13)<10 &&
                Math.abs(e.clientX-rect.left-10-this.wait/span*(rect.width-20))<12;
            if (graph && !marker && index < 0) {this.seek(t(e));return;}
            if (graph && !this.value('fade') && this.value('volume') === this.value('end_volume')) index = 1;
            if (knob) knob.focus({preventScroll:true});
            const name = knob ? knob.parentElement.querySelector('input').name : index ? 'end_volume':'volume';
            const initial = this.value(name), finish = this.value('hold')+this.value('fade');
            target.setPointerCapture(e.pointerId);
            target.onpointermove = move => {
                if (marker) {
                    this.field('cue').value = 'custom';
                    this.set('delay',t(move));
                    this.adjust('delay');
                    return;
                }
                if (graph) {
                    const at = t(move);
                    if (index === 0) this.set('hold',Math.min(at,finish));
                    this.set('fade',Math.max(0,(index === 0 ? finish : at)-this.value('hold')));
                    this.set(name,Math.round(clamp((rect.bottom-move.clientY-28)/(rect.height-42)*100,0,100)));
                } else {
                    const diff = e.clientY-move.clientY + move.clientX-e.clientX;
                    this.setLevel(name,Math.round(initial + diff * (move.shiftKey ? .1 : .65)));
                }
                this.adjust(graph && index === 0 ? 'hold' : name);
            };
            target.onlostpointercapture = () => {target.onpointermove = null;};
        }
        async buffer(url) {
            if (!this.buffers.has(url)) {
                const load = async () => {
                    const response = await fetch(url);
                    if (!response.ok) throw new Error('Audio unavailable. Check the recording and narration files.');
                    return context.decodeAudioData(await response.arrayBuffer());
                };
                this.buffers.set(url, load().catch(error => {this.buffers.delete(url); throw error;}));
            }
            return this.buffers.get(url);
        }
        waveform(buffer) {
            if (this.wave) return;
            const samples = buffer.getChannelData(0);
            this.wave = new Float32Array(Math.ceil(buffer.duration*50));
            for (let i=0;i<samples.length;i+=8) {
                const bucket = Math.floor(i*50/buffer.sampleRate);
                this.wave[bucket] = Math.max(this.wave[bucket], Math.abs(samples[i]));
            }
            this.draw();
        }
        seek(time) {
            this.position = clamp(time,this.from,this.until);
            this.cursor();
            if (this.playing || this.loading) this.play(this.position);
        }
        pause() {
            clearTimeout(this.recue);
            ++this.generation;
            this.playing = this.loading = false;
            cancelAnimationFrame(this.frame);
            for (const node of this.sources) {node.stop();node.disconnect();}
            this.sources = [];
            this.gain?.disconnect(); this.gain = null;
            this.$('[data-action="play"] path').setAttribute('d',svgPlay);
            this.$('[data-action="play"]').setAttribute('aria-label','Play preview');
            if (active === this) active = null;
            if (this.$('[data-message]').textContent === 'Loading audio…') this.message();
        }
        automate() {
            if (!this.gain) return;
            const param = this.gain.gain;
            const now = Math.max(context.currentTime,this.origin+this.startedAt);
            const pos = now-this.origin;
            const hold = this.value('hold'), fade = this.value('fade');
            param.cancelScheduledValues(now);
            param.setValueAtTime(this.level(pos),now);
            if (pos < hold) param.setValueAtTime(this.value('volume')/100,this.origin+hold);
            if (pos < hold+fade) {
                const at = this.origin + hold+fade, end = this.value('end_volume')/100;
                if (fade) param.linearRampToValueAtTime(end,at);
                else param.setValueAtTime(end,at);
            }
        }
        schedule(buffer, destination, time, offset, length) {
            if (length <= 0 || offset >= buffer.duration) return;
            const node = context.createBufferSource();
            node.buffer = buffer;
            node.connect(destination);
            node.start(time,offset,length);
            this.sources.push(node);
        }
        async play(at) {
            if (active && active !== this) active.pause();
            this.pause();
            if (!this.length || !this.closest('form').checkValidity()) {
                this.message('Check the trim and timing values. Hold and fade must fit the clip.'); return;
            }
            if (!(0 <= this.from && this.from < this.until && this.until <= this.length)) {
                this.message('Choose a loop inside the trimmed clip, with the end after the start.'); return;
            }
            active = this;
            const generation = this.generation;
            this.loading = true;
            this.$('[data-action="play"] path').setAttribute('d',svgPause);
            this.$('[data-action="play"]').setAttribute('aria-label','Pause preview');
            this.message('Loading audio…');
            try {
                context ||= new AudioContext();
                await context.resume();
                const buffer = await this.buffer(this.$('audio').src);
                if (generation !== this.generation) return;
                this.waveform(buffer);
                let voices = [], note = '', stop = this.until;
                if (this.voice) {
                    if (!this.narration) {
                        const response = await fetch(this.dataset.narration,{cache:'no-store'});
                        if (!response.ok) throw new Error('Could not load narration. Try the effect alone.');
                        const data = await response.json();
                        if (generation !== this.generation) return;
                        this.narration = data;
                    }
                    const {clips,remaining,fps} = this.narration;
                    const delay = Math.round(this.wait * fps)/fps;
                    stop = Math.min(stop,delay+remaining);
                    if (stop <= this.from) throw new Error('This section is beyond the chapter end. Try the effect alone.');
                    if (stop < this.until) note = 'Chapter ends at ' + seconds(stop) + '.';
                    const upcoming = clips.filter(c => c.offset+delay < stop && c.offset+delay+c.duration > this.from);
                    if (!upcoming.length) note = 'No narration in this section.';
                    for (let i=0; i<upcoming.length; i+=4) {
                        if (generation !== this.generation) return;
                        const batch = await Promise.all(upcoming.slice(i,i+4).map(async clip => {
                            if (!clip.url) throw new Error('Narration is missing. Try the effect alone.');
                            return {...clip, time:clip.offset+delay, buffer:await this.buffer(clip.url)};
                        }));
                        voices.push(...batch);
                    }
                }
                if (generation !== this.generation) return;
                this.message(note);
                const start = at >= stop || at < this.from ? this.from : at;
                this.startedAt = start;
                const when = context.currentTime+.035;
                this.origin = when-start;
                this.gain = context.createGain();
                this.gain.connect(context.destination);
                this.automate();
                this.schedule(buffer,this.gain,when,this.value('start')+start,stop-start);
                for (const clip of voices) {
                    const offset = Math.max(0,start-clip.time);
                    const first = Math.max(start,clip.time);
                    this.schedule(clip.buffer,context.destination,this.origin+first,offset,
                                  Math.min(clip.duration-offset,stop-first));
                }
                this.loading = false; this.playing = true;
                const tick = () => {
                    if (generation !== this.generation) return;
                    this.position = clamp(context.currentTime-this.origin,start,stop);
                    if (this.position > this.span && this.zoom) {this.zoom=false;this.refresh();}
                    this.cursor();
                    if (this.position < stop) this.frame = requestAnimationFrame(tick);
                    else if (this.loop) this.play(this.from);
                    else {this.pause();this.position=this.from;this.cursor();}
                };
                tick();
            } catch (error) {
                if (generation !== this.generation) return;
                this.pause();this.message(error.message || 'Could not play this recording.');
            }
        }
    }
    customElements.define('sound-mixer',SoundMixer);
})();
