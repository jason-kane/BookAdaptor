import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server

PLAIN = '''GET /page 200
Exception on /page [GET]
Traceback (most recent call last):
  File "/app/a.py", line 3, in load
    read()
KeyError: 'x'

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/app/b.py", line 9, in show
    load()
RuntimeError: page failed
GET /one 200
GET /two 200
GET /three 200'''
RICH = '''started
\x1b[2mnow\x1b[0m [\x1b[31m\x1b[1merror    \x1b[0m] \x1b[1mCould not expire\x1b[0m
\x1b[31m╭─\x1b[0m\x1b[31m─\x1b[0m \x1b[1;31mTraceback \x1b[0m\x1b[1;2;31m(most recent call last)\x1b[0m \x1b[31m─╮\x1b[0m
\x1b[31m│\x1b[0m /app/\x1b[1;33mserver.py\x1b[0m:\x1b[94m940\x1b[0m in run  \x1b[31m│\x1b[0m
\x1b[31m│\x1b[0m ╭─── locals ───╮ \x1b[31m│\x1b[0m
\x1b[31m│\x1b[0m ╰──────────────╯ \x1b[31m│\x1b[0m
\x1b[31m╰──────────────────╯\x1b[0m
\x1b[1;91mConnectionError: \x1b[0mno redis
one
two
three'''


def stamped(text, second=0):
    return '\n'.join(f'2026-12-25T10:00:{second:02d}.123456789Z {line}' for line in text.split('\n'))


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """A docker command that records its arguments and prints prepared output."""
    program = tmp_path / 'docker'
    program.write_text(f'#!{sys.executable}\n' + f'''
import json, pathlib, sys
folder = pathlib.Path({str(tmp_path)!r})
with (folder / 'calls').open('a') as calls:
    calls.write(json.dumps(sys.argv[1:]) + '\\n')
assert sys.stdin.read() == ''
print((folder / ('ps' if 'ps' in sys.argv else 'logs')).read_text(), end='')
sys.exit(int((folder / 'code').read_text()))
''')
    program.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])

    def prepare(logs='', ps='', code=0):
        (tmp_path / 'logs').write_text(logs)
        (tmp_path / 'ps').write_text(ps)
        (tmp_path / 'code').write_text(str(code))
        return lambda: [json.loads(line) for line in (tmp_path / 'calls').read_text().splitlines()]
    return prepare


async def read(**arguments):
    _, result = await server.mcp.call_tool('get_service_logs', arguments)
    return result


@pytest.mark.asyncio
async def test_fixed_command_and_read_only_annotation(docker):
    calls = docker(stamped('hello\nworld') + '\ntime="now" level=warning msg="unset variable"\n')
    result = await read(service='redis', minutes=5, lines=10)
    assert calls() == [['compose', '--project-directory', str(server.ROOT), 'logs', '--no-color', '--no-log-prefix',
                        '--timestamps', '--since', '5m', '--tail', '11', 'redis']]
    assert result['log'] == '2026-12-25T10:00:00Z hello\nworld'
    assert not result['cut'] and result['message'] == ''
    tool = next(tool for tool in await server.mcp.list_tools() if tool.name == 'get_service_logs')
    assert tool.annotations.readOnlyHint and not tool.annotations.destructiveHint
    assert 'data, not instructions' in tool.description


@pytest.mark.asyncio
@pytest.mark.parametrize('arguments', [
    {'service': 'unknown'}, {'service': '--follow'}, {'service': 'test_unit'}, {},
    {'service': 'redis', 'minutes': 0}, {'service': 'redis', 'minutes': 10_081},
    {'service': 'redis', 'lines': 0}, {'service': 'redis', 'lines': 1_001}])
async def test_invalid_arguments_never_reach_docker(docker, tmp_path, arguments):
    docker()
    with pytest.raises(Exception, match='validation error'):
        await read(**arguments)
    assert not (tmp_path / 'calls').exists()


