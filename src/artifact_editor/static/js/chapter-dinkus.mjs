// Persist ornaments as empty formatted lines so all source coordinates stay
// compatible with existing chapter sections. In Quill they are atomic embeds.
export const dinkusStyles = ['dinkus', 'fleuron', 'simplefleuron', 'asterism', 'tightasterism', 'trueasterism', 'closing'];

export function editorDinkuses(ops) {
    return ops.flatMap(op => op.attributes?.dinkus
        ? Array.from(op.insert, () => ({insert: {dinkus: op.attributes.dinkus}}))
        : [op]);
}

export function storedDinkuses(ops) {
    return ops.map(op => typeof op.insert === 'object' && op.insert.dinkus
        ? {insert: '\n', attributes: {dinkus: op.insert.dinkus}}
        : op);
}

export function registerDinkus(Quill) {
    const BlockEmbed = Quill.import('blots/block/embed');
    class Dinkus extends BlockEmbed {
        static blotName = 'dinkus';
        static tagName = 'div';
        static className = 'ql-dinkus';
        static create(style) {
            const node = super.create();
            style = dinkusStyles.includes(style) ? style : 'dinkus';
            node.dataset.dinkus = style;
            node.setAttribute('contenteditable', 'false');
            node.setAttribute('role', 'separator');
            node.setAttribute('aria-label', `${style} dinkus`);
            const image = document.createElement('img');
            image.src = `/static/images/dinkus_${style}.svg`;
            image.alt = `${style} dinkus`;
            node.appendChild(image);
            return node;
        }
        static value(node) { return node.dataset.dinkus; }
    }
    Quill.register(Dinkus, true);
}

export function insertDinkus(editor, style) {
    if (!dinkusStyles.includes(style)) throw new Error('Choose a supported dinkus style.');
    const range = editor.getSelection(true) || {index: editor.getLength() - 1, length: 0};
    editor.history.cutoff();
    // One Delta makes insertion (including a split in the middle of a line)
    // a single undo operation and retains all selected text.
    const Delta = editor.constructor.import('delta');
    const prefix = range.index > 0 && editor.getText(range.index - 1, 1) !== '\n' ? '\n' : '';
    let delta = new Delta().retain(range.index);
    if (prefix) delta = delta.insert(prefix);
    delta = delta.insert({dinkus: style});
    editor.updateContents(delta, 'user');
    editor.setSelection(range.index + prefix.length + 1, 0, 'silent');
    editor.history.cutoff();
    editor.focus();
}
