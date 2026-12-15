const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const handlers = {};
let task = {action:'textoviva_six_shooter', job_id:'first'};
const status = {id:'video-progress-first', dataset:{}, setAttribute(){}};
const control = {
    dataset:{workflowAction:task.action}, disabled:false,
    getAttribute:() => JSON.stringify(task),
    setAttribute:(key,value) => {task=JSON.parse(value);},
    after:() => {}, textContent:'Six Shooter',
};
vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/six-shooter.js','utf8'), {
    document:{
        querySelector:()=>control,
        querySelectorAll:()=>[status],
        getElementById:()=>status,
        addEventListener:(event,fn)=>{handlers[event]=fn;},
    }, crypto:{randomUUID:()=> 'retry'}, window:{setTimeout(){}},
});
handlers.click({target:{closest:()=>control}});
assert.equal(status.dataset.videoAction,'textoviva_six_shooter');
handlers['htmx:wsAfterSend']({detail:{elt:control}});
assert.equal(control.disabled,true);
assert.equal(status.textContent,'Submitting Six Shooter…');
status.dataset.videoState='failed';
handlers['htmx:wsAfterMessage']();
assert.equal(control.disabled,false);
assert.equal(control.textContent,'Resume Six Shooter');
assert.equal(task.job_id,'retry');
assert.equal(status.dataset.videoJob,'first','Failure details remain visible while the retry gets a new job id');
status.dataset.videoState='complete';
status.dataset.videoJob='retry';
handlers['htmx:wsAfterMessage']();
assert.equal(control.textContent,'Six Shooter');
console.log('Six Shooter submission, failure recovery, retained diagnostics and completion passed');
