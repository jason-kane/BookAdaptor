"""Caption a LoRA draft's images with another vision model, without touching the draft.

The draft's own captions (draft.json and dataset/*.txt) are only read. Each run
writes a separate JSON file, and ``html`` lays the saved captions beside one
or more runs for review.

    # 1. Caption with a model served by any llama.cpp server (OpenAI API)
    python scripts/compare_vision_captions.py caption \
        --draft-dir "active/<author>/<book>/lora_training/<draft id>" \
        --api-url http://127.0.0.1:8091 --model-name Qwen4-35B-A3B \
        --out caption-comparisons/mrs-white/Qwen4-35B-A3B.json

    # 2. Side-by-side page (saved draft captions + every run given)
    python scripts/compare_vision_captions.py html \
        --draft-dir "..." caption-comparisons/mrs-white/Qwen4-35B-A3B.json \
        --out caption-comparisons/mrs-white/index.html

The prompt, system prompt and token budget are the app's own LoRA caption
request (artifact_editor.book.lora_captioning), so runs are comparable with
captions the app generated.
"""
import argparse
import base64
import html
import io
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


def load_draft(draft_dir):
    return json.loads((Path(draft_dir) / 'draft.json').read_text())


def strip_trigger(caption, trigger):
    caption = (caption or '').strip()
    prefix = trigger + ', '
    return caption[len(prefix):] if caption.startswith(prefix) else caption


def caption(args):
    os.environ['LLAMA_API_URL'] = args.api_url
    os.environ['LLAMA_VISION_MODEL_NAME'] = args.model_name
    import llama_inference
    from artifact_editor.book.lora_captioning import CAPTION_SYSTEM_PROMPT, caption_prompt

    draft_dir = Path(args.draft_dir)
    draft = load_draft(draft_dir)
    out = Path(args.out)
    if out.resolve().is_relative_to(draft_dir.resolve()):
        raise SystemExit('Write comparison output outside the draft folder.')
    out.parent.mkdir(parents=True, exist_ok=True)
    run = json.loads(out.read_text()) if out.exists() else {}
    run.update(model=args.model_name, api_url=args.api_url, draft_id=draft['id'],
               draft_name=draft.get('name'), prompt=caption_prompt(draft['concept']),
               system_prompt=CAPTION_SYSTEM_PROMPT, max_tokens=args.max_tokens)
    captions = run.setdefault('captions', {})
    images = draft['images'][:args.limit] if args.limit else draft['images']
    for number, item in enumerate(images, 1):
        if item['id'] in captions and not args.redo:
            continue
        started = time.monotonic()
        try:
            text = llama_inference._request({
                'image_path': str(draft_dir / 'dataset' / item['filename']),
                'prompt': caption_prompt(draft['concept']),
                'system_prompt': CAPTION_SYSTEM_PROMPT,
                'max_tokens': args.max_tokens, 'thinking_budget_tokens': 0,
                'service': 'llama',
            }).strip()
            entry = {'caption': text}
        except Exception as error:  # Keep going; the page shows the failure.
            entry = {'error': str(error)}
        entry.update(filename=item['filename'], seconds=round(time.monotonic() - started, 1))
        captions[item['id']] = entry
        out.write_text(json.dumps(run, indent=2))
        print(f"[{number}/{len(images)}] {entry['seconds']}s {entry.get('caption') or entry['error']}",
              flush=True)


def thumbnail(path, width):
    from PIL import Image
    with Image.open(path) as image:
        image = image.convert('RGB')
        image.thumbnail((width, width * 2))
        buffer = io.BytesIO()
        image.save(buffer, 'JPEG', quality=82)
    return 'data:image/jpeg;base64,' + base64.b64encode(buffer.getvalue()).decode()


def words(text):
    return len(text.split())


def build_html(args):
    draft_dir = Path(args.draft_dir)
    draft = load_draft(draft_dir)
    runs = [json.loads(Path(path).read_text()) for path in args.runs]
    sources = sorted({item.get('caption_source') or 'saved' for item in draft['images']})
    columns = [f"Saved in draft ({', '.join(sources)})"] + [run['model'] for run in runs]
    rows = []
    for item in draft['images']:
        cells = [(strip_trigger(item.get('caption'), draft['trigger']), None)]
        for run in runs:
            entry = run['captions'].get(item['id'], {})
            cells.append((entry.get('caption', ''), entry.get('error') or
                          (None if entry else 'not captioned')))
        image = thumbnail(draft_dir / 'dataset' / item['filename'], args.thumb)
        tds = ''.join(
            f'<td class="err">{html.escape(error)}</td>' if error else
            f'<td>{html.escape(text)}<div class="n">{words(text)} words</div></td>'
            for text, error in cells)
        rows.append(f'<tr><td class="img"><img src="{image}" alt=""></td>{tds}</tr>')
    timing = ''.join(
        f"<li>{html.escape(run['model'])}: "
        f"{sum(e.get('seconds', 0) for e in run['captions'].values()):.0f}s for "
        f"{sum('caption' in e for e in run['captions'].values())} captions</li>" for run in runs)
    head = ''.join(f'<th>{html.escape(name)}</th>' for name in columns)
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(draft.get('name', 'Captions'))} · caption comparison</title>
<meta name="claude:search" content="A side-by-side table comparing image captions written by different vision models for the same LoRA training images. Each row shows a thumbnail and each model's caption with its word count.">
<style>
body{{font:15px/1.45 system-ui,sans-serif;margin:16px;color:#1d1d1f;background:#fafafa}} .scroll{{overflow-x:auto}}
table{{border-collapse:collapse;width:100%;background:#fff}}
th,td{{border:1px solid #ddd;padding:10px;vertical-align:top;text-align:left}}
th{{background:#f0f0f0;position:sticky;top:0}}
td.img{{width:{args.thumb}px}} img{{width:{args.thumb}px;border-radius:4px}}
.n{{color:#888;font-size:12px;margin-top:6px}} .err{{color:#b00020}}
</style></head><body>
<h1>{html.escape(draft.get('name', ''))}: caption comparison</h1>
<p>Same prompt and settings as the app's LoRA captioner. The trigger word prefix is hidden. Draft captions were not changed.</p>
<ul>{timing}</ul>
<div class="scroll"><table><thead><tr><th>Image</th>{head}</tr></thead><tbody>
{''.join(rows)}
</tbody></table></div></body></html>
"""
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(page)
    print(args.out)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('caption')
    run.add_argument('--draft-dir', required=True)
    run.add_argument('--api-url', required=True)
    run.add_argument('--model-name', required=True)
    run.add_argument('--out', required=True)
    run.add_argument('--max-tokens', type=int, default=256)
    run.add_argument('--limit', type=int)
    run.add_argument('--redo', action='store_true', help='Caption images already in --out again')
    page = commands.add_parser('html')
    page.add_argument('--draft-dir', required=True)
    page.add_argument('runs', nargs='+')
    page.add_argument('--out', required=True)
    page.add_argument('--thumb', type=int, default=220)
    args = parser.parse_args()
    caption(args) if args.command == 'caption' else build_html(args)


if __name__ == '__main__':
    main()
