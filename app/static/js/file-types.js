// Расширение показывается как в имени файла, для выбора значка и языка регистр не важен.
export function fileExtension(name) {
  const dot = name.lastIndexOf('.');
  return dot > 0 ? name.slice(dot + 1) : '';
}

const FORMATS = [
  ['python py pyw pyi', 'file-python', 'python'],
  ['javascript js jsx mjs cjs', 'file-script', 'javascript'],
  ['typescript ts tsx mts cts', 'file-typescript', 'typescript'],
  ['powershell ps1 psm1 psd1', 'file-terminal', 'powershell'],
  ['shell sh bash zsh', 'code', 'bash'],
  ['batch cmd bat', 'file-binary', 'dos'],
  ['markdown md markdown mdown', 'file-markdown', 'markdown'],
  ['json json jsonc jsonl ipynb', 'file-braces', 'json'],
  ['yaml yaml yml', 'list', 'yaml'],
  ['config ini cfg conf toml env', 'sliders', 'ini'],
  ['markup html htm xml svg xsl', 'file-code', 'xml'],
  ['style css scss less', 'file-style', null],
  ['sql sql', 'file-database', 'sql'],
  ['source c h cc cpp hpp cs go java kt lua php rb rs swift pl r vb', 'file-code', null],
  ['text txt log rst', 'text', null],
  ['pdf pdf', 'file-pdf', null],
  ['document doc docx odt rtf', 'changes', null],
  ['spreadsheet csv tsv xls xlsx ods', 'file-table', null],
  ['presentation ppt pptx odp', 'owui', null],
  ['image png jpg jpeg webp gif bmp ico avif heic tif tiff', 'photo', null],
  ['audio wav mp3 ogg flac m4a aac', 'speech', null],
  ['video mp4 webm mov mkv avi m4v', 'video', null],
  ['archive zip gz bz2 xz tgz tar 7z rar', 'file-archive', null],
  ['executable exe msi dll so bin', 'file-binary', null],
];

const formats = new Map(FORMATS.flatMap(([extensions, icon, language]) => {
  const [kind, ...keys] = extensions.split(' ');
  return keys.map((key) => [key, { kind, icon, language }]);
}));
const languages = {
  css: 'css', scss: 'scss', less: 'less', c: 'c', h: 'c', cc: 'cpp', cpp: 'cpp', hpp: 'cpp',
  cs: 'csharp', go: 'go', java: 'java', kt: 'kotlin', lua: 'lua', php: 'php',
  rb: 'ruby', rs: 'rust', swift: 'swift', pl: 'perl', r: 'r', vb: 'vbnet',
};
for (const [ext, language] of Object.entries(languages)) {
  formats.set(ext, { ...formats.get(ext), language });
}
const generic = { kind: 'generic', icon: 'file', language: null };
const git = { kind: 'git', icon: 'branch', language: null };
const make = { kind: 'shell', icon: 'code', language: 'makefile' };
const docker = { kind: 'config', icon: 'sliders', language: 'dockerfile' };

export function fileFormat(name) {
  const lower = name.toLowerCase();
  if (/^\.git(?:ignore|attributes|modules)$/.test(lower)) return git;
  if (lower === 'makefile') return make;
  if (/^dockerfile(?:\.|$)/.test(lower)) return docker;
  if (/^\.env(?:\.|$)/.test(lower)) return formats.get('env');
  return formats.get(fileExtension(lower)) || generic;
}
