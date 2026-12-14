// Optional loopback preview. The prototype itself also works directly from index.html.
const { createServer } = require('node:http');
const { readFileSync } = require('node:fs');
const { extname, join } = require('node:path');

const port = 18742;
const address = '127.0.0.1';
const mime = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.png': 'image/png', '.svg': 'image/svg+xml',
  '.woff2': 'font/woff2', '.txt': 'text/plain; charset=utf-8'
};
const routes = [
  'index.html', 'mobile.html', 'review.html', 'styles.css', 'icons.js', 'samples.js',
  'prototype.js', 'analysis.js', 'records.js', 'assets/noto-sans-sc-variable.woff2',
  'assets/FONT-OFL.txt', 'assets/ribbon.svg', 'shots/mobile-evidence.png'
];
for (const view of ['home','consent','result','archive','detail','versions','tasks']) {
  for (const size of ['desktop','mobile']) routes.push('shots/'+size+'-'+view+'.png');
}
// Preload only the reviewed public files. No filesystem path is derived from a request.
const files = new Map(routes.map(name => ['/'+name, {
  type: mime[extname(name)], body: readFileSync(join(__dirname,name))
}]));
files.set('/', files.get('/index.html'));
createServer((req,res)=>{
  res.setHeader('X-Content-Type-Options','nosniff');
  res.setHeader('Cache-Control','no-store');
  res.setHeader('Referrer-Policy','no-referrer');
  res.setHeader('Content-Security-Policy',"frame-ancestors 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'");
  if (req.headers.host!==address+':'+port) return res.writeHead(400).end();
  if (req.method!=='GET' && req.method!=='HEAD') return res.writeHead(405,{Allow:'GET, HEAD'}).end();
  const file = files.get(req.url.split('?')[0]);
  if (!file) return res.writeHead(404).end();
  res.writeHead(200,{'Content-Type':file.type,'Content-Length':file.body.length});
  res.end(req.method==='HEAD'?undefined:file.body);
}).listen(port,address,()=>console.log('DocPilot · http://'+address+':'+port+'/'));
