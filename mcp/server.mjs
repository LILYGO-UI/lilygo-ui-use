import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import { readFile, realpath, stat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';
import { uiTools } from './tools.mjs';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const cli = join(root, 'lilygo-ui-use');
const storage = process.env.XDG_STATE_HOME ? join(process.env.XDG_STATE_HOME, 'lilygo-use') :
  existsSync(join(root, 'agent/python')) ? join(root, 'evidence') : join(homedir(), '.local/state/lilygo-use');

export function argv(name, a) {
  const frame = [a.session, a.frame_id];
  const overwrite = a.overwrite ? ['--overwrite'] : [];
  switch (name) {
    case 'ui_devices': return a.discover ? ['devices', '--discover'] : ['devices'];
    case 'ui_connect': return ['connect', a.device, ...(a.expected_fingerprint ? ['--fingerprint', a.expected_fingerprint] : [])];
    case 'ui_list_apps': return ['apps', a.session];
    case 'ui_observe': return ['observe', a.session];
    case 'ui_open_app': return ['open', ...frame, a.app_id];
    case 'ui_home': return ['home', ...frame];
    case 'ui_tap':
      if (a.ref && a.x === undefined && a.y === undefined) return ['tap', ...frame, '--ref', a.ref];
      if (!a.ref && a.x !== undefined && a.y !== undefined) return ['tap', ...frame, '--x', String(a.x), '--y', String(a.y)];
      throw new Error('请提供 ref 或一对逻辑坐标');
    case 'ui_swipe': return ['swipe', ...frame, ...[a.x, a.y, a.to_x, a.to_y].map(String), '--duration-ms', String(a.duration_ms)];
    case 'ui_type_text':
      if (a.backspace && a.text === undefined) return ['backspace', ...frame, a.ref];
      if (a.text && !a.backspace) return ['text', ...frame, a.ref, '--', a.text];
      throw new Error('请提供 text 或 backspace');
    case 'ui_upload_file': return ['upload', a.session, a.local_path, a.remote_path, ...overwrite];
    case 'ui_download_file': return ['download', a.session, a.remote_path, a.local_path, ...overwrite];
    case 'ui_disconnect': return ['disconnect', a.session];
    default: throw new Error('unknown tool');
  }
}

async function screen(view) {
  const frames = await realpath(join(storage, 'frames'));
  if (view.status !== 'ok' || !/^[a-f0-9]{32}$/.test(view.frame_id) ||
      view.screenshot !== join(frames, view.frame_id + '.png') || await realpath(view.screenshot) !== view.screenshot ||
      (await stat(view.screenshot)).size > 6 * 1024 * 1024) throw new Error('观察回执与本次画面不符');
  const image = await readFile(view.screenshot);
  if (image.subarray(0, 8).toString('hex') !== '89504e470d0a1a0a' || createHash('sha256').update(image).digest('hex') !== view.sha256)
    throw new Error('截图完整性校验失败');
  return { type: 'image', mimeType: 'image/png', data: image.toString('base64') };
}

function run(args, signal) {
  return new Promise(resolve => {
    execFile(cli, args, { cwd: root, signal, timeout: 30 * 60_000, maxBuffer: 2 * 1024 * 1024 }, (error, stdout) => {
      try { resolve(JSON.parse(stdout)); }
      catch {
        const uncertain = ['open', 'home', 'tap', 'swipe', 'text', 'backspace', 'upload', 'download'].includes(args[0]);
        resolve(uncertain ? { status: 'unknown', action: 'unknown', verification: 'observe_again' } :
          { status: 'transport_unavailable', reason: error?.code || 'invalid_cli_response' });
      }
    });
  });
}

export function createServer(invoke = run) {
  const server = new McpServer({ name: 'lilygo-ui-use', version: '0.3.1' });
  const leases = new Set();
  let closed = false;
  const release = id => invoke(['disconnect', id]).catch(() => {});
  server.server.onclose = () => {
    closed = true;
    for (const id of leases) void release(id);
    leases.clear();
  };
  for (const [name, schema] of Object.entries(uiTools(z))) {
    server.registerTool(name, schema, async (args, ctx) => {
      // Finish an in-flight connect so cancellation cannot orphan a session.
      const result = await invoke(argv(name, args), name === 'ui_connect' ? undefined : ctx.signal);
      if (name === 'ui_connect' && result.status === 'ok' && /^[a-f0-9]{32}$/.test(result.session)) {
        if (closed || ctx.signal.aborted) await release(result.session);
        else leases.add(result.session);
      }
      if (result.disconnected || ['no_session', 'revoked', 'sensitive_screen'].includes(result.status)) leases.delete(args.session);
      const content = [{ type: 'text', text: JSON.stringify(result) }];
      if (name === 'ui_observe' && result.status === 'ok') content.push(await screen(result));
      if (result.status === 'stale_observation' && result.observation) content.push(await screen(result.observation));
      return { content, isError: !['ok', 'dispatched'].includes(result.status) };
    });
  }
  return server;
}

if (process.argv[1] && pathToFileURL(await realpath(process.argv[1])).href === import.meta.url) {
  const server = createServer();
  const close = () => { void server.close(); };
  process.stdin.once('end', close);
  process.once('SIGTERM', close);
  process.once('SIGINT', close);
  await server.connect(new StdioServerTransport());
}
