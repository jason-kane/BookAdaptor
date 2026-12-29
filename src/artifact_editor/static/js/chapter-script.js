// The Script tab of a chapter made from a script. story-builder.js runs the editor; this ties it to the rest of the page.
(() => {
  const page = document.getElementById('story-builder');
  if (!page) return;
  const letters = text => text.replace(/\s+/g, '');

  // A saved edit can change the book as well. The hidden text sections are what import and Score send, so they follow it.
  document.body.addEventListener('story-book-changed', () => {
    window.loadChapterSections?.();
    document.dispatchEvent(new Event('chapter:timeline-update'));
  });

  // Find the line a phrase was made from. A long line becomes several phrases, and some lines are said twice, so
  // the phrase's place in the chapter's words decides, and its words confirm it.
  window.showScriptLine = (ranges, phrase) => {
    const lines = [...page.querySelectorAll('[data-said]')], wanted = letters(phrase);
    const holds = line => letters(line.textContent).includes(wanted);
    const range = ranges[0];
    const section = range && window.getChapterSectionsPayload()[range.section];
    let found;
    if (section) {
      let left = letters(Array.from(section.ops.map(op => op.insert).join('')).slice(0, range.start).join('')).length;
      found = lines.find(line => (left -= letters(line.textContent).length) < 0);
    }
    if (!found || !holds(found)) found = lines.find(holds);
    if (!found) throw new Error('The script has changed since this phrase was made from it.');
    const row = found.closest('.story-line'), viewport = document.getElementById('chapter-text-scroll');
    row.focus({preventScroll: true});
    viewport.scrollTo({behavior: 'smooth',
      top: viewport.scrollTop + row.getBoundingClientRect().top - viewport.getBoundingClientRect().top - viewport.clientHeight / 3});
  };
})();
