"""Translate AI Toolkit Krea 2 LoRA keys to ComfyUI's Krea 2 key map."""
import json
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile


_PROJECTIONS = {
    'attn.wq': 'attn.to_q',
    'attn.wk': 'attn.to_k',
    'attn.wv': 'attn.to_v',
    'attn.wo': 'attn.to_out.0',
    'attn.gate': 'attn.to_gate',
    'mlp.gate': 'ff.gate',
    'mlp.up': 'ff.up',
    'mlp.down': 'ff.down',
}
_BLOCKS = {
    'blocks': 'transformer_blocks',
    'txtfusion.layerwise_blocks': 'text_fusion.layerwise_blocks',
    'txtfusion.refiner_blocks': 'text_fusion.refiner_blocks',
}


def comfy_key(key):
    match = re.fullmatch(
        r'diffusion_model\.(blocks|txtfusion\.layerwise_blocks|txtfusion\.refiner_blocks)'
        r'\.(\d+)\.(attn\.\w+|mlp\.\w+)\.(lora_[AB]\.weight)', key)
    if not match or match[3] not in _PROJECTIONS:
        raise ValueError(f'Unsupported Krea 2 adapter key: {key}')
    return f'diffusion_model.{_BLOCKS[match[1]]}.{match[2]}.{_PROJECTIONS[match[3]]}.{match[4]}'


def comfy_adapter(lora_directory, filename):
    """Write a ComfyUI-compatible copy without changing the original tensors."""
    if Path(filename).name != filename or not filename.endswith('.safetensors'):
        raise ValueError('Invalid Krea 2 adapter filename.')
    source = Path(lora_directory) / filename
    relative = Path('bookadaptor_krea2_comfy_v1') / filename
    destination = Path(lora_directory) / relative
    if destination.is_file() and destination.stat().st_mtime_ns >= source.stat().st_mtime_ns:
        return relative.as_posix()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open('rb') as original:
        size_bytes = original.read(8)
        if len(size_bytes) != 8:
            raise ValueError('Invalid Krea 2 safetensors header.')
        size = struct.unpack('<Q', size_bytes)[0]
        if size > 100_000_000:
            raise ValueError('Invalid Krea 2 safetensors header size.')
        header = json.loads(original.read(size))
        translated = {('__metadata__' if key == '__metadata__' else comfy_key(key)): value
                      for key, value in header.items()}
        tensors = [key for key in translated if key != '__metadata__']
        if not tensors or len(translated) != len(header):
            raise ValueError('Empty or ambiguous Krea 2 adapter.')
        encoded = json.dumps(translated, separators=(',', ':')).encode()
        encoded += b' ' * (-len(encoded) % 8)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                temporary = Path(output.name)
                output.write(struct.pack('<Q', len(encoded)))
                output.write(encoded)
                shutil.copyfileobj(original, output)
            temporary.chmod(0o644)
            os.replace(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return relative.as_posix()
