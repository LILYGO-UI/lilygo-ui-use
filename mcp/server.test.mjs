import test from 'node:test';
import assert from 'node:assert/strict';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { createServer } from './server.mjs';

test('the public contract is device-independent, validates requests and releases its session', async () => {
  const session = 'f'.repeat(32), frame_id = 'e'.repeat(32), ref = `${frame_id}.n22`;
  const requests = [];
  const server = createServer(async args => {
    requests.push(args);
    if (args[0] === 'connect') return { status: 'ok', session };
    if (args[0] === 'tap') return { status: 'unknown', action: 'unknown' };
    return { status: 'ok' };
  });
  const [a, b] = InMemoryTransport.createLinkedPair();
  const client = new Client({ name: 'test', version: '1' });
  const call = (name, args) => client.callTool({ name, arguments: args });
  await Promise.all([server.connect(a), client.connect(b)]);
  try {
    const { tools } = await client.listTools();
    assert.equal(tools.length, 12);
    assert.ok(tools.every(t => t.name.startsWith('ui_')));
    for (const [name, args] of [
      ['ui_connect', { device: 'cm0' }], ['ui_open_app', { session, frame_id, app_id: '../Test' }],
      ['ui_tap', { session, frame_id, ref, x: 0, y: 1 }], ['ui_tap', { session, frame_id, x: 1 }],
      ['ui_type_text', { session, frame_id, ref, text: 'a', backspace: true }],
      ['ui_upload_file', { session, remote_path: '/tmp/b', local_path: 'relative' }],
    ]) assert.ok((await call(name, args)).isError, name);
    assert.deepEqual(requests, []);
    await call('ui_connect', { device: 'lan:desk' });
    await call('ui_list_apps', { session });
    await call('ui_upload_file', { session, local_path: '/tmp/logo.png', remote_path: '/Pictures/logo.png' });
    await call('ui_open_app', { session, frame_id, app_id: 'cc.lilygo.ui.Arbitrary' });
    assert.ok((await call('ui_tap', { session, frame_id, ref })).isError);
    await call('ui_type_text', { session, frame_id, ref, text: '-test' });
    await call('ui_download_file', { session, remote_path: '/tmp/b', local_path: '/tmp/a', overwrite: true });
  } finally { await client.close(); await server.close(); }
  assert.deepEqual(requests, [
    ['connect', 'lan:desk'], ['apps', session], ['upload', session, '/tmp/logo.png', '/Pictures/logo.png'],
    ['open', session, frame_id, 'cc.lilygo.ui.Arbitrary'],
    ['tap', session, frame_id, '--ref', ref], ['text', session, frame_id, ref, '--', '-test'],
    ['download', session, '/tmp/b', '/tmp/a', '--overwrite'], ['disconnect', session],
  ]);
});
