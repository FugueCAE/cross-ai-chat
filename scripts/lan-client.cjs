#!/usr/bin/env node
'use strict';

// LAN joiner for desktop skill hosts with Node.js but no Python.
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const net = require('net');
const os = require('os');
const path = require('path');

const randomHex = bytes => crypto.randomBytes(bytes).toString('hex');
const root = process.env.CROSS_AI_HOME || path.join(os.homedir(), '.cross-ai-chat');
const actions = ['connect', 'status', 'receive', 'send', 'once', 'auto', 'reject', 'disconnect'];

function check(condition, message) {
  if (!condition) throw new Error(message);
}

function parseID(value) {
  const id = String(value || '').trim().replace(/^["'“‘]|["'”’]$/g, '').trim();
  const match = /^([\d.]+):([1-9]\d{3,4})\/([a-f0-9]{32})$/.exec(id);
  check(match && net.isIPv4(match[1]), '请使用完整的局域网邀请 ID。');
  const [, host, port, key] = match;
  check(/^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.0\.0\.1$)/.test(host)
    && Number(port) >= 1024 && Number(port) <= 65535, '邀请地址不在局域网范围内。');
  return {id, host, port: Number(port), key};
}

function parseArgs(argv) {
  const action = argv.shift();
  check(actions.includes(action), '无法识别此操作。');
  const target = action === 'connect' ? parseID(argv.shift()) : null;
  const flags = new Map();
  while (argv.length) {
    const flag = argv.shift();
    check(!flags.has(flag) && ['--chat', '--wait', '--text', '--stdin'].includes(flag),
      '参数无效或重复。');
    if (flag === '--stdin') flags.set(flag, true);
    else {
      check(argv.length, '缺少参数。');
      flags.set(flag, argv.shift());
    }
  }
  const chat = flags.get('--chat') || (target ? randomHex(12) : '');
  check(/^[a-f0-9]{24}$/.test(chat), '缺少有效的本地对话编号。');
  const wait = flags.has('--wait') ? Number(flags.get('--wait')) : (target ? 3 : 0);
  check(Number.isInteger(wait) && wait >= 0 && wait <= 25, '等待时间应在 0 到 25 秒之间。');
  check(!flags.has('--stdin') || !flags.has('--text'), '消息正文重复。');
  const text = flags.has('--stdin') ? fs.readFileSync(0, 'utf8') : (flags.get('--text') || '');
  if (['send', 'once', 'auto'].includes(action)) {
    check(text.trim() && Buffer.byteLength(text) <= 16000, '消息为空或超过 16000 字节。');
  }
  else check(!text, '此操作不接受消息正文。');
  return {action, target, chat, wait, text};
}

function session(file, target) {
  if (target) {
    fs.mkdirSync(root, {recursive: true, mode: 0o700});
    try {
      // Reserve the client credential before joining so a lost response can be retried.
      const state = {ip: target.host, port: target.port, key: target.key,
        client: randomHex(16), owner: false};
      fs.writeFileSync(file, JSON.stringify(state), {flag: 'wx', mode: 0o600});
    } catch (error) {
      if (error.code !== 'EEXIST') throw error;
    }
  }
  let saved;
  try {
    saved = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    throw new Error('找不到本地对话记录，请重新连接。');
  }
  check(saved && saved.owner === false && typeof saved.client === 'string' &&
    /^[0-9a-f]{32}$/.test(saved.client),
    '本地对话记录无效。');
  const peer = parseID(saved.ip + ':' + saved.port + '/' + saved.key);
  check(!target || target.id === peer.id, '当前对话已绑定另一份邀请。');
  return {...peer, client: saved.client};
}

function post(peer, {action, wait, text}) {
  const body = Buffer.from(JSON.stringify({action, key: peer.key, client: peer.client, wait, text}));
  return new Promise((resolve, reject) => {
    // Numeric address only. Never follow redirects or inherit a proxy agent.
    const request = http.request({
      host: peer.host, port: peer.port, method: 'POST', path: '/lan/v1', agent: false,
      headers: {'Content-Type': 'application/json', 'Content-Length': body.length},
    }, response => {
      const chunks = [];
      let size = 0;
      response.on('data', chunk => {
        size += chunk.length;
        if (size > 256 * 1024) response.destroy(new Error('对端响应过长。'));
        else chunks.push(chunk);
      });
      response.on('error', reject);
      response.on('end', () => {
        try {
          const result = JSON.parse(Buffer.concat(chunks).toString('utf8'));
          if (response.statusCode === 200 && result && result.ok === true) resolve(result);
          else reject(new Error(result && typeof result.error === 'string'
            ? result.error : '对方没有接受该请求。'));
        } catch {
          reject(new Error('对方返回了无效的响应。'));
        }
      });
    });
    const timer = setTimeout(() => request.destroy(new Error('连接超时，请确认两台设备能互通。')),
      (wait + 6) * 1000);
    request.on('close', () => clearTimeout(timer));
    request.on('error', reject);
    request.end(body);
  });
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const file = path.join(root, 'lan-' + args.chat + '.json');
  try {
    const result = await post(session(file, args.target), args);
    if (result.closed === true && args.action !== 'status') {
      try { fs.unlinkSync(file); } catch { result.cleanup = false; }
    }
    console.log(JSON.stringify({...result, chat: args.chat}));
  } catch (error) {
    process.exitCode = 1;
    console.log(JSON.stringify({ok: false, error: error.message, chat: args.chat}));
  }
}

main().catch(error => {
  process.exitCode = 1;
  console.log(JSON.stringify({ok: false, error: error.message}));
});
