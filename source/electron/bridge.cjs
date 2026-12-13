const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');

class PythonBridge {
  constructor(command, args, options) {
    this.sequence = 0;
    this.pending = new Map();
    this.process = spawn(command, [...args, '--bridge'], { ...options, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] });
    this.error = '';
    this.process.stderr.on('data', chunk => { this.error = (this.error + chunk.toString('utf8')).slice(-3000); });
    createInterface({ input: this.process.stdout }).on('line', line => {
      let message;
      try { message = JSON.parse(line); } catch { return; }
      const promise = this.pending.get(message.id);
      if (!promise) return;
      clearTimeout(promise.timer); this.pending.delete(message.id);
      if (message.ok) promise.resolve(message.data); else promise.reject(new Error(message.error));
    });
    this.process.on('error', error => this.rejectAll(error));
    this.process.on('exit', () => this.rejectAll(new Error('Служба AgentBox завершилась. ' + this.error)));
    this.process.stdin.on('error', error => this.rejectAll(error));
  }
  rejectAll(error) {
    for (const item of this.pending.values()) { clearTimeout(item.timer); item.reject(error); }
    this.pending.clear();
  }
  call(action, payload = {}) {
    if (this.process.exitCode !== null || this.process.killed) return Promise.reject(new Error('Служба AgentBox недоступна'));
    const id = ++this.sequence;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error('Служба AgentBox не ответила вовремя')); }, 20000);
      this.pending.set(id, { resolve, reject, timer });
      this.process.stdin.write(JSON.stringify({ id, action, payload }) + '\n');
    });
  }
  close() { this.process.stdin.end(); }
}
module.exports = { PythonBridge };
