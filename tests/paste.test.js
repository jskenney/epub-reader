// Reading pasted text (E-53): pasting onto the reader opens what was pasted as a new document, as HTML, Markdown or text.
const test = require('node:test');
const assert = require('node:assert/strict');
const h = require('./helpers');

test.afterEach(h.closePages);
test.after(h.close);

const src = require('node:fs').readFileSync(require('node:path').join(__dirname, '..', 'index.html'), 'utf8');
const fnFrom = name => { const i = src.indexOf(`function ${name}(`), j = src.indexOf('\n}\n', i) + 3; return new Function(src.slice(i, j) + `; return ${name};`)(); };

test('what was pasted is read as HTML, Markdown or text by what it looks like (E-53)', () => {
  const pastedKind = fnFrom('pastedKind');
  const kind = (plain, html = '') => pastedKind(plain, html)[0];
  // An HTML page's source, copied as text.
  assert.equal(kind('<!doctype html><html><body><p>x</p></body></html>'), 'html');
  assert.equal(kind('<h1>Title</h1>\n<p>One paragraph.</p>'), 'html');
  // Markdown's marks.
  assert.equal(kind('# A heading\n\nSome text.'), 'markdown');
  assert.equal(kind('Text with a [link](https://example.com) and **bold** words.'), 'markdown');
  assert.equal(kind('Intro\n\n```js\nlet x = 1;\n```\n'), 'markdown');
  assert.equal(kind('- one\n- two\n- three'), 'markdown');
  // A web page's selection: its rich HTML, when the text has no Markdown.
  assert.equal(kind('Hello world. A second sentence.', '<p>Hello <strong>world</strong>.</p><p>A second sentence.</p>'), 'html');
  // A code editor's coloured copy is divs and spans around plain text: read as the text.
  assert.equal(kind('let a = 1;\nlet b = 2;', '<div style="color:#000"><div><span style="color:#00f">let</span> a = 1;</div></div>'), 'text');
  // Plain prose.
  assert.equal(kind('Just a few lines.\nOf ordinary text.'), 'text');
  // Markdown wins over the rich HTML that comes with it (a Markdown file copied from an editor).
  assert.equal(kind('# Notes\n\n- a\n- b', '<div><span># Notes</span></div>'), 'markdown');
});

test('a pasted document is named by its first heading or line, with its kind\'s extension (E-53)', () => {
  const pastedName = fnFrom('pastedName');
  assert.equal(pastedName('markdown', '# Trip notes\n\nDay one.'), 'Trip notes.md');
  assert.equal(pastedName('text', '\n\n  First line here\nsecond'), 'First line here.txt');
  // (HTML's names are read with the browser's parser: the page test below checks one.)
  assert.equal(pastedName('text', '   '), 'Pasted text.txt');
  assert.ok(pastedName('text', 'word '.repeat(40)).length <= 64);
  assert.equal(pastedName('text', 'a/b\\c:d'), 'a b c d.txt');
});

const paste = (page, plain, html = '', target = 'body') => page.evaluate(([plain, html, target]) => {
  const dt = new DataTransfer();
  if (plain) dt.setData('text/plain', plain);
  if (html) dt.setData('text/html', html);
  document.querySelector(target).dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
}, [plain, html, target]);

test('pasting onto the reader opens Markdown, an HTML page\'s source, a web page\'s selection and plain text as documents; pasting into the search box doesn\'t (E-53)', async () => {
  const page = await h.newPage();
  await h.openReader(page, `${h.READER}?book=books/stats-words.txt`);
  const frameHas = sel => h.inFrame(page, (doc, s) => !!doc.querySelector(s), sel);
  const opened = async (title, sel) => {
    assert.ok(await h.waitFor(async () => (await h.title(page)) === title, 10000), `title ${title}, got ${await h.title(page)}`);
    if (sel) assert.ok(await h.waitFor(() => frameHas(sel), 5000), `${title}: ${sel}`);
  };
  // Over a book opened another way: asked first, in a dialog; Cancel keeps the book.
  const md = '# Pasted notes\n\nSome *emphasis* and a [link](https://example.com).\n\n- one\n- two\n';
  await paste(page, md);
  await page.waitForSelector('#pasteDialog[open]', { timeout: 5000 });
  assert.match(await page.textContent('#pasteWhat'), /Stats|stats/);
  await page.click('#pasteCancel');
  await page.waitForTimeout(500);
  assert.equal(await page.isVisible('#pasteDialog'), false);
  assert.notEqual(await h.title(page), 'Pasted notes');
  await paste(page, md);
  await page.waitForSelector('#pasteDialog[open]', { timeout: 5000 });
  await page.click('#pasteOpen');
  await opened('Pasted notes', 'h1 + p em');
  // Over pasted text: not asked.
  await paste(page, '<!doctype html><html><head><title>Source page</title></head><body><h2>From source</h2><p>Body text.</p></body></html>');
  await opened('Source page', 'h2');
  assert.equal(await page.isVisible('#pasteDialog'), false);
  await paste(page, 'A selection. With bold text.', '<html><body><!--StartFragment--><p>A selection. With <b>bold</b> text.</p><!--EndFragment--></body></html>');
  await opened('A selection. With bold text.', 'p b');
  await paste(page, 'Plain words only.\nA second line.');
  await opened('Plain words only.');
  // In the search box, a paste is the search box's.
  await page.fill('#searchBox', '');
  await paste(page, '# Not opened\n\ntext', '', '#searchBox');
  await page.waitForTimeout(800);
  assert.equal(await h.title(page), 'Plain words only.');
  await page.close();
});

test('pasting over the built-in sample book opens at once (E-53)', async () => {
  const page = await h.newPage();
  await h.openReader(page);   // (the reader's own folder has no default book: the built-in sample)
  await paste(page, 'Plain words over the sample.');
  assert.ok(await h.waitFor(async () => (await h.title(page)) === 'Plain words over the sample.', 10000));
  assert.equal(await page.isVisible('#pasteDialog'), false);
  await page.close();
});
