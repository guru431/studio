const fs = require('node:fs');
const path = require('node:path');
let acorn;
try { acorn = require('acorn'); } catch { acorn = require('internal/deps/acorn/acorn/dist/acorn'); }
const fail = [];
const root = path.resolve(process.argv[2]);
const shellDialogs = new Set(['password-reset-dialog', 'refresh-confirm']);
const modules = new Map();
function check(file) {
  const source = fs.readFileSync(file, 'utf8');
  function report(node, reason) { fail.push(path.relative(root,file) + ':' + acorn.getLineInfo(source, node.start).line + ' ' + reason); }
  function visit(node, guarded = false, parent) {
    if (!node || typeof node !== 'object') return;
    if (node.type === 'TryStatement') {
      visit(node.block, guarded || !!node.handler, node);
      visit(node.handler, guarded, node); visit(node.finalizer, guarded, node); return;
    }
    if (!guarded && node.type === 'Identifier' && ['localStorage', 'sessionStorage'].includes(node.name)
        && (parent?.type !== 'Property' || parent.value === node)) report(node, node.name);
    if (node.type === 'BinaryExpression' && ['===','!==','==','!='].includes(node.operator)) {
      for (const [member, value] of [[node.left,node.right],[node.right,node.left]]) {
        if (member?.property?.name === 'message' && typeof value.value === 'string' && /[А-Яа-яЁё]/u.test(value.value)) report(node, 'localized error comparison');
      }
    }
    if (node.type === 'CallExpression' && node.callee.name === 'openDialog') {
      const [host, options] = node.arguments;
      if (host?.object?.name === 'document' && host?.property?.name === 'body') {
        const option = key => options?.properties?.find(p => p.key?.name === key)?.value;
        const id = option('id')?.value;
        if (!id || (!shellDialogs.has(id) && !option('lockSection'))) report(node, 'unscoped dialog ' + (id || ''));
      }
    }
    for (const key in node) {
      if (key === 'start' || key === 'end' || key === 'type') continue;
      const child = node[key];
      if (Array.isArray(child)) { for (const item of child) visit(item,guarded,node); }
      else if (child?.type) visit(child,guarded,node);
    }
  }
  const tree = acorn.parse(source, { ecmaVersion: 'latest', sourceType: 'module' });
  const names = new Set();
  for (const node of tree.body) {
    if (node.type !== 'ExportNamedDeclaration') continue;
    if (node.declaration?.id) names.add(node.declaration.id.name);
    for (const variable of node.declaration?.declarations || []) names.add(variable.id.name);
    for (const spec of node.specifiers) names.add(spec.exported.name);
  }
  modules.set(file, { names, imports: tree.body.filter(n => n.source?.value.startsWith('.')) });
  visit(tree);
}
for (const dir of [root, path.join(root,'js')]) {
  for (const name of fs.readdirSync(dir)) if (name.endsWith('.js') && name !== 'en.js') check(path.join(dir,name));
}
for (const [file, { imports }] of modules) {
  for (const statement of imports) {
    const target = modules.get(path.resolve(path.dirname(file), statement.source.value));
    if (!target) continue;  // Vendor modules export independently of the Studio source tree.
    const { names } = target;
    for (const spec of statement.specifiers || []) {
      const imported = spec.imported?.name || (spec.type === 'ExportSpecifier' ? spec.local.name : null);
      if (imported && !names.has(imported)) fail.push(path.relative(root, file) + ': ' + statement.source.value + ' ' + imported);
    }
  }
}
if (fail.length) { process.stderr.write(fail.join('\n')+'\n'); process.exitCode = 1; }