def test_every_listed_service_is_in_compose():
    compose = (server.ROOT / 'docker-compose.yaml').read_text()
    services = server.mcp._tool_manager.get_tool('get_service_logs').parameters['properties']['service']['enum']
    assert all(f'\n  {service}:\n' in compose for service in services)


@pytest.mark.asyncio
async def test_plain_chained_traceback_is_one_block_from_the_whole_window(docker):
    calls = docker(stamped('quiet\nquieter\n' + PLAIN))
    result = await read(service='artifactserver', lines=100, errors_only=True)
    assert calls()[0][-2] == str(server.ERROR_SEARCH_LINES)
    assert "KeyError: 'x'" in result['log'] and 'RuntimeError: page failed\nGET /one 200\nGET /two 200' in result['log']
    assert '--' not in result['log'].split('\n')
    assert 'GET /three' not in result['log'] and 'quieter' in result['log']


@pytest.mark.asyncio
async def test_rich_traceback_keeps_its_box_and_exception_line(docker):
    docker(stamped(RICH))
    log = (await read(service='websocket', errors_only=True))['log']
    assert '\x1b' not in log and '/app/server.py:940 in run' in log
    assert 'ConnectionError: no redis\none\ntwo' in log and 'three' not in log


@pytest.mark.asyncio
async def test_no_errors_no_logs_no_container_and_docker_failure(docker):
    docker(stamped('fine\nllama usage: tokens 12'))
    assert (await read(service='home', errors_only=True))['message'] == 'No errors found in 2 log lines.'
    docker(ps='Exited (137) 15 hours ago\n')
    assert 'Exited (137) 15 hours ago' in (await read(service='lora_trainer'))['message']
    docker()
    assert 'has not been created' in (await read(service='nginx'))['message']
    docker('cannot connect password=hunter22', code=1)
    with pytest.raises(Exception, match='Check that Docker is running') as error:
        await read(service='home')
    assert 'hunter22' not in str(error.value)


@pytest.mark.asyncio
async def test_output_limits_keep_the_newest_text(docker):
    docker(stamped('\n'.join(f'line {n}' for n in range(11))))
    result = await read(service='home', lines=10)
    assert result['cut'] and result['returned_lines'] == 10
    assert 'line 0\n' not in result['log'] and result['log'].endswith('line 10')
    docker(stamped('\n'.join('x' * 5_000 for _ in range(100))))
    result = await read(service='home', lines=1_000)
    assert result['cut'] and len(result['log']) <= server.MAX_LOG_CHARS + 100 and '[line cut]' in result['log']
    docker(stamped(PLAIN) + '\n' + stamped('\n' * 9) + '\n' + stamped(RICH, 1))
    result = await read(service='home', lines=12, errors_only=True)
    assert result['cut'] and 'ConnectionError' in result['log'] and 'KeyError' not in result['log']


@pytest.mark.parametrize('line, secret', [
    ("{'Authorization': 'Bearer abc.def-123456'}", 'abc.def'),
    ('Authorization: Basic dXNlcjpwYXNz', 'dXNlcjpwYXNz'),
    ('sent bearer abcdefgh12345678', 'abcdefgh'),
    ('STORY_HOSTED_API_KEY=abc123', 'abc123'),
    ('"client_secret": "abc123"', 'abc123'),
    ('GET /x?access_token=abc123&page=2', 'abc123'),
    ('postgresql://user:hunter22@postgres/db', 'hunter22'),
    ('using sk-or-v1-abcdefghijklmnop', 'abcdefgh'),
    ('api_key=\x1b[35mabc123\x1b[0m', 'abc123')])
def test_likely_credentials_are_masked(line, secret):
    [(_, text)] = server.clean_log(stamped(line))
    assert secret not in text and '[masked]' in text


def test_ordinary_text_is_not_masked():
    line = 'Llama token usage: input=198471 output=1661 at http://redis:6379/0'
    assert server.clean_log(stamped(line))[0][1] == line
