// The mockups' theme() and cover(), run as they are, for test_theme.py:
// prints design_reference.json. From the repo root, with node:
//
//   node launcher/tests/design_reference.js > launcher/tests/design_reference.json
//
// The functions come out of docs/design/G-Home.dc.html, between its
// THEME-START/END and COVER-START/END markers.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.join(__dirname, '..', '..', 'docs', 'design', 'G-Home.dc.html'), 'utf8');
const theme = src.match(/  \/\/ THEME-START[\s\S]*?\/\/ THEME-END\n/)[0];
const cover = src.match(/  \/\/ COVER-START[\s\S]*?\/\/ COVER-END\n/)[0];
const Mockup = new Function(`return class { ${theme}\n${cover} };`)();
const m = new Mockup();
// The mockups' own games (their ids are the names, lowercased and dashed),
// a dev cart, the supervisor's hex ids, and ids that aren't plain ASCII:
// the hash runs over UTF-16 code units, a lone surrogate too.
const ids = ['breakout', 'planetoid', 'snowline', 'mansion', 'pathfinder', 'exolon', 'pixelcrypt',
  'sub-strike', 'unit-4', 'blocks4', 'columns', 'probe.wasc', 'hang.wasc', '3f9a0c12d4e5b6a7',
  'a1', '', 'Ünïcödé', 'game 🎮', 'bad\ud800name'];
const out = { theme: {}, covers: [] };
for (const mode of ['light', 'dark']) out.theme[mode] = m.theme('graphite', mode);
for (const id of ids) out.covers.push({ id, ...m.cover(id) });
process.stdout.write(JSON.stringify(out, null, 1) + '\n');
