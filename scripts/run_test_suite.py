"""Container entry point for Home's two fixed suites. Results survive Home restarts."""
from datetime import datetime, timezone
import glob
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback
import uuid
import xml.etree.ElementTree as ET


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def write(path, data):
    temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(path)


def main():
    kind, identity, profile = sys.argv[1:]
    if kind not in ('unit', 'ui') or uuid.UUID(identity).hex != identity or profile not in ('full', 'editing'):
        raise ValueError('Invalid suite invocation')
    base = Path(os.environ.get('TEST_RESULTS_ROOT', '/results')) / kind
    directory = base / identity
    record = json.loads((directory / 'run.json').read_text())
    record.update(state='running')
    write(directory / 'run.json', record)
    summary = {'components': [], 'cases': []}
    with (directory / 'console.log').open('w', buffering=1) as log:
        try:
            env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1',
                   'PYTHONPATH': '/workspace:/workspace/src', 'NODE_PATH': '/opt/test-runner/node_modules',
                   'COVERAGE_FILE': str(directory / '.coverage')}
            if kind == 'unit':
                commands = [(['python', '-m', 'pytest', 'tests',
                    '--ignore=tests/e2e', '--continue-on-collection-errors',
                    '--cov=artifact_editor', '--cov=home', '--cov=styler',
                    f'--cov-report=html:{directory / "coverage"}',
                    f'--junitxml={directory / "junit.xml"}', '-o', f'cache_dir={directory / "pytest-cache"}',
                    '-v', '--tb=short', '-o', 'faulthandler_timeout=120'], 'Python'),
                    (['node', '--test', *sorted(set(glob.glob('tests/*_js.cjs') + ['tests/test_props_events.cjs']))], 'JavaScript')]
            else:
                env.update(BOOKADAPTOR_E2E_RESUME='1', BOOKADAPTOR_E2E_PROFILE=profile,
                           BOOKADAPTOR_E2E_REPORT_DIR=str(directory))
                commands = [(['node', '/opt/test-runner/node_modules/@playwright/test/cli.js', 'test'], 'Browser')]
            for command, label in commands:
                log.write(f'\n{label} tests\n$ {" ".join(command)}\n')
                try:
                    code = subprocess.run(command, cwd='/workspace', env=env, stdout=log,
                                          stderr=subprocess.STDOUT, timeout=21600 if kind == 'ui' else 3600).returncode
                except subprocess.TimeoutExpired:
                    code = 124
                    log.write(f'\n{label} test runner timed out.\n')
                summary['components'].append({'name': label, 'exit_code': code})
            if kind == 'unit' and (directory / 'junit.xml').exists():
                cases = ET.parse(directory / 'junit.xml').iter('testcase')
                for case in cases:
                    issue = next((child for child in case if child.tag in ('failure', 'error', 'skipped')), None)
                    summary['cases'].append({'name': f'{case.get("classname", "")}.{case.get("name", "")}',
                        'state': issue.tag if issue is not None else 'passed',
                        'message': (issue.text or issue.get('message', '')) if issue is not None else ''})
                record['counts'] = {state: sum(case['state'] == state for case in summary['cases'])
                                    for state in ('passed', 'failure', 'error', 'skipped')}
            if kind == 'ui' and (directory / 'e2e.json').exists():
                record['counts'] = json.loads((directory / 'e2e.json').read_text()).get('stats', {})
            record.update(state='passed' if all(item['exit_code'] == 0 for item in summary['components']) else 'failed',
                          exit_code=next((item['exit_code'] for item in summary['components'] if item['exit_code']), 0))
        except Exception as error:
            traceback.print_exc(file=log)
            record.update(state='failed', exit_code=-1, error=str(error))
        finally:
            record.update(finished_at=now(), components=summary['components'])
            write(directory / 'summary.json', summary)
            write(directory / 'run.json', record)
            write(base / 'latest.json', {'id': identity})
    return record['exit_code']


if __name__ == '__main__':
    sys.exit(main())
