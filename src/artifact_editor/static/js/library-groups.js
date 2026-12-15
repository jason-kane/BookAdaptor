(() => {
  const root = document.getElementById('library-page');
  const toggle = document.getElementById('show-unprocessed-books');
  const location = document.getElementById('library-location');
  if (!root || !toggle) return;
  const updateVisibility = () => {
    for (const series of root.querySelectorAll('.library-series')) {
      let visible = false;
      for (const book of series.querySelectorAll('.library-book')) {
        book.hidden = (!toggle.checked && book.dataset.processed !== 'true') ||
          (location && location.value !== 'all' && book.dataset.location !== location.value);
        visible = visible || !book.hidden;
      }
      series.querySelector('.library-series-empty').hidden = visible;
    }
    const authors = Array.from(root.querySelectorAll('.library-author'));
    const showEmptyAuthors = toggle.checked && (!location || ['all', 'active'].includes(location.value));
    for (const author of authors) {
      const books = Array.from(author.querySelectorAll('.library-book'));
      author.hidden = books.length ? !books.some(book => !book.hidden) : !showEmptyAuthors;
    }
    for (const section of root.querySelectorAll('.library-location-section')) {
      section.hidden = !Array.from(section.querySelectorAll('.library-author')).some(author => !author.hidden);
    }
    const empty = document.getElementById('library-filter-empty');
    if (empty) empty.hidden = authors.some(author => !author.hidden);
  };
  toggle.addEventListener('change', updateVisibility);
  location?.addEventListener('change', updateVisibility);
  updateVisibility();
})();
