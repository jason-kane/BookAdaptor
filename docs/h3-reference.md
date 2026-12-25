# MiniMax H3 Reference animation

Choose **MiniMax H3 Reference** under **Book → Meta → Video engine** to use it
for shots without an explicit animation workflow. Each book saves its own selection;
books without a selection retain the application default. Existing animations are
kept until regeneration is requested. Theater rough/final films also use the saved
book selection; without one, they retain their Turbo presets.

Alternatively, choose **MiniMax H3 Reference** in a shot’s animation workflow selector, then use
**Regenerate Description** to create its full Ref2VA prompt. Existing concise
prompts are rewritten automatically when rendering with this workflow. The
workflow is registered as `i2v.h3ref` so it works with the existing animation
selector and render queue; its generation node is reference-to-video.

In **Book → Characters → Design**, the wand beside **Description** reviews the book in bounded
source windows, including passages without an exact name match. It saves a factual
appearance description, verifiable quotations under **Book evidence**, and a
separate **Proposed visual design** for the adaptation. Context such as family
roles can inform the proposal without becoming a claimed physical fact. The UI
lists unspecified traits chosen for the design. Existing design edits are kept.

Use the wand beside **Proposed visual design** to generate a new proposal from the
current description and story setting. Review or edit the proposal, then enable **Use this design for reference images**
to use it alongside the appearance description. Single-character generation,
ComfyUI export, and **Generate Missing Character References** respect this setting.
A design is never copied into the factual description. With no attributable source
evidence, add aliases or enter a design manually rather than inventing a source claim.

**Generate Missing Character References** fills missing descriptions and draws
missing images using the local Krea 2 Turbo workflow. Existing descriptions and
images are kept. If no factual appearance or enabled design is available, it
reports the character for review instead of drawing an invented identity.
**Is Visible** defaults to whether the character has visual appearances in the
displayed scope; an explicit checkbox choice overrides that default. The book bulk
action uses book-wide visibility. The queued job pushes progress over a WebSocket
above the tabs and refreshes the cards when it finishes. Shared book references
are available to later chapters; chapter-specific reference images take precedence.

**Narrator is a character** is a book-level setting, off by default. Enable it
when the narrator has a physical identity in the story. An enabled narrator has
appearance, alias, visibility, and reference-image controls and can be selected
for scenes. Its visibility still follows visual appearances unless explicitly
overridden. With the setting off, narration remains voice-only, the narrator is
excluded from new scene/reference selections and bulk image generation, and
existing narrator assets and voice settings are retained. H3 prompt generation
distinguishes an on-screen narrator character from off-screen narration.

Krea's drawing prompt requests one complete character in a natural neutral pose,
readable face and silhouette, clear clothing and identifying details, soft even
lighting, a simple background, and no text, collage, or multiple views. Animal
and creature references retain their natural anatomy. The prompt is passed
directly to Krea, without an additional creative prompt-expansion step.

The selected illustration is `<Picture 1>`. Selected scene characters and props
follow in their saved order, with aliases deduplicated. Their existing reference
images must already exist. The illustration plus character/prop images may total
at most nine. Images are staged as RGB PNGs without cropping their content.

The phrases covered by the image slot become one `<Audio 1>` reference. Existing
speech WAVs are resampled to a common PCM format and concatenated with the
timeline's pauses. Non-speech timeline entries retain their duration as silence
in this speech reference. Missing speech produces an actionable error; opening a
workflow never generates replacement audio. Speech is never shortened. Silent
slots omit the audio input. Generation uses 24 FPS and rounds up to H3's 17k+5
frame grid, with 124 frames as the minimum. The native node's 3600-frame input
limit is enforced after rounding; longer slots must be split. The model's
trained range is approximately 5-15 seconds; longer generations are untested.

Prompt generation uses actual scene-image vision evidence, current story and
plot context, exact spoken text and speaker timing, and the same ordered asset
manifest used for export. The result has six sections:
`subject_definitions`, `summary`, `retention_analysis`, `detailed_description`,
`overall_soundscape`, and `non_diegetic_music`. It uses the local tokenizer's
`<Picture N>` and `<Audio N>` labels. Export validates these bindings and keeps
the six-section prompt intact instead of appending ordinary i2v direction or
expanding square brackets. Narration remains off-screen; character dialogue uses
the appropriate subject and stable speaker ID. No score is requested by default.

The template runs **locally**, using `MiniMaxH3ReferenceToVideo`, both VAEs for
latent reference conditioning, the Qwen3-VL text encoder, and the Ref2VA diffusion
checkpoint. It uses 20-step sampling with video/audio sigma shifts of 12/3 and
native video plus audio decoding. Reference sizing is `match` to bound the
reference token cost. Its generation dimensions follow the existing animation
quality pixel budgets, aligned to 32 pixels. The original FL2VA Turbo LoRA is
not applied to the Ref2VA checkpoint.

Required model files:

- `diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors`
- `text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`
- `vae/minimax_h3_video_vae_fp16.safetensors`
- `vae/minimax_h3_audio_vae_fp32.safetensors`

Prompt instructions request preservation of speech and timing; exact audio
reproduction by the model is not guaranteed. The final chapter renderer
continues to use its original speech/audio timeline.

The bundled guides in `src/artifact_editor/images/h3_guides` come from
[MiniMax-AI/MiniMax-H3's h3-prompt-writing skill](https://github.com/MiniMax-AI/MiniMax-H3/tree/199b7d0e1fd95e7b3eafa8c15eca692534142427/.agents/skills/h3-prompt-writing)
(snapshot 199b7d0e1fd95e7b3eafa8c15eca692534142427). They are bundled so running
containers do not depend on a developer's Codex skill directory. Local reference
input names and label rules were checked against the running
ComfyUI schema and `comfy_extras/nodes_minimax_h3.py`. The similarly named
`MinimaxHailuo03ReferenceNode` is a separate partner API node and is not used.

## Standard and Turbo prompt generation

**MiniMax H3** and **MiniMax H3 Turbo** use the bundled official base guide's
I2VA format: an explicit `<Picture 1>` first-frame alignment instruction,
followed by `integrated_multimodal_description`, `overall_soundscape`, and
`non_diegetic_music`. Workflow selector IDs, legacy template filenames, and the
book's inherited video engine all select the same prompt builder. These installed
workflows supply a first frame only; they do not supply reference speech or a
last-frame target.

Regenerated descriptions preserve cast continuity, perform one supported action,
and hold the outcome. Narration stays off-screen and the original speech remains
in the chapter audio timeline; no dialogue or score is invented. Generated output
is validated and may be corrected up to twice before an actionable error is
reported. A failed rewrite does not replace the saved description. Structured H3
prompts pass through export without appended plot context or legacy character and
segment substitutions. Existing descriptions remain available until regenerated.
The Reference workflow retains its separate six-section Ref2VA contract.
