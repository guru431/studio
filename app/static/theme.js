/* Тема и акцент до первой отрисовки: последние выбранные, из localStorage. Значения профиля (/api/me)
 * потом ставит appearance.js, и они главнее. Шрифт, масштаб и плотность — настройки этого устройства, только
 * отсюда и из «Настройки → Оформление». Скрипт обычный, не модуль: исполняется сразу, в <head>. */
(function () {
  var theme = 'dark';
  try {
    var savedTheme = localStorage.getItem('studio-theme');
    if (savedTheme === 'light' || savedTheme === 'auto') theme = savedTheme;
    var accent = localStorage.getItem('studio-accent');     // ACCENTS в appearance.js; оранжевый — без атрибута
    if (accent === 'blue' || accent === 'violet' || accent === 'rose') document.documentElement.dataset.accent = accent;
    if (localStorage.getItem('studio-density') === 'compact') document.documentElement.dataset.density = 'compact';
    if (localStorage.getItem('studio-border') === 'more') document.documentElement.dataset.border = 'more';
    var feed = localStorage.getItem('studio-feed-width');     // FEED_WIDTHS в appearance.js; обычная — без атрибута
    if (feed === 'wide' || feed === 'full') document.documentElement.dataset.feed = feed;
    var font = Number(localStorage.getItem('studio-font-size')) || 100;
    var scale = Number(localStorage.getItem('studio-ui-scale')) || 100;
    // сенсорный экран: мельче 75% цели касания и текст становятся неразличимы (appearance.js — тот же предел)
    if (scale < 75 && window.matchMedia && matchMedia('(pointer: coarse)').matches) scale = 75;
    if (font >= 85 && font <= 150) document.documentElement.style.setProperty('--font-scale', font / 100);
    if ([50, 55, 60, 65, 70, 75, 80, 85, 90, 95, 100].indexOf(scale) !== -1) {
      document.documentElement.style.setProperty('--ui-scale', scale / 100);
      document.documentElement.style.zoom = String(scale / 100);
    }
  } catch (e) {
    // Хранилище закрыто (приватный режим) — действует тема по умолчанию.
  }
  if (theme !== 'auto') {
    document.documentElement.dataset.theme = theme;
    // До ответа профиля строка состояния и подсветка кода следуют локальному выбору темы.
    var color = theme === 'dark' ? '#1b1b1b' : '#fbfaf7';
    document.querySelectorAll('meta[name="theme-color"]').forEach(function (meta) { meta.content = color; });
    var paper = document.getElementById('hl-paper'), graphite = document.getElementById('hl-graphite');
    if (paper) paper.media = theme === 'light' ? 'all' : 'not all';
    if (graphite) graphite.media = theme === 'dark' ? 'all' : 'not all';
  }
  // Start the shell and selected section in parallel, before their import waterfall.
  // This downloads public modules; it does not execute the section or read its API.
  var script = document.currentScript;
  if (script && script.dataset.modulePreloads) {
    try {
      var modules = JSON.parse(script.dataset.modulePreloads);
      var section = /^#\/([a-z]+)/.exec(location.hash);
      var selected = section ? section[1] : 'chat';
      var loaded = new Set();
      script.preloadSection = function (name) {
        var paths = modules.shell.concat(Array.isArray(modules[name]) ? modules[name] : []);
        if (name === 'code' && /^#\/code\/\d+\/[a-f0-9]{16}\/[a-f0-9-]{36}(?:\?|$)/.test(location.hash)) {
          paths = paths.concat(modules['code-chat']);
        }
        paths.forEach(function (path) {
          if (loaded.has(path)) return;
          loaded.add(path);
          var link = document.createElement('link');
          link.rel = 'modulepreload';
          link.href = new URL(path, script.src).href;
          link.crossOrigin = 'anonymous';
          document.head.append(link);
        });
        if (paths.indexOf('js/markdown.js') !== -1) {
          modules.markdown.forEach(function (path) {
            if (loaded.has(path)) return;
            loaded.add(path);
            var link = document.createElement('link');
            link.rel = 'preload';
            link.as = 'script';
            link.crossOrigin = 'anonymous';
            link.href = new URL(path, script.src).href;
            document.head.append(link);
          });
        }
      };
      script.preloadSection(selected);
      delete script.dataset.modulePreloads;
    } catch (e) {
      // An unavailable preload hint must never prevent the normal module loader.
    }
  }
})();
