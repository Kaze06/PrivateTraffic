const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8');
const sockets = [], decodes = [], drawn = [], closed = [], timers = [];
const context = vm.createContext({
  location: {protocol: 'http:', host: 'localhost'},
  document: {getElementById: () => ({style: {}, width: 720, height: 480,
    getContext: () => ({drawImage: bmp => drawn.push(bmp.id)})})},
  WebSocket: class {constructor() {sockets.push(this);} close() {this.onclose?.();}},
  createImageBitmap: blob => new Promise((resolve, reject) => decodes.push({blob, resolve, reject})),
  setTimeout: (fn, delay) => {timers.push({fn, delay}); return timers.length;},
  clearTimeout: () => {},
});
vm.runInContext(`let augmentedWs=null, augmentedWsReconnectTimer=null,
 currentVideoMode='augmented', currentCameraId='test', detectionTerminalState=null;
` +
 source.slice(source.indexOf('function clearDetectionWs()'), source.indexOf('async function updateDetectionStatus')), context);
const tick = () => new Promise(resolve => setImmediate(resolve));
const bitmap = id => ({id, close: () => closed.push(id)});
(async () => {
  vm.runInContext("connectDetectionWs('test')", context);
  const ws = sockets[0];
  ws.onmessage({data: 'one'});
  ws.onmessage({data: 'two'});
  ws.onmessage({data: 'three'});
  assert.equal(decodes.length, 1);
  decodes[0].resolve(bitmap('one'));
  await tick();
  assert.equal(decodes.length, 2);
  assert.equal(decodes[1].blob, 'three');
  decodes[1].resolve(bitmap('three'));
  await tick();
  assert.deepEqual(drawn, ['one', 'three']);
  ws.onmessage({data: 'bad'});
  ws.onmessage({data: 'good'});
  decodes[2].reject(new Error('bad JPEG'));
  await tick();
  assert.equal(decodes[3].blob, 'good');
  decodes[3].resolve(bitmap('good'));
  await tick();
  ws.onmessage({data: 'old camera'});
  vm.runInContext("currentCameraId='other'; clearDetectionWs();", context);
  decodes[4].resolve(bitmap('old camera'));
  await tick();
  assert.deepEqual(drawn, ['one', 'three', 'good']);
  assert.deepEqual(closed, ['one', 'three', 'good', 'old camera']);
  vm.runInContext("currentCameraId='test'; connectDetectionWs('test')", context);
  sockets.at(-1).onclose();
  assert.equal(timers.at(-1).delay, 300);
  timers.at(-1).fn();
  sockets.at(-1).onclose();
  assert.equal(timers.at(-1).delay, 600);
  console.log('Canvas decode ordering, latest pending frame, cleanup and reconnect passed');
})().catch(error => {console.error(error); process.exitCode = 1;});
