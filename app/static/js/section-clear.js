/* The lock outlives the overlay when another section is opened. */
const locked = new Set();
const handlers = new Map();

export function isSectionLocked(section) {
  return locked.has('*') || locked.has(section);
}

export function onSectionClear(section, clear) {
  if (!handlers.has(section)) handlers.set(section, new Set());
  handlers.get(section).add(clear);
  return () => handlers.get(section).delete(clear);
}

function forget(sections) {
  for (const section of sections) locked.add(section);
  for (const [section, callbacks] of handlers) {
    if (isSectionLocked(section)) for (const clear of callbacks) clear();
  }
}

document.addEventListener('studio-sections-locked', event => forget(event.detail.sections));
document.addEventListener('studio-locked', event => forget(event.detail?.sections || ['*']));
document.addEventListener('studio-signed-out', () => forget(['*']));
document.addEventListener('studio-unlocked', () => locked.clear());
