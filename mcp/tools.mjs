// Shared public contract. Command translation belongs only to the standalone server.
export function uiTools(z, device = z.string().regex(/^lan:[a-z][a-z0-9_-]{0,31}$/)) {
  const session = z.string().regex(/^[a-f0-9]{32}$/);
  const frame = { session, frame_id: session };
  const ref = z.string().regex(/^[a-f0-9]{32}\.n[0-9]{1,20}$/);
  const coord = z.number().int().nonnegative().max(4095);
  const path = z.string().min(1).max(4096).startsWith('/');
  const file = { session, local_path: path, remote_path: path, overwrite: z.boolean().optional() };
  const tool = (description, fields, readOnlyHint = false) => ({
    description, inputSchema: z.object(fields).strict(), annotations: { readOnlyHint, destructiveHint: !readOnlyHint },
  });
  return {
    ui_devices: tool('列出已配对设备，可选发现局域网设备。', { discover: z.boolean().optional() }, true),
    ui_connect: tool('取得独占会话，返回 session 和可用应用目录。', {
      device, expected_fingerprint: z.string().regex(/^[a-f0-9]{64}$/).optional(),
    }),
    ui_list_apps: tool('刷新系统应用目录，返回可用的应用 ID、名称和当前能力。', { session }, true),
    ui_observe: tool('读取当前前台、控件、逻辑尺寸、frame_id 和 PNG。', { session }, true),
    ui_open_app: tool('从桌面打开应用。随后观察确认切换。', {
      ...frame, app_id: z.string().regex(/^cc\.lilygo\.ui\.[a-zA-Z0-9][\w-]{0,59}$/),
    }),
    ui_home: tool('返回桌面。随后观察确认。', frame),
    ui_tap: tool('点击本帧的控件 ref 或逻辑坐标 x、y。', {
      ...frame, ref: ref.optional(), x: coord.optional(), y: coord.optional(),
    }),
    ui_swipe: tool('按本帧逻辑坐标滑动。', {
      ...frame, x: coord, y: coord, to_x: coord, to_y: coord, duration_ms: z.number().int().min(40).max(1500).default(350),
    }),
    ui_type_text: tool('对已聚焦文本框输入文字或执行一次退格。', {
      ...frame, ref, text: z.string().min(1).max(1024).optional(), backspace: z.literal(true).optional(),
    }),
    ui_upload_file: tool('上传普通文件，使用两端绝对路径。设备支持 pictures_upload 时，在已解锁桌面上传至 /Pictures/文件名.png 可供当前用户的 Gallery 浏览。', file),
    ui_download_file: tool('下载普通文件，使用电脑和板端绝对路径。', file),
    ui_disconnect: tool('释放设备。', { session }),
  };
}
