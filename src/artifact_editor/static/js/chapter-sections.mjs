// Timeline operations may flush user edits, but must not rewrite unchanged Text.
export function createSectionSaver({getPayload, request}) {
    let revision = null;
    let savedPayload = null;
    let pending = Promise.resolve();
    return {
        get revision() {
            return revision;
        },
        initialize(payload, sourceRevision) {
            if (!sourceRevision) throw new Error('Reload the chapter to safely save Text sections.');
            revision = sourceRevision;
            savedPayload = JSON.stringify(payload);
        },
        save() {
            // Serialize saves so an older response cannot overwrite newer edits
            // or leave a later request using an obsolete revision.
            pending = pending.catch(() => {}).then(async () => {
                if (!revision) throw new Error('Wait for Text sections to finish loading before saving.');
                const payload = JSON.stringify(getPayload());
                if (payload === savedPayload) return false;
                const response = await request(payload, revision);
                if (!response.ok) {
                    throw new Error((await response.text()) || `Could not save Text sections (${response.status}).`);
                }
                const updatedRevision = response.headers.get('ETag');
                if (!updatedRevision) throw new Error('Reload the chapter to safely save Text sections.');
                revision = updatedRevision;
                savedPayload = payload;
                return true;
            });
            return pending;
        }
    };
}
