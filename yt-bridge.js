// LiveAsaan YouTube bridge: local plain-RTMP -> egress proxy CONNECT -> a.rtmp.youtube.com:1935
// Needed because this server's direct outbound TCP is reset; only the HTTP egress proxy works.
const net = require('net');
const HOST = 'a.rtmp.youtube.com';
const PORT = 1935;
const LOCAL_PORT = 19351;
const proxy = new URL(process.env.https_proxy || process.env.HTTPS_PROXY || '');

const server = net.createServer((client) => {
  const ps = net.connect(Number(proxy.port), proxy.hostname, () => {
    let auth = '';
    if (proxy.username) {
      auth = 'Proxy-Authorization: Basic ' +
        Buffer.from(decodeURIComponent(proxy.username) + ':' + decodeURIComponent(proxy.password)).toString('base64') + '\r\n';
    }
    ps.write('CONNECT ' + HOST + ':' + PORT + ' HTTP/1.1\r\nHost: ' + HOST + ':' + PORT + '\r\n' + auth + '\r\n');
  });
  let buf = Buffer.alloc(0);
  let done = false;
  ps.on('data', (chunk) => {
    if (done) return;
    buf = Buffer.concat([buf, chunk]);
    const idx = buf.indexOf('\r\n\r\n');
    if (idx === -1) return;
    const head = buf.slice(0, idx).toString();
    console.log('proxy CONNECT status:', head.split('\r\n')[0]);
    if (!/ 200/.test(head)) { client.destroy(); ps.destroy(); return; }
    done = true;
    ps.removeAllListeners('data');
    const rest = buf.slice(idx + 4);
    if (rest.length) client.write(rest);
    client.pipe(ps);
    ps.pipe(client);
    const die = () => { client.destroy(); ps.destroy(); };
    client.on('error', die); ps.on('error', die);
    client.on('close', die); ps.on('close', die);
  });
  ps.on('error', (e) => { console.log('proxy err:', e.message); client.destroy(); });
});
server.listen(LOCAL_PORT, '127.0.0.1', () => {
  console.log('yt-bridge ready on 127.0.0.1:' + LOCAL_PORT);
});
