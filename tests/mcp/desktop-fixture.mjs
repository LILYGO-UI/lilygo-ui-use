// Invoked by the paired loopback device test. Both images cross a real MCP stdio pipe.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const path = resolve(process.argv[2] || fileURLToPath(new URL('./server.mjs', import.meta.url)));
const require = createRequire(path);
const { Client } = require('@modelcontextprotocol/sdk/client/index.js');
const { StdioClientTransport } = require('@modelcontextprotocol/sdk/client/stdio.js');
const client = new Client({name:'desktop-integration-test', version:'1'});
await client.connect(new StdioClientTransport({command:process.execPath,args:[path],env:process.env}));
try {
  const call = (name,args) => client.callTool({name,arguments:args});
  const row = result => JSON.parse(result.content[0].text);
  const tools = (await client.listTools()).tools.map(t => t.name);
  assert.ok(tools.every(n => n.startsWith('ui_')) && tools.includes('ui_list_apps'));
  const connected = await call('ui_connect',{device:'lan:desk'});
  assert.ok(!connected.isError, connected.content[0].text);
  const {session} = row(connected);
  const apps = row(await call('ui_list_apps', {session}));
  assert.ok(apps.apps.includes('cc.lilygo.ui.NewDemo'));
  assert.equal(apps.app_policy, 'denylist');
  const observation = await call('ui_observe',{session});
  assert.ok(!observation.isError, observation.content[0].text);
  const view = row(observation);
  assert.equal(createHash('sha256').update(Buffer.from(observation.content[1].data,'base64')).digest('hex'), view.sha256);
  const opened = await call('ui_open_app',{session,frame_id:view.frame_id, app_id:'cc.lilygo.ui.NewDemo'});
  assert.equal(row(opened).action,'dispatched');
  const stale = await call('ui_tap',{session,frame_id:view.frame_id,ref:view.nodes[0].ref});
  assert.ok(stale.isError); assert.equal(row(stale).action,'not_dispatched');
  const current = row(stale).observation;
  assert.equal(current.foreground,'cc.lilygo.ui.NewDemo');
  assert.equal(createHash('sha256').update(Buffer.from(stale.content[1].data,'base64')).digest('hex'),current.sha256);
  const text = await call('ui_type_text',{session,frame_id:current.frame_id,ref:current.nodes[0].ref,text:'-地图'});
  assert.equal(row(text).action,'dispatched');
  // Closing this client must release the lease even without an explicit ui_disconnect call.
} finally { await client.close(); }
