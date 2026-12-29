# Example

[![Link to Youtube Example](assets/example_result.png)](https://youtu.be/UguuQuCYBh0?si=xLMxq_jzNHJccfpF)

## Requirements

* Linux
* Docker
* Docker Compose
* NVidia 3060 12GB (or better).

Windows or OSX might work.  Less VRAM might work.  I have not tried.

## Purpose

As you can see from the sample linked a the top... it is quite rough.  I'm tying together a sort of dashboard for building these long-form text to video.

That, would be this.

Good quality read-along, spoken out-loud video with contextually relevant images and video.

The text of the book is rendered as crisp, precisely typeset L<span style="text-transform: uppercase; font-size: 0.85em; margin-left: -0.3em; vertical-align: 0.5ex; margin-right: -0.15em;">a</span>T<span style="text-transform: uppercase; font-size: 0.85em; margin-left: -0.1667em; vertical-align: -0.5ex; margin-right: -0.125em;">e</span>X.

The process of getting from the text of a story to a full video is an interactive, human driven process.  This is not a one shot upload text and out pops a movie.  It is intended to support iterative improvement.  The longer term plan is to enable collaboration and community driven improvements.

## Preface

I know the installation process is miserable.  My plan is to not tell anyone about this project until I've made the install significantly nicer, bare minimum.  It is quite likely this repo does not in fact contain everything that is actually neccessary to install without addition undocumented addendums.  I don't know.  The program itself is also riddled with bugs, misfeatures and very questionably choices.

Despite the heavy AI angle, I'm not into vibe coding.  It gets rid of what I consider to be the fun part.  I am not a purist, I still use command completion level AI assists and such.

The clever duckling among you may wonder where the git history is.  I'm cutting a clean slate because the history includes API keys and a lot of churn.  I've been building this for years, off and on.

There aren't any tests.  Which explains some of the massive swarm of bugs.

## Install

BookAdaptor runs from a git clone, using your own GitHub login. You need git,
Python 3.9 or newer, and Docker with Compose 2.24 or newer.

    git clone https://github.com/jason-kane/BookAdaptor.git
    cd BookAdaptor
    ./bookadaptor setup

Setup creates `.env`, builds the app, creates the database and starts Home at
[http://localhost:8080/](http://localhost:8080/). The first build takes a while
(about 15 minutes on my machine with some images already downloaded), mostly for
LaTeX, and the app image is about 16 GB. ComfyUI adds about 24 GB.

Setup does not install ComfyUI or its models yet. Until you add them with the
steps below, you can't generate images, video or local speech.

To keep books on other disks, see [Library locations](docs/library-locations.md).

## Update

    ./bookadaptor update

This stops the app, saves a database backup in `.bookadaptor/backups/`, pulls the
new version, rebuilds what changed, upgrades the database and starts the services
that were running. It leaves everything alone if a job is running (it names the
job and its progress), if you have uncommitted code changes, or if your branch and
GitHub have both moved. If an update is interrupted, run it again to finish it.
Backups cover the database, not the files in `active/`, and are never deleted for you.

ComfyUI is not updated by this command.

## Share books

`./bookadaptor save-book` and `load-book` move a book between installs through a git
repository. See [Sharing books](docs/sharing-books.md).

## ComfyUI

from the repo directory:

    mkdir comfy
    cd comfy
    git clone https://github.com/comfy-org/ComfyUI
    git clone https://github.com/Comfy-Org/ComfyUI_frontend
    git clone https://github.com/YanWenKun/ComfyUI-Docker

## Models

* TODO: Helper to get all the models ComfyUI needs
* TODO: Helper to get all the custom nodes we actually use

### Book covers and Krea 2

In **Book → Cover**, select **Analyze book**. The local LLM measures the full
prompt, reserving room for its answer. If the book fits, it reads the entire
text in one pass. For longer books it proposes artwork for each chapter, explains
each choice and combines the proposals into a single description. Expand
**Why this cover?** to review the rationale and any chapter proposals.

Edit the description and select **Generate artwork**. Krea 2 uses the book’s
catalog style to create a square illustration without lettering. You can also
upload artwork or select **Choose from Source** and then **Preview as cover**.

Edit **Title** and **Author** independently, leaving either blank to omit it.
**Add lettering** runs a separate Qwen Image 2.1 image-to-image pass on the
artwork. Check the spelling in the preview. Each retry uses the original art
and keeps previous versions in Source. Drag the vertical divider to compare
the plain artwork on the left with the lettered cover on the right. The links
below the preview open each version at full size.

**Save cover** saves the pair together regardless of the divider position.
The library and author pages use the lettered image in `cover.png` as the
thumbnail. Krea 2 uses the linked plain artwork in Source for style guidance.
When there is only plain artwork, it serves both purposes.
Square images fit the library tile without cropping.

The **Chapters** tab uses the saved cover with the chapter number added locally,
such as “Chapter 12”. Custom thumbnails take priority. With **Meta → Vignette
Chapters** enabled, use **Cover → Chapter covers** to illustrate one chapter
or all missing covers. Krea 2 uses the original book artwork as a style reference
and illustrates a scene or motif from that chapter’s text. The app typesets the
chapter title separately, so renaming a chapter updates its label immediately.
Until generation finishes, the title appears over available chapter or book art.
Browsing the book never starts generation.

**Use cover as Krea 2 style reference** starts on for newly selected images.
For an existing cover, enable it and save to opt in. It applies to new Krea 2
stills and character references alongside the text style and character LoRAs.
Automatic thumbnails, style samples, training views and video workflows are excluded.

For local style guidance, install
[`krea2_style_reference.safetensors`](https://huggingface.co/Comfy-Org/Krea-2/blob/main/loras/krea2_style_reference.safetensors)
in `comfy/ComfyUI/models/loras/`. Workflows use a copy of the cover named by
its content in ComfyUI’s input directory so exported workflows retain their
original artwork after a cover change.

## Building/Updating ComfyUI Frontend

This kind of sucks.  Sorry.  The ComfyUI Frontend needs patching to behave nicely as a UI for modifying/running ComfyUI workflows.

## The first time

Install nvm and pnpm if you don't already have them.

    curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.4/install.sh | bash
    source ~/.bashrc

    nvm install
    nvm use

    npm install -g pnpm@10

## Update the frontend

    git checkout main
    git pull
    # as I'm writing this frontend 1.48+ are bugged, this will give you a detached head at the
    # selected version, good enough for our purposes.
    git checkout v1.47.7

(obsolete, sry)
open up src/platform/workflow/persistence/composables/useWorkflowPersistenceV2.ts and add this right after
  const loadPreviousWorkflowFromStorage = async () => {
    const sessionPath = tabState.getActivePath()

    // If we got a ?workflow= parameter we want to load that.
    if (route.query.workflow && typeof route.query.workflow === 'string') {
      console.warn('Loading workflow from query parameter:', route.query.workflow)
      try {
        const workflow_filename = "workflows/" + route.query.workflow
        const workflow = workflowStore.getWorkflowByPath(workflow_filename)

        if (workflow) {
          await useWorkflowService().openWorkflow(workflow)
          return true
        }
        
      } catch (err) {
        console.error('Error loading workflow from query parameter', err)
      }
    } else {
      console.warn('No workflow query parameter found, loading previous workflow from storage if present')
    }

Before you can build, you'll need to:

    pnpm install

Apologies, I'm sure there is a better way to do this.

## Then build the frontend

    pnpm build

That will give you a fresh build of the UI in ComfyUI_frontend/dist/

If you want to modify the typescript for the frontend, this is the command to rebuild it.  

You will also want to `docker compose stop` and `docker compose up` again so you get the new code.

## Next stop

Open [http://localhost:8080/](http://localhost:8080/) and start services from Home.

[UI Walkthrough](walkthrough.md)

[Release Notes](release_notes_001.md)

## ML worker calls

The artifact server delegates sentence splitting (spaCy), IPA transcription
(PyTorch/Whisper), and T5 tokenization to `video_worker`. `worker_client.py`
sends a JSON request over `ws://websocket:5001/worker-rpc`; the websocket service
queues it alongside video renders in Redis and returns the correlated result.
Set `WORKER_WEBSOCKET_URL` to override the internal websocket address.

The worker imports and caches models on first use. Calls originating inside a
video render execute locally, avoiding a nested queue wait. Requests wait up to
600 seconds, including time behind other renders; worker failures are returned
to the caller. The web process never imports the ML implementations.

After updating an existing installation, recreate the worker to apply its GPU
reservation and restart the websocket service to load the new endpoint:

```sh
docker compose up -d --no-deps --force-recreate video_worker websocket artifactserver
```

The obsolete `drawing.fifo` / `gpu_service` integration is outside this worker
protocol. ComfyUI continues to execute its own image, audio, and animation jobs.

## JavaScript regression tests

Use a Node version supported by `package.json`, then install the pinned test dependencies:

```sh
npm ci
npm run test:js
```

This runs the Node and jsdom regression suites without starting browsers, model
services, or generation jobs. The service-table suite renders a Home page with
Python; set `PYTHON` to your project environment's interpreter when needed:

```sh
PYTHON=.venv/bin/python npm run test:js
```

The separate `tests/test_styler_queue_browser.cjs` Playwright check is not part
of this command.
