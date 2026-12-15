// Read-only installation check. Use the plugin's actual entry point, never discover or connect.
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';
import { z } from 'zod';
import { uiTools } from './tools.mjs';

const [command, ...args] = process.argv.slice(2);
const client = new Client({ name: 'lilygo-ui-use-install', version: '1' });
try {
  await client.connect(new StdioClientTransport({ command, args, env: process.env }));
  const { tools } = await client.listTools();
  const names = new Set(tools.map(tool => tool.name));
  if (!Object.keys(uiTools(z)).every(name => names.has(name))) throw new Error('Missing UI tools');
  const result = await client.callTool({ name: 'ui_devices', arguments: {} });
  if (result.isError || JSON.parse(result.content[0].text).status !== 'ok') throw new Error('ui_devices failed');
  console.log(`MCP OK: ${names.size} tools, ui_devices OK`);
} finally {
  await client.close();
}
