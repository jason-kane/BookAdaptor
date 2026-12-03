
// https://github.com/bigskysoftware/htmx/issues/3622#issuecomment-3781315963
const elementsToFix = ["wa-select", "wa-input", "wa-radio", "wa-radio-group", "wa-button", "wa-checkbox"];

for (const element of elementsToFix) {
    customElements.whenDefined(element).then(ctor => {
        const original = ctor.prototype.focus;
        ctor.prototype.focus = function (options) {
            if (this.hasUpdated) {
                original.call(this, options);
            } else {
                this.updateComplete.then(() => original.call(this, options));
            }
        };
    });
}

function beforeMicrophoneRequest(obj, event) {
    // we are now listening, make that abundantly clear
    obj.classList.remove("idle");
    obj.classList.add("active");

    const icon = obj.querySelector("wa-icon");
    if (icon) {
        icon.classList.remove("idle");

        icon.classList.add("active");
        icon.setAttribute("src", "/static/fontawesome7/svgs/solid/microphone.svg");
    }
}

function afterMicrophoneRequest(obj, event) {
    obj.classList.remove("active");
    obj.classList.add("idle");

    const icon = obj.querySelector("wa-icon");
    if (icon) {
        icon.classList.remove("active");
        icon.classList.add("idle");
        icon.setAttribute("src", "/static/fontawesome7/svgs/solid/microphone-slash.svg");
    }
    htmx.process(obj);
}


async function localSoundSelector() {
    const fileHandle = await self.showOpenFilePicker({
        startIn: "music",
    });
}
