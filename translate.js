/* Русские описания товаров ARCHIVE.P.
 * Запуск на GitHub (после ru.js):  node translate.js prices.json
 *  1) приводит корейское описание в порядок: убирает «ARCHIVE.P |», ставит пробелы после точек,
 *     отрезает оборванный хвост «...» до последнего целого предложения;
 *  2) переводит его на русский (поле rd в prices.json, rt в details/<номер>.json);
 *  3) имена и группировки подставляет заранее из словаря ru.js — «Работяги», Чхонлян, «Большие шишки»…
 * Готовые переводы хранятся в tr_cache.json, поэтому каждый текст переводится один раз.
 * Если для текста есть ручной перевод в desc_ru.json — берётся он, Google не нужен.
 * Если переводчик недоступен, остаётся корейский текст — магазин покажет его.
 */
const fs = require("fs");
const vm = require("vm");
vm.runInThisContext(fs.readFileSync(__dirname + "/ru.js", "utf8"));   // даёт словарь RU

const NAMES = RU.filter(([k, v]) => /[가-힣]/.test(k) && /^[«A-ZА-ЯЁ]/.test(v) && k !== "크루")
  .sort((a, b) => b[0].length - a[0].length);
const CACHE_FILE = "tr_cache.json";
const NAMES_V = "n2|";   // меняется, когда правим имена — тогда описания переводятся заново с новыми именами
const sleep = ms => new Promise(r => setTimeout(r, ms));

function tidy(s) {
  s = String(s || "").replace(/^\s*ARCHIVE\.?\s*P\s*[|:\-]\s*/i, "").replace(/\s+/g, " ").trim();
  s = s.replace(/([가-힣][.!?])(?=[^\s.!?…])/g, "$1 ");   // «입니다.독자분들» → «입니다. 독자분들»
  if (/(\.\.\.|…)$/.test(s)) {   // описание обрезано сайтом — оставляем только целые предложения
    const body = s.replace(/(\.\.\.|…)$/, "");
    const cut = Math.max(...["다.", "요.", "!", "?", "죠."].map(e => body.lastIndexOf(e)));
    s = cut > 20 ? body.slice(0, cut + (body[cut + 1] === "." ? 2 : 1)).trim() : body.trim() + "…";
  }
  return s;
}

function prepare(s) {   // имена — сразу по-русски, чтобы переводчик их не исказил
  for (const [k, v] of NAMES) s = s.split(k).join(" " + v);   // частица (의, 를…) остаётся прилепленной к имени
  return s.replace(/ {2,}/g, " ").replace(/ ([.,!?)])/g, "$1").trim();
}

async function translate(text) {
  const url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=ko&tl=ru&dt=t&q=" + encodeURIComponent(text);
  const r = await fetch(url, { signal: AbortSignal.timeout(15000) });
  if (!r.ok) throw new Error("HTTP " + r.status);
  const j = await r.json();
  return (j[0] || []).map(x => x[0]).join("").replace(/\s+([.,!?])/g, "$1").trim();
}

(async () => {
  const file = process.argv[2] || "prices.json";
  const data = JSON.parse(fs.readFileSync(file, "utf8"));
  let manual = {};   // ручной перевод (desc_ru.json) — главнее машинного
  try { manual = JSON.parse(fs.readFileSync("desc_ru.json", "utf8")); } catch {}
  let cache = {};
  try { cache = JSON.parse(fs.readFileSync(CACHE_FILE, "utf8")); } catch {}

  const jobs = [];   // [исходный текст, куда записать]
  for (const [id, p] of Object.entries(data.products || {})) {
    const d = tidy(p.d);
    if (d.length >= 10) jobs.push([d, ru => { p.rd = ru; }]); else delete p.rd;
    const path = `details/${id}.json`;
    if (p.dt && fs.existsSync(path)) {
      const det = JSON.parse(fs.readFileSync(path, "utf8"));
      const t = /수량증가|장바구니|총 상품금액/.test(det.text || "") ? "" : tidy(det.text);
      if (t.length >= 15 && t !== d) jobs.push([t, ru => {
        if (det.rt !== ru) { det.rt = ru; fs.writeFileSync(path, JSON.stringify(det)); }
      }]);
    }
  }

  let done = 0, fresh = 0, fails = 0, hand = 0;
  for (const [text, put] of jobs) {
    if (text in manual) { if (manual[text]) { put(manual[text]); done++; } hand++; continue; }
    const key = NAMES_V + text;
    let ru = cache[key];
    if (!ru && fails < 5 && fresh < 600) {
      try {
        ru = await translate(prepare(text).slice(0, 4500));
        if (ru) { cache[key] = ru; fresh++; fails = 0; }
        await sleep(250);
      } catch (e) { fails++; console.log("переводчик не ответил:", e.message); await sleep(2000); }
    }
    if (ru) { put(ru); done++; }
  }
  fs.writeFileSync(file, JSON.stringify(data));
  for (const k of Object.keys(cache)) if (!k.startsWith(NAMES_V)) delete cache[k];   // старые переводы со старыми именами больше не нужны
  fs.writeFileSync(CACHE_FILE, JSON.stringify(cache));
  console.log(`Русские описания: ${done} из ${jobs.length} (ручной перевод ${hand}, новых машинных ${fresh})`);
})();
