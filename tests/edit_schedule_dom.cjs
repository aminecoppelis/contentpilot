const fs = require('fs'), assert = require('node:assert/strict');
const {JSDOM} = require('../.cache/grid-tests/node_modules/jsdom');
require('node:child_process').execFileSync('venv/Scripts/python.exe',['-m','tests.render_editor_fixtures']);
const w = new JSDOM(fs.readFileSync('.cache/editor-fr.html','utf8'),{runScripts:'outside-only'}).window;
w.t = key => key;
let sent;
w.fetch = async (url, options) => {
  if(url==='/app/networks/publishable') return {ok:true,json:async()=>({success:true,data:{accounts:[
    {id:'ig',platform:'instagram',label:'Studio'}, {id:'li',platform:'linkedin',label:'Page'}
  ]}})};
  sent = [url,options.method,JSON.parse(options.body)];
  return {ok:false,json:async()=>({message:'Envoi déjà commencé'})};
};
w.eval(fs.readFileSync('static/js/edit-schedule.js','utf8'));
(async()=>{
  const panel=w.document.querySelector('.scheduleEdit'), form=panel.querySelector('form');
  panel.open=true;
  await new Promise(resolve=>w.setTimeout(resolve,30));
  assert.equal(form.elements.account.value,'ig');
  form.elements.account.value='li';
  form.elements.when.value='2099-01-04T15:00';
  await form.onsubmit({preventDefault(){}});
  assert.deepEqual(sent,['/app/post-publications/job/schedule','PUT',{
    account_id:'li',scheduled_at:new Date('2099-01-04T15:00').toISOString(),revision:panel.dataset.revision
  }]);
  assert.equal(form.querySelector('[role=alert]').textContent,'Envoi déjà commencé');
  w.close();
})().catch(error=>{console.error(error);process.exitCode=1;});
