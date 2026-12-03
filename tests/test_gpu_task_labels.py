from gpu_task_labels import workflow_image_index
import pytest


@pytest.mark.parametrize('workflow', [
    {'nodes': [{'title': 'FILENAME_PREFIX', 'widgets_values': ['aeso-fabl-032_img_12_h3turbo_00']}]},
    {'7': {'_meta': {'title': 'FILENAME_PREFIX'}, 'inputs': {'value': 'aeso-fabl-032_img_12_h3turbo_00'}}},
    {'7': {'class_type': 'SaveVideo', 'inputs': {'filename_prefix': 'aeso-fabl-032_img_12_h3turbo_00'}}},
])
def test_recovers_image_from_output_prefixes(workflow):
    assert workflow_image_index(workflow) == 12


def test_does_not_use_input_image_or_guess_between_conflicting_outputs():
    assert workflow_image_index({'inputs': {'image': 'img_5_source.png'}}) is None
    assert workflow_image_index({'nodes': [
        {'title': 'FILENAME_PREFIX', 'widgets_values': ['img_12_output']},
        {'title': 'FILENAME_PREFIX', 'widgets_values': ['img_13_output']},
    ]}) is None


def test_preserves_image_zero():
    assert workflow_image_index({'inputs': {'filename_prefix': 'img_0_output'}}) == 0


@pytest.mark.parametrize('fail', [False, True])
def test_serial_animation_overrides_parent_stage_label_and_restores_it(fail):
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    from gpu_tasks import gpu_label, task_label

    path = Path(__file__).parents[1] / 'src/artifact_editor/textoviva/textoviva.py'
    node = next(node for node in ast.walk(ast.parse(path.read_text()))
                if isinstance(node, ast.With) and any(isinstance(item.context_expr, ast.Call)
                   and isinstance(item.context_expr.func, ast.Name) and item.context_expr.func.id == 'task_label'
                   for item in node.items))
    labels = []
    def submit(*args, **kwargs):
        labels.append(gpu_label.get())
        if fail:
            raise RuntimeError('Provider error')
        return []
    scope = dict(task_label=task_label, self=SimpleNamespace(chapter=SimpleNamespace(title='Fables', number=32)),
                 workflow_label='MiniMax H3 Turbo', image_xml={'index': '12'}, quality='Low',
                 comfy=SimpleNamespace(run_workflow_fn=submit), workflow_fn='workflow.json',
                 attempted_duration=4, workflow_template='h3turbo')
    with task_label('Step 11/12: Generating missing animations'):
        if fail:
            with pytest.raises(RuntimeError, match='Provider error'):
                exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
        else:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
        assert gpu_label.get() == 'Step 11/12: Generating missing animations'
    assert 'Chapter 32 · Image 12' in labels[0]
