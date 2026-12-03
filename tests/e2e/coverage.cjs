// Report workflow assertions separately from code coverage and panel visitation.
const fs = require('node:fs');
const path = require('node:path');
const catalog = require('./workflows.json');
const resultFile = path.resolve(__dirname, '../../test-results/e2e.json');
if (!fs.existsSync(resultFile)) {
  console.error('Run a browser suite first; no test-results/e2e.json exists.');
  process.exit(1);
}
const report = JSON.parse(fs.readFileSync(resultFile, 'utf8'));
const statuses = new Map();
function visit(suite) {
  for (const spec of suite.specs || []) {
    const id = spec.title.split(' — ')[0];
    const outcomes = spec.tests.map(test => test.results.at(-1)?.status || 'not-run');
    const reused = spec.tests.some(test => test.annotations?.some(annotation => annotation.type === 'fixture-reused'));
    statuses.set(id, outcomes.some(value => ['failed', 'timedOut', 'interrupted'].includes(value)) ? 'failed'
      : outcomes.every(value => value === 'passed') ? reused ? 'reused' : 'passed' : 'skipped');
  }
  for (const child of suite.suites || []) visit(child);
}
for (const suite of report.suites) visit(suite);
const rows = Object.entries(catalog.workflows).map(([workflow, ids]) => ({
  workflow,
  status: !ids.length ? 'unimplemented'
    : ids.every(id => statuses.get(id) === 'passed') ? 'passed'
      : ids.some(id => statuses.get(id) === 'failed') ? 'failed' : 'unverified',
  tests: ids.map(id => ({ id, status: statuses.get(id) || 'not-run' })),
}));
fs.writeFileSync(path.join(path.dirname(resultFile), 'workflow-coverage.json'), JSON.stringify({
  fixture: catalog.fixture, workflows: rows, excluded: catalog.excluded,
}, null, 2) + '\n');
for (const status of ['passed', 'failed', 'unverified', 'unimplemented']) {
  const matching = rows.filter(row => row.status === status);
  console.log(`${status}: ${matching.length}`);
  if (status !== 'passed') for (const row of matching) console.log(`  ${row.workflow}`);
}
if (process.argv.includes('--strict') && rows.some(row => row.status !== 'passed')) process.exitCode = 1;
