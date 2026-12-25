// StoryBuilder build page: the editor dialog, unsaved answers, and live updates.
(() => {
  const page = document.getElementById('story-builder');
  if (!page) return;
  const dialog = document.getElementById('story-editor');
  const editor = document.getElementById('story-editor-body');
  const offline = document.getElementById('story-offline');
  let unsavedAnswer = false;

  // An answer being written is never replaced by a change that arrives from elsewhere.
  page.addEventListener('input', event => {
    if (event.target.closest('#story-question')) unsavedAnswer = true;
  });
  const protectedPart = id => id === 'story-question' && unsavedAnswer;

  document.body.addEventListener('htmx:oobBeforeSwap', event => {
    if (protectedPart(event.detail.target.id)) event.detail.shouldSwap = false;
  });
  document.body.addEventListener('htmx:beforeSwap', event => {
    if (event.detail.target.id === 'story-question') unsavedAnswer = false;
  });
  document.body.addEventListener('htmx:afterSwap', event => {
    if (event.detail.target !== editor) return;
    const form = editor.querySelector('form');
    if (!form) return;
    dialog.label = form.dataset.title;
    dialog.open = true;
  });
  document.body.addEventListener('story-editor-close', () => { dialog.open = false; });
  for (const name of ['htmx:responseError', 'htmx:sendError']) {
    document.body.addEventListener(name, () => {
      offline.textContent = 'That didn’t save. Your text is still here; try again.';
      offline.hidden = false;
    });
  }

  // A bar in the episode comparison opens that episode at its plot beats.
  page.addEventListener('click', event => {
    const link = event.target.closest('[data-story-show]');
    if (!link) return;
    event.preventDefault();
    const episode = document.getElementById(`story-episode-${link.dataset.storyShow}`);
    const show = () => {
      const plot = document.getElementById(`story-plot-${link.dataset.storyShow}`);
      plot.querySelector('h3').focus({preventScroll: true});
      plot.scrollIntoView({block: 'start'});
    };
    if (episode.open) { show(); return; }
    const opened = shown => {  // Its height is only known once it has finished opening.
      if (shown.target !== episode) return;
      episode.removeEventListener('wa-after-show', opened);
      show();
    };
    episode.addEventListener('wa-after-show', opened);
    episode.open = true;
  });

  function apply(items) {
    for (const item of items) {
      const current = document.getElementById(item.id);
      if (!current || current.dataset.version === item.version || protectedPart(item.id)) continue;
      const focused = current.contains(document.activeElement) ? document.activeElement.id : '';
      current.outerHTML = item.html;
      const next = document.getElementById(item.id);
      htmx.process(next);
      if (focused) document.getElementById(focused)?.focus();
    }
  }

  // The live service was started before this kind of story existed.
  function tooOld() {
    offline.textContent = 'Live updates for this template start once the websocket service is restarted. Reload the page to see changes.';
    offline.hidden = false;
  }

  let delay = 1000;
  function connect() {
    const socket = new WebSocket(page.dataset.socket);
    let received = false;
    socket.addEventListener('message', event => {
      const message = JSON.parse(event.data);
      if (message.type === 'gone') { window.location.href = '/story-builder/'; return; }
      received = true;
      if ((message.version ?? 1) < Number(page.dataset.live)) { tooOld(); return; }
      delay = 1000;
      offline.hidden = true;
      apply(message.items);
    });
    socket.addEventListener('close', () => {
      if (!received) {
        if (Number(page.dataset.live) > 1) tooOld();
        offline.hidden = false;
      }
      setTimeout(connect, delay);
      delay = Math.min(delay * 2, 60000);
    });
  }
  connect();
})();
