// New story page: show the sizes of the chosen template only.
(() => {
  const choice = document.getElementById('story-template');
  const show = () => {
    for (const sizes of document.querySelectorAll('[data-sizes]')) {
      sizes.hidden = sizes.disabled = sizes.dataset.sizes !== choice.value;
    }
  };
  choice.addEventListener('change', show);
})();
