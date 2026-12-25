import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

SERVER = Path(__file__).resolve().parents[1] / 'server.py'


@pytest.mark.asyncio
async def test_real_stdio_discovery_tools_resource_and_error_without_book_mutations(tmp_path):
    docker = tmp_path / 'docker'
    docker.write_text(f'#!{sys.executable}\n' + '''
import json, sys
assert sys.argv[1:3] == ['compose', '--project-directory']
assert sys.argv[-6:] == ['exec', '-T', 'artifactserver', 'python', '-m', 'bookadaptor_control']
request = json.load(sys.stdin)
if request['operation'] == 'list_books':
    print(json.dumps({'ok': True, 'result': {'books': [{'author': 'Author', 'title': 'Book'}]}}))
elif request['operation'] == 'queue_chapter_job':
    print(json.dumps({'ok': True, 'result': request['arguments']}))
else:
    print(json.dumps({'ok': False, 'error': 'Requested job does not exist'}))
''')
    docker.chmod(0o755)
    parameters = StdioServerParameters(command=sys.executable, args=[str(SERVER)],
        env={'PATH': str(tmp_path) + os.pathsep + os.environ['PATH']})
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            assert len(tools) == 14
            assert tools['get_queue_jobs'].annotations.readOnlyHint
            assert tools['get_queue_jobs'].inputSchema['properties']['queue']['enum'] == ['cpu', 'gpu']
            assert tools['list_books'].annotations.readOnlyHint
            assert tools['regenerate_character_audio'].annotations.destructiveHint
            assert tools['set_character_voice'].annotations.idempotentHint
            queue = tools['queue_chapter_job']
            assert queue.annotations.destructiveHint and not queue.annotations.readOnlyHint
            for action in ('chapter_missing_animations', 'textoviva_rerender'):
                assert action in queue.inputSchema['properties']['action']['enum']
                args = dict(author='Author', title='Book', chapter=1, action=action)
                result = await session.call_tool(queue.name, args)
                assert not result.isError and result.structuredContent['action'] == action
            invalid = await session.call_tool(queue.name, dict(args, action='unknown'))
            assert invalid.isError
            result = await session.call_tool('list_books', {})
            assert not result.isError
            assert result.structuredContent['books'][0]['title'] == 'Book'
            error = await session.call_tool('get_job_status', {'job_id': 'unknown'})
            assert error.isError
            assert 'Requested job does not exist' in error.content[0].text
            resource = await session.read_resource('bookadaptor://guide')
            assert 'whole book' in resource.contents[0].text
