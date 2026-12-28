// WebSocket Origin 三态验证（Node 原生 net）：无 Origin / 同源 / 跨源。
import net from 'node:net';
import { parseArgs } from './lib.mjs';

const args = parseArgs({ host: 'localhost', port: '5188', path: '/api/v1/ws?snapshot=false', 'same-origin': 'http://localhost:5188', 'cross-origin': 'http://evil.example' });
const host = String(args.host);
const port = Number(args.port);
const path = String(args.path);

function probe(origin) {
  return new Promise((resolve) => {
    const record = { origin, status: '', accepted: false, hello: false, closeCode: null, error: null };
    const key = Buffer.from(Array.from({ length: 16 }, () => Math.floor(Math.random() * 256))).toString('base64');
    const lines = [
      `GET ${path} HTTP/1.1`,
      `Host: ${host}:${port}`,
      'Upgrade: websocket',
      'Connection: Upgrade',
      `Sec-WebSocket-Key: ${key}`,
      'Sec-WebSocket-Version: 13',
    ];
    if (origin !== null) lines.push(`Origin: ${origin}`);

    const socket = net.createConnection({ host, port });
    let buffer = Buffer.alloc(0);
    let headerDone = false;
    let finished = false;

    const finish = () => {
      if (finished) return;
      finished = true;
      socket.destroy();
      resolve(record);
    };

    const timer = setTimeout(() => {
      record.error = record.error ?? 'timeout';
      finish();
    }, 8000);

    const readFrame = () => {
      if (buffer.length < 2) return;
      const opcode = buffer[0] & 0x0f;
      const masked = (buffer[1] & 0x80) !== 0;
      let length = buffer[1] & 0x7f;
      let index = 2;
      if (length === 126) {
        if (buffer.length < 4) return;
        length = buffer.readUInt16BE(2);
        index = 4;
      } else if (length === 127) {
        if (buffer.length < 10) return;
        length = Number(buffer.readBigUInt64BE(2));
        index = 10;
      }
      if (masked) index += 4;
      if (buffer.length < index + length) return;
      const payload = buffer.subarray(index, index + length);
      buffer = buffer.subarray(index + length);
      if (opcode === 0x1) {
        record.hello = payload.toString('utf8').includes('"hello"');
        clearTimeout(timer);
        finish();
        return;
      }
      if (opcode === 0x8) {
        if (payload.length >= 2) record.closeCode = payload.readUInt16BE(0);
        clearTimeout(timer);
        finish();
        return;
      }
      readFrame();
    };

    socket.on('connect', () => socket.write(`${lines.join('\r\n')}\r\n\r\n`));
    socket.on('data', (chunk) => {
      buffer = Buffer.concat([buffer, chunk]);
      if (!headerDone) {
        const end = buffer.indexOf('\r\n\r\n');
        if (end < 0) return;
        const head = buffer.subarray(0, end).toString('latin1');
        buffer = buffer.subarray(end + 4);
        headerDone = true;
        record.status = head.split('\r\n')[0];
        record.accepted = record.status.includes(' 101');
        if (!record.accepted) {
          readFrame();
          setTimeout(() => {
            clearTimeout(timer);
            finish();
          }, 300);
          return;
        }
      }
      readFrame();
    });
    socket.on('error', (error) => {
      record.error = String(error.message ?? error);
      clearTimeout(timer);
      finish();
    });
    socket.on('close', () => {
      clearTimeout(timer);
      finish();
    });
  });
}

const results = [
  await probe(null),
  await probe(String(args['same-origin'])),
  await probe(String(args['cross-origin'])),
];
console.log(JSON.stringify(results));
