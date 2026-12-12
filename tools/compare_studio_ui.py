"""Capture the same synthetic chat in two revisions on the local demo server."""
import argparse
import hashlib
import html
import io
import itertools
import json
import re
import subprocess
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from capture_screenshots import CHAT, PASSWORD, READY, ROOT, capture

MEASURE = """() => {
  const box = document.querySelector('#messages').getBoundingClientRect();
  const labels = [], targets = [];
  for (const n of document.querySelectorAll('#view button, #view .icon-btn, #view .pick-value, #view .chip-name')) {
    const r = n.getBoundingClientRect();
    if (!r.width || !r.height || !n.checkVisibility({visibilityProperty:true, opacityProperty:true})) continue;
    const x = Math.round(r.x + r.width / 2), y = Math.round(r.y + r.height / 2);
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
    let clipped = false;
    for (let p = n.parentElement; p; p = p.parentElement) {
      const b = p.getBoundingClientRect(), style = getComputedStyle(p);
      if ((style.overflowY !== 'visible' && (y < b.top || y >= b.bottom)) ||
          (style.overflowX !== 'visible' && (x < b.left || x >= b.right))) { clipped = true; break; }
    }
    if (clipped) continue;
    const label = n.id || n.getAttribute('aria-label') || n.textContent.trim().slice(0, 40);
    if (n.textContent.trim() && n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).textOverflow === 'ellipsis') labels.push(label);
    if (!n.matches('button,.icon-btn') || n.disabled) continue;
    const hit = document.elementFromPoint(x,y)?.closest('button,.icon-btn');
    targets.push({label, x, y, ok: hit===n, actual: hit?.id || hit?.getAttribute('aria-label') || ''});
  }
  return {height:Math.round(box.height), labels, targets, fonts:getComputedStyle(document.body).fontFamily,
          overflow:document.documentElement.scrollWidth > innerWidth};
}"""


def assets(revision):
    if not revision:
        return {p.relative_to(ROOT / "app/static").as_posix(): p.read_bytes()
                for p in (ROOT / "app/static").rglob("*") if p.suffix in (".js", ".css")}
    archive = subprocess.check_output(["git", "archive", "--format=zip", revision, "app/static"], cwd=ROOT)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        return {name.removeprefix("app/static/"): bundle.read(name)
                for name in bundle.namelist() if name.endswith((".css", ".js"))}


def comparison(browser, live, output, revision):
    builds = [assets(revision), assets(None)]
    metrics = {"browser": browser.version, "before": revision, "hashes": [
        {ext: hashlib.sha256(b"".join(data[k] for k in sorted(data) if k.endswith(ext))).hexdigest()
         for ext in (".css", ".js")} for data in builds], "screens": []}
    document = ['<!doctype html><meta charset="utf-8"><title>До / После</title><style>'
                'body{font:16px system-ui;margin:2em}section{display:flex;gap:1em}article{width:48%}'
                'figure{position:relative;margin:0}img{width:100%;display:block}i{position:absolute;background:green;'
                'width:6px;height:6px;border-radius:50%;transform:translate(-50%,-50%)}i.bad{background:red;width:10px;height:10px}'
                '</style><h1>До / После</h1><a href="metrics.json">Версии, шрифты и хеши</a>'
                '<p>Зелёные точки отмечают попадания по центру кнопок. Красные показывают расхождения.</p>']
    cookies = None
    for (w, h), lang, scale, theme in itertools.product(
            [(320, 568), (390, 844), (667, 375), (1280, 800)], ["ru", "en"], [100, 150], ["dark", "light"]):
        name = f"{w}x{h}-{lang}-{scale}-{theme}"
        document.append(f"<h2>{name}</h2><section>")
        for i, data in enumerate(builds):
            context = browser.new_context(viewport={"width": w, "height": h}, has_touch=w < 760,
                                          is_mobile=w < 760, service_workers="block", color_scheme=theme)
            try:
                def serve(route):
                    if not route.request.url.startswith(live.url + "/"):
                        return route.abort()
                    key = re.sub(r"^/static/(?:v/[^/]+/)?", "", urlparse(route.request.url).path)
                    if key in data:
                        return route.fulfill(body=data[key], content_type="text/css" if key.endswith(".css") else "text/javascript")
                    return route.continue_()
                context.route("**/*", serve)
                context.add_init_script(f"localStorage.setItem('studio-language','{lang}');"
                                        f"localStorage.setItem('studio-font-size','{scale}');")
                if cookies is None:
                    context.request.post(live.url + "/login", form={"login": "owner", "password": PASSWORD})
                    cookies = context.cookies()
                else:
                    context.add_cookies(cookies)
                page = context.new_page()
                page.goto(live.url + "/#/chat/" + CHAT)
                page.wait_for_function(READY)
                page.locator(".msg.assistant").first.wait_for(state="attached")
                page.evaluate("() => document.fonts.ready")
                page.evaluate("theme => {document.documentElement.dataset.theme=theme;"
                              "document.querySelector('#messages').scrollTop=0}", theme)
                page.evaluate("() => new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
                item = page.evaluate(MEASURE)
                file = f"{name}-{i}.png"
                page.screenshot(path=str(output / file), animations="disabled")
                metrics["screens"].append({"file": file, **item})
                dots = "".join(f'<i class="{"" if point["ok"] else "bad"}" title="{html.escape(point["label"])}" '
                               f'style="left:{point["x"]*100/w}%;top:{point["y"]*100/h}%"></i>' for point in item["targets"])
                document.append(f'<article><b>{["До", "После"][i]} · {item["height"]} px</b>'
                                f'<figure><img alt="{name}" src="{file}">{dots}</figure>'
                                f'<p>Обрезанные подписи · {html.escape(", ".join(item["labels"])) or "—"}</p></article>')
            finally:
                context.close()
        document.append("</section>")
    (output / "index.html").write_text("\n".join(document), encoding="utf-8")
    (output / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, help="Git commit containing the earlier CSS and JS")
    parser.add_argument("--output", type=Path, default=ROOT / ".tmp/ui-comparison")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{7,40}", args.before):
        parser.error("supply the previous commit hash")
    capture(args.output, compare=lambda browser, live: comparison(browser, live, args.output, args.before))
