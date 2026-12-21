# Local LoRA creation

Book metadata includes a **T2I engine** selector and a **Z-Image Turbo LoRAs**
multi-select. These defaults apply when new images are created or generated
without an explicit workflow or LoRA selection. An image's saved workflow and
LoRA selection take precedence. LoRAs in this catalog are trained for Z-Image
Turbo and are applied only to Z-Image Turbo workflows.

The book's **+ Add LoRA** button opens four steps:

1. Name, concept, and trigger word.
2. Images discovered recursively in the book’s `source` directory (including
   `images` and `cropped`). All are selected initially; exclude unwanted examples
   before continuing. Selected images are copied, decoded, oriented, converted to
   RGB, and resized to fit within 2048 × 2048 pixels. Originals are unchanged.
3. Automatic captions from the existing local Qwen3.5 vision service, with
   progress and optional edits. Matching `.txt` files are saved beside the
   normalized images. Partial successes survive retries; completed captions are
   not regenerated. Each image has a book-character multi-select. Selected
   character names are stored as `[NAME]` tokens in its training caption,
   separately from the editable descriptive text. Captioning runs through the existing GPU queue and its
   Llama provider handoff. The video worker must load the updated dispatcher.
   Caption and character edits autosave as you work, with a per-image save
   indicator. Reopening Captions centers the most recently edited image.
   At Captions, **Remove image** excludes a training copy while preserving edits
   to other captions. It also works during automatic captioning. Removed copies
   are kept outside the training dataset; book source files remain unchanged.
   Keep at least one image.
4. Review and train with Ostris AI Toolkit using the local NVIDIA GPU.

The GPU queue has three manually selected modes: ComfyUI, Llama, and Training.
Selecting Training stops ComfyUI and Llama, then waits for their CUDA processes
to release GPU memory before marking Training active. The **Train LoRA** and
**Retry training** buttons also request Training mode. The dedicated AI Toolkit
worker starts queued LoRA jobs only in Training mode. ComfyUI and Llama jobs
remain queued until you manually select one of those modes again. Training mode
cannot be left while a LoRA job is actively training.

Drafts, datasets, job configuration, logs, and training output are stored under
`active/<author>/<book>/lora_training/<draft UUID>/`. Keep that directory to
resume or troubleshoot a job. The wizard URL identifies its book-scoped draft.
Training submissions are idempotent; editing is locked while queued or running.

## Trainer service

```sh
docker compose --profile training build lora_trainer
docker compose logs -f lora_trainer
```

The image installs AI Toolkit in its own Python environment, separate from the
application. Set `AI_TOOLKIT_REF` to a tested upstream commit or tag before building
to pin the trainer version; the default is upstream `main`.
The trainer also installs Flask, Flask-Caching, and filelock because completed
adapter registration imports the shared style catalog. After changing trainer
dependencies, rebuild the image and recreate the stopped service with
`docker compose --profile training create lora_trainer`.

The worker processes jobs serially and waits while `nvidia-smi` reports other
GPU compute processes. Selecting Training stops ComfyUI and Llama and releases
their GPU memory. Select ComfyUI or Llama manually after the LoRA run finishes.
The trainer stays stopped by default, including after Docker restarts. Submitting
or retrying training calls Home to start it; after the queue finishes (success
or failure), the worker calls Home to stop it. Home rechecks all persisted drafts
before stopping, so another queued job keeps the worker running. Selecting
Training mode alone does not start the trainer. Build the image before first use.

First training downloads the Z-Image Turbo base model and its training adapter;
the Hugging Face cache persists in the `ai_toolkit_cache` Docker volume. No
reference images are submitted to a hosted trainer. Model downloads require
network access. Training uses `cuda:0`, batch size 1, rank 32, 3,000 steps,
quantization, gradient checkpointing, and 512/768/1024 resolution buckets.
Configuration is saved as `training.json` for inspection. The 12 GB GPU
configuration caches text embeddings, offloads transformer and text encoder
layers to CPU, uses 512/768 pixel buckets, and skips generated samples during
training to lower peak VRAM use. Text embeddings are cached one caption at a
time to keep the Qwen encoder's cache pass within GPU memory.

The worker records queued, waiting for GPU, training, complete, and failed
states. The review page refreshes while a job is active and links to the last
64 KiB of its log. A failed job can be retried. Jobs interrupted by a worker
restart become failed rather than remaining falsely marked as running; Retries reuse the existing output directory; checkpoint recovery follows AI Toolkit’s behavior. If the final named adapter already exists, a retry completes registration without starting training or requiring a free GPU. This recovers failures after training, such as catalog or character registration errors.

On success the final named adapter is copied to `active/loras`, its metadata
records the trigger and draft, the database catalog is refreshed, and the book's
default selection includes the new LoRA. Intermediate checkpoints are not
registered as completed LoRAs.

