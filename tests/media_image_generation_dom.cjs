const fs = require('fs');
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {JSDOM, VirtualConsole} = require('../.cache/grid-tests/node_modules/jsdom');

execFileSync('venv/Scripts/python.exe', ['-m', 'tests.render_editor_fixtures']);
const dom = new JSDOM(fs.readFileSync('.cache/editor-fr.html', 'utf8'), {
  url: 'http://localhost/app/posts/view', runScripts: 'outside-only',
  pretendToBeVisual: true, virtualConsole: new VirtualConsole(),
});
const w = dom.window;
const field = id => w.document.getElementById(id);
const gpt = 'openai/gpt-image-2.6-flare';
const grok = 'x-ai/grok-imagine-image-2.0';
const labels = JSON.parse(fs.readFileSync('translations/fr.json', 'utf8'));
const models = [gpt, grok, 'a', 'b', 'c', 'd', 'e'].map(id => ({
  id, name: 'Model ' + id, aspects: [id === grok ? '3:4' : '4:5', '16:9', '9:16', '1:1'],
  max_references: id === 'c' ? 0 : 1, has_high_quality: id !== 'd',
}));
let available = models, failed = false;
const tick = () => new Promise(resolve => setImmediate(resolve));
const requests = [];
w.t = key => labels[key] || key;
w.__PG_VIEW = {ideas: [{idea_id: 'idea-0', media: []}], backgroundJobs: []};
w.fetch = async (url, options) => {
  if(url==='/app/media/video-models')return {ok:true,json:async()=>({success:true,default:'one',data:[
    {id:'one',name:'One',pricing:{cents_per_video_output_second_720p:'7',cents_per_image_input:'0.2'},durations:[6,8],aspects:['9:16'],resolutions:['720p'],qualities:[],first_frame:true,audio:false},
    {id:'two',name:'Two',pricing:{duration_seconds_with_audio:'0.12',duration_seconds_without_audio:'0.08'},durations:[5],aspects:['1:1'],resolutions:['1080p'],qualities:['high'],first_frame:false,audio:true}
  ]})};
  if(url==='/app/post-ideas-video'){
    requests.push(JSON.parse(options.body));
    return {ok:true,json:async()=>({success:true,data:{}})};
  }
  if(url === '/app/media/image-models'){
    if(failed)throw new Error('test outage');
    return {ok: true, json: async () => ({success: true, data: available, aliases: {'x-ai/grok-imagine-image-quality': grok}})};
  }
  assert.equal(url, '/app/post-ideas-image');
  requests.push(JSON.parse(options.body));
  return {ok: true, json: async () => ({success: true, data: {url: 'https://example.test/generated.png'}})};
};
w.eval(fs.readFileSync('static/js/consultation.js', 'utf8'));
w.loadIdeaMedia = async () => {};
function change(id, value) {
  field(id).value = value;
  field(id).dispatchEvent(new w.Event('change', {bubbles: true}));
}
function chooseStyle(id) {
  field(id).querySelector('.miniMultiOption').dispatchEvent(new w.MouseEvent('mousedown', {bubbles: true}));
}

(async () => {
  w.openMediaModal(0, 'image');
  assert.equal(field('mediaModalConfirm').disabled, true);
  await tick();
  assert.equal(field('imageModel').options.length, 5);
  assert.equal(field('imageModelMore').textContent, 'Plus');
  assert.equal(field('imageModelMore').hidden, false);
  assert.equal(field('imageModel').value, gpt);
  change('imageModel', grok);
  assert.equal(field('imageAspect').value, '3:4');
  assert.equal(w.document.querySelector('[data-image-portrait] b').textContent, '3:4');
  change('imageModel', gpt);
  assert.equal(field('imageAspect').value, '4:5');
  chooseStyle('imageStyleSelect');
  await w.confirmMediaModal();
  assert.equal(requests[0].image_model, gpt);
  assert.equal(requests[0].aspect_ratio, '4:5');

  w.openMediaModal(0, 'image');
  await tick();
  field('imageModelMore').click();
  assert.equal(field('imageModel').options.length, 7);
  assert.equal(field('imageModelMore').textContent, 'Moins');
  change('imageModel', 'd');
  assert.equal(field('mediaQualityField').hidden, true);
  field('imageModelMore').click();
  assert.equal(field('imageModel').options.length, 5);
  assert.equal(field('imageModel').value, 'd');
  chooseStyle('imageStyleSelect');
  await w.confirmMediaModal();
  assert.equal(requests[1].image_model, 'd');

  const target = {id: 'photo', media_type: 'image', url: 'https://example.test/old.jpg', metadata: {
    image_model: 'x-ai/grok-imagine-image-quality', quality: 'haute', aspect_ratio: '4:5', visual_style: 'linkedin_pro',
  }};
  w.openMediaModal(0, 'image', {mode: 'edit', target});
  await tick();
  field('imageModelMore').click();
  assert.equal(field('imageModel').options.length, 6);
  assert.equal([...field('imageModel').options].some(o => o.value === 'c'), false);
  await w.confirmMediaModal();
  assert.equal(requests[2].image_model, grok);
  assert.equal(requests[2].aspect_ratio, '3:4');
  assert.equal(requests[2].quality, 'haute');
  assert.deepEqual(requests[2].image_refs, [target.url]);

  w.openMediaModal(0, 'video');
  await tick();
  change('videoFirstFrameSource', 'generate_image');
  assert.equal(field('videoFirstFrameModel').options.length, 5);
  field('videoFirstFrameModelMore').click();
  assert.equal(field('videoFirstFrameModel').options.length, 7);
  change('videoFirstFrameModel', 'e');
  chooseStyle('videoFirstFrameStyleSelect');
  await w.generateVideoFirstFrameImage();
  assert.equal(requests[3].image_model, 'e');
  assert.equal(requests[3].aspect_ratio, '9:16');
  const price = () => field('videoPrice').textContent.replace(',', '.');
  assert.match(price(), /0[.]422/);
  change('videoDuration','8');
  assert.match(price(), /0[.]562/);
  change('videoModel','two');
  assert.match(price(), /0[.]40/);
  assert.equal(field('videoFirstFrameField').hidden,true);
  assert.equal(field('videoDuration').value,'5');
  field('videoAudio').checked=true;
  field('videoAudio').dispatchEvent(new w.Event('change',{bubbles:true}));
  assert.match(price(), /0[.]60/);
  chooseStyle('videoStyleSelect');
  await w.confirmMediaModal();
  assert.equal(requests[4].video_model,'two');
  assert.equal(requests[4].aspect_ratio,'1:1');
  assert.equal(requests[4].resolution,'1080p');
  assert.equal(requests[4].generate_audio,true);
  assert.equal(requests[4].first_frame_url,undefined);
  w.closeMediaModal();

  failed = true;
  w.openMediaModal(0, 'image');
  await tick();
  assert.equal(field('mediaModalConfirm').disabled, true);
  assert.equal(field('imageModelMore').textContent, labels['js.image_models.retry']);
  failed = false;
  available = models.slice(0, 3);
  field('imageModelMore').click();
  await tick();
  assert.equal(field('imageModel').options.length, 3);
  assert.equal(field('imageModelMore').hidden, true);
  assert.equal(field('mediaModalConfirm').disabled, false);
  console.log('PASS dynamic image catalog, expand/collapse, reference filter, first frame and retry');
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => w.close());
