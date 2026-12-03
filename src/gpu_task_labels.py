"""Recover image identity from queued workflows produced before explicit labels."""
import re


def workflow_image_index(workflow):
    indices = set()

    def collect(value):
        if isinstance(value, str):
            match = re.search(r'(?:^|[/_])img_(\d+)(?:_|$)', value)
            if match:
                indices.add(int(match.group(1)))

    def visit(value):
        if isinstance(value, dict):
            inputs = value.get('inputs')
            if isinstance(inputs, dict):
                collect(inputs.get('filename_prefix'))
            meta = value.get('_meta')
            if value.get('title') == 'FILENAME_PREFIX' or (isinstance(meta, dict) and meta.get('title') == 'FILENAME_PREFIX'):
                for widget in value.get('widgets_values', []):
                    collect(widget)
                if isinstance(inputs, dict):
                    collect(inputs.get('value'))
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(workflow)
    return next(iter(indices)) if len(indices) == 1 else None