References: [AI Toolkit CLI](https://github.com/ostris/ai-toolkit),
[Z-Image Turbo training configuration](https://ostris.com/docs/ai-toolkit/models/zimage-turbo).

## Character identity with Krea 2

Each character card links to **Character images and Krea 2 LoRA**. Generate an
initial reference on the card, then choose an identity image on this page.
Choosing a reference updates that character's shared reference and existing
chapter references throughout the book. Generated character references are
also preserved as candidates in `source/character_training/<character hash>/`.

**LoRA Size** saves a target of 5–50 images (in steps of five) for this character
across chapters. Selecting a size fills missing grid slots automatically. The
worker checks the current target between images, repeated requests share one
job, and completed images appear without losing review selections. Deleting a
candidate uses `DELETE` and fills its empty slot automatically. Reducing the size
keeps extra candidates saved for later reuse. Interrupted jobs without a queue
entry or worker owner recover automatically; failed model jobs require a retry.

For a separate face reference, select a candidate with open eyes and click
**Use for training views only**. The app saves a copy outside the review grid
for future batches. Removing the candidate leaves that portrait in place.
**Use main reference for future batches** resets it. Neither action changes
the Characters tab or an ongoing batch. For centered full-body references on
a simple background, the worker crops the face to avoid repeating the pose
and held objects. Check the portrait preview after choosing a candidate.

Each batch shuffles 15 poses. Every three draws include a close-up, a mid shot
and a full-body view. Each group of five asks for three views at the reference
age, one younger and one older. Prompts ask for open eyes and mix everyday
poses with dancing, stage costumes and, for adult women, beachwear. Review
the results for identity drift and discard poor matches before training.
When the portrait sent to Krea is black and white, including RGB scans with
a faint paper tint, new views cycle through black and white, light tint,
muted color, natural color and vivid color. The color prompts name contrasting
background and clothing hues up front, and the worker adjusts saturation on
the training copies. Filling
missing slots starts from the number of saved candidates. Removing a candidate
during a fill leaves both the pose and color sequences moving forward. Existing images
and the chosen reference stay unchanged.

Select 5–50 reviewed images for a
character, then choose **Caption selected images and prepare training**. Standard
book/style LoRAs still require 30–50 images. Captions remain editable before
**Train LoRA** submits training.

Successful character LoRA training automatically queues separate **MiniMax
reference sheets** with that exact adapter. Four independently rendered full-body views
use consistent clothing, neutral lighting and a clean background: front, back,
left profile and right profile. Enlarged face, profile/hair and outfit/marking
crops from those same views form the lower row, preserving exact consistency.
The app assembles a full sheet plus a portrait-focused sheet and links them from
the character's Images and LoRA page; the main sheet also appears as a character
card link. These assets do not replace the single-image identity reference or
enter its training candidates. Completed panels survive failures for retry, and
sheet failures do not invalidate a trained adapter. Use the sheet to define one
reusable subject in MiniMax Ref2VA, citing its image provenance rather than
interpreting the panels as multiple individuals.

Character adapters train against `krea/Krea-2-Raw` (`arch: krea2`) and are used by
Krea 2 Turbo. The configuration uses rank 32, cached text embeddings, layer
offloading, 768-pixel crops, linear flowmatch timesteps and learning rate 0.0001.
The model repository requires accepted Hugging Face license access and a token
available to AI Toolkit if its files are not already cached. See the
[AI Toolkit Krea 2 reference](https://ostris.com/docs/ai-toolkit/models/krea2).

A completed adapter is attached to its book-owned character, with model, book,
character, trigger and training-draft metadata. It is never added to book or
style defaults. The character page can select an earlier completed adapter or
turn adapter use off. Retraining selects the newly completed adapter.

Choose **Krea 2 Character References** in an image's **Choose Workflow** selector
to build a new scene using the trained character adapters. The template exposes
`CHARACTER_REFERENCES` as a JSON list of canonical tags, names, descriptions,
adapter filenames, weights and trigger words. This list feeds the source prompt
builder; the model loaders and final identity triggers are inserted by the shared
character adapter code. These references use trained LoRAs rather than image
attachments. Named string primitives can receive list/object environment values,
serialized as JSON, so additional structured template inputs need no new node type.
The template opts in with `extra.bookadaptor.character_references: true`.
Its `character_lora_strength_scale` is `0.6`, multiplying each saved adapter
weight for this workflow only. Full-strength multi-character stacks can dominate
framing; the reduced strength leaves room for scene composition. Actual scaled
weights are recorded in `character_loras`. Final framing instructions are joined
after prompt rewriting and styling so the rewriter cannot omit them.

Krea 2 still-image workflows load adapters for the image's `scene_characters`
(resolved by canonical tag, name or alias), plus bracketed character references
in its raw/styled prompt. Keep those cast assignments accurate. Triggers are
inserted immediately before text encoding, after any prompt rewriting and
styling, and multiple character adapters are chained. Actual adapter filenames,
weights and draft IDs are saved on the image as `character_loras`. Existing
images are not automatically regenerated. Video workflows and other image model
families do not load these adapters. Missing or incorrectly owned adapters stop
generation with an explicit error.

## Returning the GPU after training

After the final adapter is saved and registered, the trainer queues the shared
GPU handoff back to ComfyUI. This releases Training mode so character reference
sheets and other queued image jobs can proceed without a manual mode switch.
Another queued LoRA does not start ahead of this handoff; select Training again
when ready to run it. An already requested user mode switch takes precedence.
A handoff submission failure leaves the LoRA complete and is retried from the
saved draft rather than retraining the adapter.
