// 用正确的 Python 解释器执行 Python 侧命令（避免 npm 脚本里的解释器歧义）
import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..');
const PYTHON = process.env.PYTHON || 'python';

const cmd = process.argv[2] || 'service';
const extra = process.argv.slice(3);

const target = {
  service: ['py/service.py', ...(extra.length ? extra : ['--port', process.env.PY_PORT || '8701'])],
  pipeline: ['py/pipeline.py', ...extra],
  test: ['-m', 'unittest', 'discover', '-s', 'py/tests', '-t', 'py', '-v'],
}[cmd];

if (!target) {
  console.error(`未知命令: ${cmd}`);
  process.exit(2);
}

const child = spawn(PYTHON, target, {
  cwd: ROOT,
  stdio: 'inherit',          // 不用管道，避免受限环境下的 EPERM
  windowsHide: true,
  env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
});

child.on('exit', (code) => process.exit(code ?? 0));
child.on('error', (e) => {
  console.error('无法启动 Python：', e.message);
  console.error('请设置环境变量 PYTHON 指向带有 numpy 的解释器。');
  process.exit(1);
});
