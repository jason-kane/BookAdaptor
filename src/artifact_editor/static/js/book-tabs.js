/* Keep the book section and character in shareable, reloadable URLs. */
(async () => {
    const group = document.getElementById('book-tabs');
    if (!group) return;

    await customElements.whenDefined('wa-tab-group');
    await group.updateComplete;
    const tabs = [...group.querySelectorAll(':scope > wa-tab')];
    const findTab = value => tabs.find(tab => !tab.disabled && !tab.hasAttribute('disabled') &&
        [tab.panel, tab.textContent.trim()].some(name => name.toLowerCase() === value.toLowerCase()));

    function recordSelection(key, value) {
        const url = new URL(window.location.href);
        const hash = new URLSearchParams(url.hash.slice(1));
        if (value) hash.set(key, value);
        else hash.delete(key);
        url.hash = hash.toString();
        window.history.replaceState(window.history.state, '', url);
    }

    const initializedCharacters = new WeakSet();
    async function restoreCharacter(characterGroup) {
        await characterGroup.updateComplete;
        const tag = new URLSearchParams(window.location.hash.slice(1)).get('character');
        const tab = [...characterGroup.querySelectorAll(':scope > wa-tab[data-character-tag]')]
            .find(tab => tab.dataset.characterTag === tag);
        if (tab) characterGroup.active = tab.panel;
        await characterGroup.updateComplete;
    }

    async function initializeCharacters() {
        const characterGroup = document.querySelector('#book-characters-panel [data-book-character-tabs]');
        if (!characterGroup || initializedCharacters.has(characterGroup)) return;
        initializedCharacters.add(characterGroup);
        await restoreCharacter(characterGroup);
        if (!characterGroup.isConnected) return;
        characterGroup.addEventListener('wa-tab-show', event => {
            if (event.target.closest('wa-tab-group') !== characterGroup) return;
            const tab = [...characterGroup.querySelectorAll(':scope > wa-tab')]
                .find(tab => tab.panel === characterGroup.active);
            if (tab) recordSelection('character', tab.dataset.characterTag);
        });
    }

    function loadCharacters() {
        if (group.active !== 'characters') return;
        // This panel scans the entire book. Only request it when selected.
        document.getElementById('book-characters-loader')?.dispatchEvent(new Event('book-characters:load'));
    }

    function restoreTab() {
        const value = new URLSearchParams(window.location.hash.slice(1)).get('tab');
        const tab = findTab(value || 'chapters');
        if (tab) group.active = tab.panel;
        loadCharacters();
    }

    restoreTab();
    await group.updateComplete;
    group.addEventListener('wa-tab-show', event => {
        // Character tabs bubble through this group but do not change the book section.
        if (event.target.closest('wa-tab-group') !== group) return;
        loadCharacters();
        const tab = findTab(group.active);
        if (!tab) return;
        recordSelection('tab', tab.textContent.trim());
    });
    document.addEventListener('htmx:load', initializeCharacters);
    await initializeCharacters();
    window.addEventListener('hashchange', () => {
        restoreTab();
        const characterGroup = document.querySelector('#book-characters-panel [data-book-character-tabs]');
        if (characterGroup) restoreCharacter(characterGroup);
    });
})();
