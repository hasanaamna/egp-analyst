// Inline gen.js, real.js and engine_client.js into index.html to make the single-file offline app.
const fs = require('fs'), path = require('path');
const dir = process.argv[2], out = process.argv[3];
let h = fs.readFileSync(path.join(dir, 'index.html'), 'utf8');
for (const f of ['gen.js', 'real.js', 'engine_client.js']) {
  const tag = `<script src="${f}"></script>`;
  if (!h.includes(tag)) throw new Error('missing ' + tag);
  h = h.replace(tag, () => '<script>\n' + fs.readFileSync(path.join(dir, f), 'utf8') + '\n</script>');
}
fs.writeFileSync(out, h);
console.log('built', out, h.length);
