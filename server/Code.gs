/**
 * Бот магазина ARCHIVE.P на Google Apps Script.
 *
 *  Два бота:
 *   • бот магазина (BOT_TOKEN) — для покупателей: заказы, «Мои заказы», слежка, новинки, вопросы продавцу;
 *   • служебный бот (ADMIN_BOT_TOKEN) — только для продавцов: новые заказы, сообщения покупателей,
 *     кнопка «Заказы» открывает админку (admin.html), где меняются статусы.
 *  Покупатель видит только «Продавец · заказ №…», аккаунты продавцов скрыты.
 *
 *  • doPost       — запросы магазина и админки (каждый проверяется подписью Telegram);
 *  • poll         — раз в минуту читает сообщения обоим ботам;
 *  • checkCatalog — раз в час: новинки, подешевело, снова в наличии.
 *
 *  Третий бот — магазин BFG GROUP (BFG_BOT_TOKEN): свои товары, каталог правится в админке (раздел «Товары»),
 *  заказы попадают в общий список с меткой «Наши товары». Фото товаров хранятся в Google Drive.
 *
 * Script properties: BOT_TOKEN, ADMIN_BOT_TOKEN, BFG_BOT_TOKEN, ADMIN_IDS (id продавцов через запятую).
 * После изменения свойств — запустить setup. После изменения кода — Deploy → Manage deployments → ✏️ → New version.
 */

const PAGES = 'https://dow729262.github.io/Krw-app/';
const SHIP_NAMES = { ozon: 'Ozon', ym: 'Яндекс Маркет', post: 'Почта России', cdek: 'СДЭК' };
const STATUS = {
  new:    { name: 'Принят',            icon: '🆕' },
  paid:   { name: 'Оплачен',           icon: '💳' },
  bought: { name: 'Выкуплен в Корее',  icon: '🇰🇷' },
  make:   { name: 'Изготавливается',   icon: '🛠' },
  sent:   { name: 'Отправлен',         icon: '📦' },
  done:   { name: 'Доставлен',         icon: '✅' },
  cancel: { name: 'Отменён',           icon: '❌' },
};
const NEW_LIMIT = 8;
const HELP =
  'Я бот магазина <b>ARCHIVE.P</b>.\n\n' +
  '🛍 Заказ: откройте магазин (кнопка «Закупиться» или «🛍 Shop»), соберите корзину и нажмите «Оформить заказ». ' +
  'Заказу дадут номер, а статус я буду присылать сюда. Все заказы — в магазине, в разделе «Мои заказы».\n' +
  '🆕 Присылаю новинки (выключить или включить — /new).\n' +
  '🔔 Слежу за товарами: напишу, когда товар подешевеет или снова появится в наличии. ' +
  'В магазине откройте товар и нажмите «Следить», или пришлите мне ссылку на товар с archivep.kr.\n\n' +
  '/list — за чем я слежу\n/new — новинки вкл/выкл\n/stop — отписаться от всего';

// ───────────────────────── настройка ─────────────────────────
function setup() {
  if (!prop('BOT_TOKEN')) throw new Error('Добавьте BOT_TOKEN в Script properties');
  if (!admins().length) throw new Error('Добавьте ADMIN_IDS (ваши id через запятую) в Script properties');
  tg('deleteWebhook', { drop_pending_updates: false });
  setProp('BOT_NAME', tg('getMe', {}).username);
  let adminNote = 'служебного бота нет — заказы приходят в бот магазина';
  if (prop('ADMIN_BOT_TOKEN')) {
    tgA('deleteWebhook', { drop_pending_updates: false });
    const a = tgA('getMe', {});
    if (!a) throw new Error('ADMIN_BOT_TOKEN не подошёл — проверьте токен служебного бота');
    setProp('ADMIN_BOT_NAME', a.username);
    tgA('setMyCommands', { commands: [{ command: 'start', description: 'Открыть админку' }, { command: 'orders', description: 'Последние заказы' }] });
    admins().forEach(id => setAdminMenu(id));
    adminNote = 'служебный бот @' + a.username;
  }
  let bfgNote = '';
  if (prop('BFG_BOT_TOKEN')) {
    tgB('deleteWebhook', { drop_pending_updates: false });
    const b = tgB('getMe', {});
    if (!b) throw new Error('BFG_BOT_TOKEN не подошёл — проверьте токен бота BFG GROUP');
    setProp('BFG_BOT_NAME', b.username);
    tgB('setMyCommands', { commands: [{ command: 'start', description: 'Открыть магазин' }] });
    tgB('setChatMenuButton', { menu_button: { type: 'web_app', text: 'Магазин', web_app: { url: bfgUrl() } } });
    bfgFolder();                                   // заодно спросит доступ к Google Drive для фото товаров
    bfgNote = ', магазин BFG @' + b.username;
  }
  ScriptApp.getProjectTriggers().forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('poll').timeBased().everyMinutes(1).create();
  ScriptApp.newTrigger('checkCatalog').timeBased().everyHours(1).create();
  console.log(`Готово: бот @${prop('BOT_NAME')}, ${adminNote}${bfgNote}, продавцы: ${admins().join(', ')}`);
}

// ───────────────────────── запросы магазина и админки ─────────────────────────
function doPost(e) {
  try {
    const body = JSON.parse(e.postData.contents);
    const act = body.action || 'order';
    if (act === 'bfg_catalog') return out({ ok: true, catalog: bfgCatalog() });
    if (act === 'bfg_order') {
      const user = checkInitData(body.initData || '', prop('BFG_BOT_TOKEN'));
      if (!user) return out({ ok: false, error: 'Не удалось проверить Telegram. Откройте магазин из бота заново.' });
      const r = createBfgOrder(user, body);
      return out(r.code ? { ok: true, code: r.code, total: r.total, pay: r.pay } : { ok: false, error: r.error });
    }
    if (act === 'bfg_my') {
      const user = checkInitData(body.initData || '', prop('BFG_BOT_TOKEN'));
      if (!user) return out({ ok: false, error: 'Не удалось проверить Telegram. Откройте магазин из бота заново.' });
      return out({ ok: true, orders: (getChat(user.id, 'bfg').orders || []).slice().reverse().map(getOrder).filter(Boolean).map(o => publicView(o)) });
    }
    if (act === 'order' || act === 'my') {
      const user = checkInitData(body.initData || '', prop('BOT_TOKEN'));
      if (!user) return out({ ok: false, error: 'Не удалось проверить Telegram. Откройте магазин из бота заново.' });
      if (act === 'my') return out({ ok: true, orders: userOrders(user.id).map(o => publicView(o)) });
      const code = createOrder(user, body);
      return out(code ? { ok: true, code } : { ok: false, error: 'Заполните доставку и адрес' });
    }
    const admin = checkAdmin(body.initData || '');
    if (!admin) return out({ ok: false, error: 'Нет доступа' });
    if (act === 'admin_list') return out({ ok: true, orders: allOrders().map(o => adminView(o)), statuses: STATUS });
    if (act === 'admin_bfg_save') {
      const cat = cleanCatalog(body.catalog);
      if (!cat) return out({ ok: false, error: 'Каталог не сохранился: проверьте названия и цены' });
      const before = bfgCatalog();
      saveBfgCatalog(cat);
      const sent = announceNew(before, cat);
      return out({ ok: true, catalog: cat, announced: sent });
    }
    if (act === 'admin_bfg_photo') {
      const url = savePhoto(String(body.data || ''), String(body.name || 'photo'));
      return out(url ? { ok: true, url } : { ok: false, error: 'Фото не загрузилось' });
    }
    if (act === 'admin_set') {
      const o = getOrder(body.code);
      if (!o || !STATUS[body.status]) return out({ ok: false, error: 'Заказ не найден' });
      setStatus(o, body.status, String(body.track || '').trim().slice(0, 80), String(body.comment || '').trim().slice(0, 500), admin, body.notify !== false);
      return out({ ok: true, order: adminView(o) });
    }
    if (act === 'admin_msg') {
      const o = getOrder(body.code), text = String(body.text || '').trim().slice(0, 2000);
      if (!o || !text) return out({ ok: false, error: 'Пустое сообщение' });
      const ok = sendO(o, `💬 <b>Продавец · заказ №${o.code}:</b>\n${esc(text)}`);
      logHist(o, { m: text, by: shortName(admin) }); saveOrder(o);
      return out(ok ? { ok: true, order: adminView(o) } : { ok: false, error: 'Покупатель заблокировал бота' });
    }
    if (act === 'admin_note') {
      // внутренняя заметка продавцов: покупатель её не видит (publicView её не отдаёт)
      const o = getOrder(body.code);
      if (!o) return out({ ok: false, error: 'Заказ не найден' });
      const text = String(body.text || '').trim().slice(0, 1000);
      o.note = text ? { text, by: shortName(admin), t: now() } : undefined;
      saveOrder(o);
      return out({ ok: true, order: adminView(o) });
    }
    return out({ ok: false, error: 'Неизвестное действие' });
  } catch (err) {
    console.error(err);
    return out({ ok: false, error: 'Ошибка сервера, попробуйте ещё раз' });
  }
}
function doGet() { return out({ ok: true, service: 'ARCHIVE.P orders' }); }

// ───────────────────────── заказы ─────────────────────────
function createOrder(user, body) {
  const items = (body.i || []).slice(0, 60).map(x => [String(x[0]), String(x[1] || '').slice(0, 80), Math.max(1, Math.min(99, parseInt(x[2], 10) || 1))]);
  const ship = SHIP_NAMES[body.s];
  const addr = String(body.a || '').trim().slice(0, 600);
  if (!items.length || !ship || addr.length < 5) return null;
  const cat = catalog();
  const code = nextNumber();
  const o = { code, chat: user.id, user: { id: user.id, first_name: user.first_name, last_name: user.last_name, username: user.username },
              ship, addr, t: now(), status: 'new', track: '', hist: [{ t: now(), s: 'new' }] };
  fillLines(o, items, cat);
  saveOrder(o);
  const chat = getChat(user.id); chat.order = code; chat.orders = (chat.orders || []).concat(code).slice(-50); saveChat(user.id, chat);
  const text = orderText(o);
  toAdmins(`🧾 <b>Новый заказ №${code}</b>\nПокупатель: ${who(o.user)}\n\n${text}\n\n` +
    '↩️ Ответьте на это сообщение (свайп влево), чтобы написать покупателю. Он увидит только номер заказа.', adminOpenKb(code));
  send(user.id, `✅ <b>Заказ №${code} принят!</b>\n\n${text}\n\nСтатус заказа я буду присылать сюда. Вопрос продавцу — нажмите кнопку или просто напишите сообщение.`,
    { inline_keyboard: [[{ text: '💬 Написать продавцу', callback_data: 'ask:' + code }]] });
  return code;
}

// снимок товаров на момент заказа: название, цена, ссылка — чтобы список заказов не зависел от каталога
function fillLines(o, items, cat) {
  let total = 0, n = 0;
  o.lines = items.map(([id, opt, q]) => {
    const p = cat[id] || {};
    const price = ((p.p || 0) + optExtra(opt)) * q;
    total += price; n += q;
    return { id, opt, q, price, name: p.r || p.t || ('товар № ' + id), url: p.u || '', th: p.th || '' };
  });
  o.total = total; o.n = n;
}

function orderText(o) {
  const m = x => money(o, x);
  const lines = o.lines.map((l, k) => `${k + 1}. ${l.url ? `<a href="${esc(l.url)}">${esc(l.name)}</a>` : esc(l.name)}${l.opt ? ' (' + esc(l.opt) + ')' : ''} × ${l.q} — ${m(l.price)}`);
  let t = `${lines.join('\n')}${o.disc ? `\n🎁 ${esc(o.disc.name)}: −${m(o.disc.sum)}` : ''}\n\nИтого: ${o.n} шт. · ${m(o.total)}\nДоставка: ${o.ship}\nАдрес доставки: ${esc(o.addr)}`;
  if (o.rcpt) t += `\nПолучатель: ${esc(o.rcpt.name)}, ${esc(o.rcpt.phone)}`;
  if (o.wish) t += `\nПожелания: ${esc(o.wish)}`;
  return t;
}
function money(o, x) { return o.shop === 'bfg' ? rub(x) : won(x); }
const BFG_TAG = '🟤 <b>BFG GROUP</b> · ';

function setStatus(o, status, track, comment, admin, notify) {
  const changed = o.status !== status || (track && track !== o.track);
  o.status = status;
  if (track) o.track = track;
  logHist(o, { s: status, c: comment || undefined, tr: track || undefined, by: shortName(admin) });
  saveOrder(o);
  if (!notify || (!changed && !comment)) return;
  const st = STATUS[status];
  let text = `${st.icon} <b>Заказ №${o.code}: ${st.name.toLowerCase()}</b>`;
  if (status === 'sent') text += `\nСлужба доставки: ${o.ship}` + (o.track ? `\nТрек-номер: <code>${esc(o.track)}</code>` : '');
  if (status === 'done') text += '\nСпасибо за покупку! 💛';
  if (status === 'make') text += '\nМы уже делаем ваш заказ.';
  if (comment) text += `\n\n💬 ${esc(comment)}`;
  sendO(o, text, { inline_keyboard: [[{ text: '💬 Написать продавцу', callback_data: 'ask:' + o.code }]] });
  admins().filter(id => String(id) !== String(admin.id))
    .forEach(id => sendA(id, `${st.icon} ${esc(shortName(admin))} поставил заказу №${o.code} статус «${st.name}»` + (o.track ? `, трек ${esc(o.track)}` : '')));
}

function logHist(o, h) { o.hist = (o.hist || []).concat([{ t: now(), ...h }]).slice(-40); }

function publicView(o) {
  return { code: o.code, t: o.t, status: o.status, track: o.track, ship: o.ship, addr: o.addr, total: o.total, n: o.n, disc: o.disc, shop: o.shop,
           lines: o.lines, hist: (o.hist || []).filter(h => h.s).map(h => ({ t: h.t, s: h.s, c: h.c })) };
}
function adminView(o) { return { ...o, items: undefined }; }

function userOrders(id) {
  return (getChat(id).orders || []).slice().reverse().map(getOrder).filter(Boolean);
}
function allOrders(limit) {
  const all = PropertiesService.getScriptProperties().getProperties();
  const list = Object.keys(all).filter(k => k.startsWith('o:'))
    .map(k => { try { return { ...JSON.parse(all[k]), code: k.slice(2) }; } catch (e) { return null; } }).filter(Boolean);
  return list.sort((a, b) => b.code.localeCompare(a.code)).slice(0, limit || 300).map(o => normalize(o));
}
// заказы, созданные до статусов, приводим к новому виду
function normalize(o) {
  if (!o.lines && o.items) { fillLines(o, o.items, catalog()); delete o.items; saveOrder(o); }
  if (!o.status) { o.status = 'new'; o.hist = o.hist || [{ t: o.t, s: 'new' }]; }
  return o;
}

// ───────────────────────── проверка подписи Telegram ─────────────────────────
function checkInitData(initData, token) {
  const params = {};
  initData.split('&').forEach(kv => {
    const i = kv.indexOf('=');
    if (i > 0) params[kv.slice(0, i)] = decodeURIComponent(kv.slice(i + 1).replace(/\+/g, '%20'));
  });
  const hash = params.hash;
  if (!hash || !token) return null;
  delete params.hash;
  const check = Object.keys(params).sort().map(k => k + '=' + params[k]).join('\n');
  const secret = Utilities.computeHmacSha256Signature(bytes(token), bytes('WebAppData'));
  if (hex(Utilities.computeHmacSha256Signature(bytes(check), secret)) !== hash) return null;
  if (Date.now() / 1000 - Number(params.auth_date || 0) > 86400) return null;
  try { return JSON.parse(params.user); } catch (e) { return null; }
}
// админка открыта из служебного бота (или из бота магазина, если служебного нет) и человек — продавец
function checkAdmin(initData) {
  const u = checkInitData(initData, prop('ADMIN_BOT_TOKEN')) || checkInitData(initData, prop('BOT_TOKEN'));
  return u && admins().includes(String(u.id)) ? u : null;
}

// ───────────────────────── сообщения ботам (раз в минуту) ─────────────────────────
function poll() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(2000)) return;
  try {
    readUpdates(tg, 'OFFSET', u => u.message ? handleMessage(u.message) : u.callback_query && handleCallback(u.callback_query));
    if (prop('ADMIN_BOT_TOKEN')) readUpdates(tgA, 'OFFSET_A', u => u.message && handleAdminMessage(u.message));
    if (prop('BFG_BOT_TOKEN')) readUpdates(tgB, 'OFFSET_B', u => u.message ? handleBfgMessage(u.message) : u.callback_query && handleBfgCallback(u.callback_query));
  } finally { lock.releaseLock(); }
}
function readUpdates(api, key, handle) {
  let offset = Number(prop(key) || 0);
  const updates = api('getUpdates', { offset, timeout: 0, allowed_updates: ['message', 'callback_query'] }) || [];
  for (const u of updates) {
    setProp(key, String(u.update_id + 1));          // сразу: сбой одного сообщения не повторит остальные
    try { handle(u); } catch (err) { console.error(key + ' ' + u.update_id, err); }
  }
}

// бот магазина — покупатели
function handleMessage(msg) {
  if (msg.chat.type !== 'private') return;
  const id = msg.chat.id;
  if (msg.web_app_data) {                           // заказ из старой кнопки под полем ввода
    let d = {}; try { d = JSON.parse(msg.web_app_data.data); } catch (e) {}
    if (!createOrder(msg.from, d)) send(id, 'Не получилось прочитать заказ, попробуйте ещё раз.', shopKb());
    return;
  }
  // без служебного бота продавцы отвечают прямо здесь
  if (!prop('ADMIN_BOT_TOKEN') && admins().includes(String(id)) && adminCommand(msg, tg)) return;
  const text = (msg.text || '').trim();
  const [cmdRaw, ...rest] = text.split(' ');
  const cmd = cmdRaw.split('@')[0].toLowerCase(), arg = rest.join(' ').trim();
  const chat = getChat(id);

  if (cmd === '/myid') return send(id, `Ваш id: <code>${id}</code>`);
  if (cmd === '/start') {
    const isNew = !chat.seen; chat.seen = 1; saveChat(id, chat);
    if (/^w\d+$/.test(arg)) {
      watch(id, arg.slice(1));
      if (isNew) send(id, 'Вы подписаны и на новинки ARCHIVE.P. Выключить — /new.', shopKb());
      return;
    }
    send(id, '👋', { remove_keyboard: true });
    return send(id, 'Привет! ' + HELP, shopKb());
  }
  if (cmd === '/help' || cmd === 'помощь') return send(id, HELP, shopKb());
  if (cmd === '/list') {
    const w = Object.keys(chat.watch || {});
    if (!w.length) return send(id, 'Пока ни за чем не слежу. Откройте товар в магазине и нажмите «Следить».', shopKb());
    const cat = catalog();
    return send(id, '🔔 Слежу за товарами:\n' + w.map(pid => '• ' + describe(pid, cat[pid])).join('\n'),
      { inline_keyboard: w.slice(0, 20).map(pid => [{ text: 'Не следить № ' + pid, callback_data: 'uw:' + pid }]) });
  }
  if (cmd === '/new') {
    chat.new = chat.new === false; saveChat(id, chat);
    return send(id, chat.new ? '🆕 Новинки включены.' : '🔕 Новинки выключены. Включить снова — /new.');
  }
  if (cmd === '/stop') {
    const keep = { new: false, watch: {}, orders: chat.orders, order: chat.order };   // заказы не теряем
    saveChat(id, keep);
    return send(id, 'Вы отписаны от новинок и всех слежек. Вернуться — /start.');
  }
  if (cmd === '/watch' || cmd === '/unwatch') {
    const pid = productId(arg);
    if (!pid) return send(id, `Пришлите номер или ссылку: ${cmd} 1635`);
    if (cmd === '/watch') return watch(id, pid);
    delete (chat.watch || {})[pid]; saveChat(id, chat);
    return send(id, `Больше не слежу за товаром № ${pid}.`);
  }
  const pid = (text.includes('archivep') || /^\d+$/.test(text)) ? productId(text) : null;
  if (pid) return watch(id, pid);
  if (chat.order && !text.startsWith('/')) {
    relayToAdmins(msg, chat.order);
    const o = getOrder(chat.order);
    if (o) { logHist(o, { m: msg.text || '[вложение]', by: 'покупатель' }); saveOrder(o); }
    return send(id, `Передал продавцу ✅ Ответ придёт сюда (заказ №${chat.order}).`);
  }
  send(id, HELP, shopKb());
}

function handleCallback(cq) {
  const id = cq.message ? cq.message.chat.id : cq.from.id, data = cq.data || '';
  tg('answerCallbackQuery', { callback_query_id: cq.id });
  if (data.startsWith('ask:')) {
    const chat = getChat(id); chat.order = data.slice(4); saveChat(id, chat);
    send(id, `Напишите вопрос по заказу №${chat.order} одним сообщением — я передам продавцу. Можно и фото.`);
  } else if (data.startsWith('uw:')) {
    const chat = getChat(id); delete (chat.watch || {})[data.slice(3)]; saveChat(id, chat);
    send(id, `Больше не слежу за товаром № ${data.slice(3)}.`);
  }
}

// служебный бот — продавцы
function handleAdminMessage(msg) {
  if (msg.chat.type !== 'private') return;
  const id = msg.chat.id, text = (msg.text || '').trim();
  if (text === '/myid') return sendA(id, `Ваш id: <code>${id}</code>\nЧтобы получить доступ к заказам, этот id нужно добавить в ADMIN_IDS.`);
  if (!admins().includes(String(id))) return sendA(id, 'Это служебный бот магазина ARCHIVE.P. Узнать свой id — /myid.');
  if (text === '/start') {
    setAdminMenu(id);
    return sendA(id, '🗂 <b>Админка заказов ARCHIVE.P</b>\n\nСюда приходят новые заказы и сообщения покупателей. ' +
      'Статусы меняются в админке — кнопка «Заказы» слева от поля ввода или ниже. ' +
      'Ответить покупателю можно и здесь: свайп влево по сообщению с номером заказа.', adminOpenKb());
  }
  adminCommand(msg, tgA) || sendA(id, 'Чтобы написать покупателю, ответьте свайпом на сообщение с номером заказа. Заказы — в админке.', adminOpenKb());
}

function adminCommand(msg, api) {
  const r = msg.reply_to_message;
  if (r) {                                         // номер заказа и id покупателя — в сообщении, на которое отвечают
    const t = r.text || r.caption || '';
    const c = t.match(/[Зз]аказ[а-я]* №(\d+)/), u = t.match(/id (\d+)\)/);
    if (c) {
      const o = getOrder(c[1]);
      relayToBuyer(msg, c[1], o ? o.chat : u && Number(u[1]), api);
      return true;
    }
  }
  const text = (msg.text || '').trim();
  if (/^\/to\b/.test(text)) {
    const m = text.match(/^\/to\s+(\d+)\s+([\s\S]+)/), code = m && ('000' + m[1]).slice(-4), o = code && getOrder(code);
    if (!o) api('sendMessage', { chat_id: msg.chat.id, text: 'Как написать покупателю: /to 7 Здравствуйте! Ваш заказ отправлен.' });
    else relayToBuyer({ ...msg, text: m[2] }, code, o.chat, api);
    return true;
  }
  if (text === '/orders') {
    const list = allOrders(10);
    if (!list.length) api('sendMessage', { chat_id: msg.chat.id, text: 'Заказов пока нет.' });
    list.forEach(o => api('sendMessage', { chat_id: msg.chat.id, parse_mode: 'HTML', disable_web_page_preview: true,
      text: `${STATUS[o.status].icon} <b>Заказ №${o.code}</b> · ${STATUS[o.status].name} · ${who(o.user)}\n${orderText(o)}` }));
    return true;
  }
  return false;
}

// ───────────────────────── переписка ─────────────────────────
function relayToAdmins(msg, code, fromTok) {
  const head = `${fromTok ? BFG_TAG : ''}💬 <b>Заказ №${code}</b> · покупатель ${who(msg.from)}:`;
  admins().forEach(aid => {
    if (msg.text) sendA(aid, head + '\n' + esc(msg.text));
    else moveMedia(msg, fromTok || prop('BOT_TOKEN'), adminToken(), aid, head);
  });
}

function relayToBuyer(msg, code, buyer, api) {
  if (!buyer) { api('sendMessage', { chat_id: msg.chat.id, text: `Не нашёл покупателя заказа №${code}.` }); return; }
  const o = getOrder(code), shop = o && o.shop;
  const chat = getChat(buyer, shop); chat.order = code; saveChat(buyer, chat, shop);
  const head = `💬 <b>Продавец · заказ №${code}:</b>`;
  const fromTok = api === tgA ? adminToken() : prop('BOT_TOKEN'), toTok = shop === 'bfg' ? prop('BFG_BOT_TOKEN') : prop('BOT_TOKEN');
  const ok = msg.text ? call(toTok, 'sendMessage', { chat_id: buyer, text: head + '\n' + esc(msg.text), parse_mode: 'HTML' }) : moveMedia(msg, fromTok, toTok, buyer, head);
  if (o) { logHist(o, { m: msg.text || '[вложение]', by: shortName(msg.from) }); saveOrder(o); }
  api('sendMessage', { chat_id: msg.chat.id, reply_parameters: { message_id: msg.message_id, allow_sending_without_reply: true },
    text: ok ? `✉️ Отправлено покупателю (заказ №${code}).` : `⚠️ Не доставлено: покупатель заказа №${code} заблокировал бота.` });
}

// фото/видео/голосовое/файл: внутри одного бота — копией, между ботами — скачать и загрузить заново
function moveMedia(msg, fromTok, toTok, chatId, head) {
  const cap = head + (msg.caption ? '\n' + esc(msg.caption) : '');
  if (fromTok === toTok) {
    return call(toTok, 'copyMessage', { chat_id: chatId, from_chat_id: msg.chat.id, message_id: msg.message_id, caption: cap, parse_mode: 'HTML' })
      || (call(toTok, 'sendMessage', { chat_id: chatId, text: head, parse_mode: 'HTML' }) && call(toTok, 'copyMessage', { chat_id: chatId, from_chat_id: msg.chat.id, message_id: msg.message_id }));
  }
  const kinds = [['photo', 'sendPhoto'], ['video', 'sendVideo'], ['voice', 'sendVoice'], ['audio', 'sendAudio'], ['document', 'sendDocument'], ['animation', 'sendAnimation']];
  const k = kinds.find(([f]) => msg[f]);
  if (!k) return call(toTok, 'sendMessage', { chat_id: chatId, parse_mode: 'HTML', text: head + '\n[стикер или вложение, которое нельзя переслать]' });
  const f = k[0] === 'photo' ? msg.photo[msg.photo.length - 1] : msg[k[0]];
  try {
    const file = call(fromTok, 'getFile', { file_id: f.file_id });
    const blob = UrlFetchApp.fetch(`https://api.telegram.org/file/bot${fromTok}/${file.file_path}`).getBlob();
    const r = UrlFetchApp.fetch(`https://api.telegram.org/bot${toTok}/${k[1]}`, {
      method: 'post', muteHttpExceptions: true,
      payload: { chat_id: String(chatId), caption: cap, parse_mode: 'HTML', [k[0] === 'animation' ? 'animation' : k[0]]: blob }
    });
    const j = JSON.parse(r.getContentText());
    return j.ok ? j.result : (j.error_code === 403 ? false : null);
  } catch (e) {
    console.warn('вложение не переслалось', e);
    return call(toTok, 'sendMessage', { chat_id: chatId, parse_mode: 'HTML', text: head + '\n[вложение слишком большое, попросите прислать иначе]' });
  }
}

// ───────────────────────── слежка и новинки ─────────────────────────
function watch(id, pid) {
  const p = catalog()[pid];
  const chat = getChat(id); chat.watch = chat.watch || {};
  chat.watch[pid] = p ? { p: p.p, s: p.s ? 1 : 0 } : null;
  saveChat(id, chat);
  const text = p
    ? `🔔 Слежу за товаром:\n${describe(pid, p)}\n\nНапишу, когда он ${p.s ? 'появится в наличии' : 'подешевеет или закончится и снова появится'}.`
    : `🔔 Слежу за товаром № ${pid}. Его пока нет в каталоге — напишу, когда появится.`;
  send(id, text, { inline_keyboard: [[{ text: 'Перестать следить', callback_data: 'uw:' + pid }]] });
}

function checkCatalog() {
  const cat = catalog();
  const ids = Object.keys(cat);
  if (!ids.length) return;
  const known = new Set(unpack(prop('KNOWN')));
  const chats = allChats();
  if (known.size) {
    const fresh = ids.filter(i => !known.has(i)).sort((a, b) => a - b);
    if (fresh.length && fresh.length <= 60) {
      const text = '🆕 Новинки на ARCHIVE.P:\n' + fresh.slice(0, NEW_LIMIT).map(pid => '• ' + describe(pid, cat[pid])).join('\n') +
        (fresh.length > NEW_LIMIT ? `\n…и ещё ${fresh.length - NEW_LIMIT}` : '');
      chats.forEach(([id, c]) => { if (c.new !== false && c.seen && send(id, text, shopKb()) === false) { c.new = false; saveChat(id, c); } });
    }
  }
  setProp('KNOWN', pack(ids));
  chats.forEach(([id, c]) => {
    const alerts = [];
    Object.keys(c.watch || {}).forEach(pid => {
      const p = cat[pid]; if (!p) return;
      const snap = c.watch[pid], cur = { p: p.p, s: p.s ? 1 : 0 };
      if (!snap) alerts.push('📦 Появился в каталоге: ' + describe(pid, p));
      else {
        if (snap.s && !cur.s) alerts.push('✅ Снова в наличии: ' + describe(pid, p));
        if (cur.p < snap.p) alerts.push(`📉 Подешевел: ${describe(pid, p)} (было ${won(snap.p)})`);
      }
      c.watch[pid] = cur;
    });
    if (alerts.length && send(id, alerts.join('\n\n'), shopKb()) === false) c.watch = {};
    saveChat(id, c);
  });
}

// ───────────────────────── Telegram ─────────────────────────
function call(token, method, payload) {
  const r = UrlFetchApp.fetch(`https://api.telegram.org/bot${token}/${method}`, {
    method: 'post', contentType: 'application/json', payload: JSON.stringify(payload), muteHttpExceptions: true
  });
  const j = JSON.parse(r.getContentText());
  if (!j.ok) { console.warn(method, j.description); return j.error_code === 403 ? false : null; }
  return j.result;
}
function tg(method, payload) { return call(prop('BOT_TOKEN'), method, payload); }
function adminToken() { return prop('ADMIN_BOT_TOKEN') || prop('BOT_TOKEN'); }
function tgA(method, payload) { return call(adminToken(), method, payload); }
function tgB(method, payload) { return call(prop('BFG_BOT_TOKEN'), method, payload); }
// покупателю пишем тем ботом, через который он заказывал
function sendO(o, text, markup) { return sendVia(o.shop === 'bfg' ? tgB : tg, o.chat, text, markup); }
function sendVia(api, chatId, text, markup) {
  const p = { chat_id: chatId, text, parse_mode: 'HTML', disable_web_page_preview: true };
  if (markup) p.reply_markup = markup;
  return api('sendMessage', p);
}
// false — пользователь заблокировал бота
function send(chatId, text, markup) { return sendVia(tg, chatId, text, markup); }
function sendA(chatId, text, markup) { return sendVia(tgA, chatId, text, markup); }
function toAdmins(text, markup) { admins().forEach(id => sendA(id, text, markup)); }
function admins() { return String(prop('ADMIN_IDS') || prop('ADMIN_ID') || '').split(/[\s,;]+/).filter(Boolean); }
function setAdminMenu(id) {
  tgA('setChatMenuButton', { chat_id: id, menu_button: { type: 'web_app', text: 'Заказы', web_app: { url: adminUrl() } } });
}
function adminUrl(code) { return `${PAGES}admin.html?v=${Utilities.formatDate(new Date(), 'UTC', 'MMddHH')}${code ? '&o=' + code : ''}`; }
function adminOpenKb(code) { return { inline_keyboard: [[{ text: code ? `🗂 Открыть заказ №${code}` : '🗂 Заказы', web_app: { url: adminUrl(code) } }]] }; }
function shopKb() {
  const url = `${PAGES}shop.html?bot=${prop('BOT_NAME') || ''}&v=${Utilities.formatDate(new Date(), 'UTC', 'MMddHH')}`;
  return { inline_keyboard: [[{ text: '🛍 Shop', web_app: { url } }]] };
}

// ───────────────────────── помощники ─────────────────────────
function catalog() {
  try { return JSON.parse(UrlFetchApp.fetch(PAGES + 'prices.json?t=' + Date.now()).getContentText()).products || {}; }
  catch (e) { console.warn('каталог недоступен', e); return {}; }
}
function describe(pid, p) {
  if (!p) return 'товар № ' + pid;
  return `<a href="${esc(p.u || '')}">${esc(p.r || p.t || '№ ' + pid)}</a> — ${won(p.p)}${p.s ? ' (распродано)' : ''}`;
}
function productId(text) {
  const m = text.match(/\/product\/[^/\s]+\/(\d+)/) || text.match(/product_no=(\d+)/) || text.match(/^\s*(?:w|№\s*)?(\d{1,6})\s*$/);
  return m ? m[1] : null;
}
function nextNumber() {
  const lock = LockService.getScriptLock(); lock.waitLock(10000);
  try { const n = Number(prop('SEQ') || 0) + 1; setProp('SEQ', String(n)); return ('000' + n).slice(-4); }
  finally { lock.releaseLock(); }
}
function getOrder(code) {
  if (!code) return null;
  code = ('000' + String(code).replace(/\D/g, '')).slice(-4);
  try { const o = JSON.parse(prop('o:' + code)); if (o) { o.code = code; return normalize(o); } } catch (e) {}
  return null;
}
function saveOrder(o) { setProp('o:' + o.code, JSON.stringify({ ...o, items: undefined })); }
// у покупателей BFG своя переписка (cb:), чтобы не путать заказы двух магазинов
function getChat(id, shop) { try { return JSON.parse(prop((shop === 'bfg' ? 'cb:' : 'c:') + id)) || { new: true, watch: {} }; } catch (e) { return { new: true, watch: {} }; } }
function saveChat(id, c, shop) { setProp((shop === 'bfg' ? 'cb:' : 'c:') + id, JSON.stringify(c)); }
function allChats() {
  const all = PropertiesService.getScriptProperties().getProperties();
  return Object.keys(all).filter(k => k.startsWith('c:')).map(k => [k.slice(2), JSON.parse(all[k])]);
}
function pack(ids) { return Utilities.base64Encode(Utilities.gzip(Utilities.newBlob(ids.join(','))).getBytes()); }
function unpack(s) {
  if (!s) return [];
  try { return Utilities.ungzip(Utilities.newBlob(Utilities.base64Decode(s), 'application/x-gzip')).getDataAsString().split(','); }
  catch (e) { return []; }
}
function prop(k) { return PropertiesService.getScriptProperties().getProperty(k); }
function setProp(k, v) { PropertiesService.getScriptProperties().setProperty(k, v); }
function now() { return Math.floor(Date.now() / 1000); }
function who(u) {
  u = u || {};
  return `${esc(shortName(u))}${u.username ? ' @' + esc(u.username) : ''} (id ${u.id})`;
}
function shortName(u) { return [u.first_name, u.last_name].filter(Boolean).join(' ') || 'без имени'; }
function optExtra(opt) { const m = String(opt).match(/\(\s*\+\s*([\d,]+)\s*원\s*\)/); return m ? Number(m[1].replace(/,/g, '')) : 0; }
function won(x) { return Math.round(x || 0).toLocaleString('en-US') + '원'; }
function rub(x) { return String(Math.round(x || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, ' ') + ' ₽'; }
function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
function bytes(s) { return Utilities.newBlob(s).getBytes(); }
function hex(b) { return b.map(x => ('0' + (x & 0xff).toString(16)).slice(-2)).join(''); }
function out(obj) { return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON); }

// ═════════════════════════ магазин BFG GROUP ═════════════════════════
function bfgUrl() { return `${PAGES}bfg.html?v=${Utilities.formatDate(new Date(), 'UTC', 'MMddHH')}`; }
function bfgKb() { return { inline_keyboard: [[{ text: '🛍 Открыть магазин', web_app: { url: bfgUrl() } }]] }; }
const BFG_HELP = 'Это магазин <b>BFG GROUP</b>: акриловые фигурки, чиби, брелоки и открытки от наших художников.\n\n' +
  '🛍 Откройте магазин кнопкой ниже, выберите товары и оформите заказ. Статус заказа я буду присылать сюда.\n' +
  '💬 Вопрос по заказу или чек об оплате — просто пришлите сюда, я передам продавцу.\n' +
  '🆕 Присылаю новинки (выключить или включить — /new).';

function handleBfgMessage(msg) {
  if (msg.chat.type !== 'private') return;
  const id = msg.chat.id, text = (msg.text || '').trim(), cmd = text.split(/[\s@]/)[0].toLowerCase();
  const chat = getChat(id, 'bfg');
  if (cmd === '/start') { chat.seen = 1; saveChat(id, chat, 'bfg'); return sendVia(tgB, id, 'Привет! ' + BFG_HELP, bfgKb()); }
  if (cmd === '/help') return sendVia(tgB, id, BFG_HELP, bfgKb());
  if (cmd === '/myid') return sendVia(tgB, id, `Ваш id: <code>${id}</code>`);
  if (cmd === '/new') {
    chat.new = chat.new === false; saveChat(id, chat, 'bfg');
    return sendVia(tgB, id, chat.new ? '🆕 Буду присылать новинки BFG GROUP.' : '🔕 Новинки выключены. Включить снова — /new.');
  }
  if (chat.order && !text.startsWith('/')) {
    relayToAdmins(msg, chat.order, prop('BFG_BOT_TOKEN'));
    const o = getOrder(chat.order);
    if (o) { logHist(o, { m: msg.text || '[вложение]', by: 'покупатель' }); saveOrder(o); }
    return sendVia(tgB, id, `Передал продавцу ✅ Ответ придёт сюда (заказ №${chat.order}).`);
  }
  sendVia(tgB, id, BFG_HELP, bfgKb());
}
function handleBfgCallback(cq) {
  const id = cq.message ? cq.message.chat.id : cq.from.id, data = cq.data || '';
  tgB('answerCallbackQuery', { callback_query_id: cq.id });
  if (data.startsWith('ask:')) {
    const chat = getChat(id, 'bfg'); chat.order = data.slice(4); saveChat(id, chat, 'bfg');
    sendVia(tgB, id, `Напишите вопрос по заказу №${chat.order} одним сообщением — я передам продавцу. Можно и фото.`);
  }
}

// цены считаем здесь, по каталогу, а не верим тому, что прислал телефон
function createBfgOrder(user, body) {
  const cat = bfgCatalog(), byId = {};
  cat.products.forEach(p => byId[p.id] = p);
  const ship = SHIP_NAMES[body.ship], addr = String(body.addr || '').trim().slice(0, 600);
  const rcpt = { name: String(body.name || '').trim().slice(0, 120), phone: String(body.phone || '').trim().slice(0, 40) };
  if (!ship || addr.length < 5) return { error: 'Заполните доставку и адрес' };
  if (!rcpt.name || rcpt.phone.replace(/\D/g, '').length < 6) return { error: 'Укажите имя и телефон получателя' };
  let total = 0, n = 0;
  const lines = [];
  for (const it of (body.lines || []).slice(0, 60)) {
    const p = byId[String(it.id)], q = Math.max(1, Math.min(20, parseInt(it.q, 10) || 1));
    if (!p || p.hidden) return { error: 'Один из товаров убрали из магазина. Обновите корзину.' };
    let price = p.price || 0; const opt = [], params = [];
    for (const g of p.opts || []) {
      const v = g.values[Number((it.sel || {})[g.key])];
      if (!v) return { error: `Выберите «${g.name}» у товара «${p.name}»` };
      if (v.price) price = v.price;
      if (v.add) price += v.add;
      opt.push(`${g.name}: ${v.label}`); params.push([g.name, v.label]);
      if (g.type === 'chars' && v.img) it.th = v.img;
    }
    if (!price) return { error: `У товара «${p.name}» не указана цена` };
    total += price * q; n += q;
    lines.push({ id: p.id, name: p.name, opt: opt.join(' · '), params, by: p.by || '', q, price: price * q, th: imgUrl(it.th || p.img) });
  }
  if (!lines.length) return { error: 'Корзина пуста' };
  const disc = dealDiscount(cat, lines);
  if (disc) total -= disc.sum;
  const code = nextNumber();
  const o = { code, shop: 'bfg', chat: user.id, user: { id: user.id, first_name: user.first_name, last_name: user.last_name, username: user.username },
              ship, addr, rcpt, wish: String(body.note || '').trim().slice(0, 500) || undefined, lines, total, n, disc: disc || undefined,
              t: now(), status: 'new', track: '', hist: [{ t: now(), s: 'new' }] };
  saveOrder(o);
  const chat = getChat(user.id, 'bfg'); chat.seen = 1; chat.order = code; chat.orders = (chat.orders || []).concat(code).slice(-50); saveChat(user.id, chat, 'bfg');
  const text = orderText(o);
  toAdmins(`${BFG_TAG}🧾 <b>Новый заказ №${code}</b>\nПокупатель: ${who(o.user)}\n\n${text}\n\n` +
    '↩️ Ответьте на это сообщение (свайп влево), чтобы написать покупателю. Он увидит только номер заказа.', adminOpenKb(code));
  const pay = String(cat.pay || '').trim();
  sendVia(tgB, user.id, `✅ <b>Заказ №${code} принят!</b>\n\n${text}` +
    (pay ? `\n\n💳 <b>Оплата · ${rub(total)}</b>\n${esc(pay)}\n\n📎 После оплаты пришлите сюда скриншот или чек — я передам продавцу.` : '') +
    '\n\nСтатус заказа я буду присылать сюда. Вопрос продавцу — нажмите кнопку или просто напишите сообщение.',
    { inline_keyboard: [[{ text: '💬 Написать продавцу', callback_data: 'ask:' + code }]] });
  return { code, total, pay };
}

// картинка: имя файла из репозитория (bfg-….webp) или полная ссылка (фото из Google Drive)
function imgUrl(img) { return !img ? '' : /^https?:/.test(img) ? img : `${PAGES}bfg-${img}.webp`; }

// каталог хранится кусками по 8 КБ (у свойства скрипта предел 9 КБ); пока его не правили — берём bfg-catalog.json
function bfgCatalog() {
  const n = Number(prop('BFGCAT_N') || 0);
  if (n) {
    let s = ''; for (let i = 0; i < n; i++) s += prop('bfgcat:' + i) || '';
    try { return JSON.parse(s); } catch (e) { console.warn('каталог BFG испорчен', e); }
  }
  try { return JSON.parse(UrlFetchApp.fetch(PAGES + 'bfg-catalog.json?t=' + Date.now()).getContentText()); }
  catch (e) { console.warn('bfg-catalog.json недоступен', e); return { cats: [], authors: [], products: [] }; }
}
function saveBfgCatalog(cat) {
  const s = JSON.stringify(cat), parts = [];
  for (let i = 0; i < s.length; i += 2500) parts.push(s.slice(i, i + 2500));   // 2500 символов кириллицы ≤ 7,5 КБ
  const props = PropertiesService.getScriptProperties(), old = Number(prop('BFGCAT_N') || 0), set = { BFGCAT_N: String(parts.length) };
  parts.forEach((p, i) => set['bfgcat:' + i] = p);
  props.setProperties(set);
  for (let i = parts.length; i < old; i++) props.deleteProperty('bfgcat:' + i);
}
// приводим присланный из админки каталог в порядок: только нужные поля и разумные длины
function cleanCatalog(c) {
  if (!c || !Array.isArray(c.products)) return null;
  const str = (x, n) => String(x == null ? '' : x).trim().slice(0, n);
  const num = x => Math.max(0, Math.min(1000000, Math.round(Number(x) || 0)));
  const ids = {};
  const cats = (Array.isArray(c.cats) ? c.cats : []).map(k => [str(k[0], 30), str(k[1], 40)]).filter(k => k[0] && k[1]).slice(0, 20);
  const products = c.products.slice(0, 200).map(p => {
    let id = str(p.id, 40).replace(/[^\w-]/g, '') || 'p' + Date.now().toString(36);
    while (ids[id]) id += 'x'; ids[id] = 1;
    const opts = (Array.isArray(p.opts) ? p.opts : []).slice(0, 6).map((g, gi) => ({
      key: str(g.key, 20).replace(/[^\w-]/g, '') || 'o' + gi, name: str(g.name, 40) || 'Вариант',
      type: g.type === 'chars' ? 'chars' : undefined,
      values: (Array.isArray(g.values) ? g.values : []).slice(0, 40).map(v => ({
        label: str(v.label, 60), price: num(v.price) || undefined, add: num(v.add) || undefined, img: str(v.img, 300) || undefined
      })).filter(v => v.label)
    })).filter(g => g.values.length);
    return { id, cat: str(p.cat, 30), name: str(p.name, 80), img: str(p.img, 300), sub: str(p.sub, 60) || undefined, by: str(p.by, 60) || undefined,
             author: str(p.author, 40) || undefined, note: str(p.note, 120) || undefined,
             price: num(p.price) || undefined, hidden: p.hidden ? true : undefined, opts: opts.length ? opts : undefined };
  });
  if (products.some(p => !p.name || !(p.price || (p.opts || []).some(g => g.values.some(v => v.price))))) return null;
  const authors = (Array.isArray(c.authors) ? c.authors : []).slice(0, 20).map(a => ({ name: str(a.name, 40), img: str(a.img, 300) })).filter(a => a.name);
  const deals = (Array.isArray(c.deals) ? c.deals : []).slice(0, 10).map(d => ({
    name: str(d.name, 80), ids: (Array.isArray(d.ids) ? d.ids : []).map(x => str(x, 40)).filter(Boolean).slice(0, 50), n: Math.max(2, Math.min(50, num(d.n))), total: num(d.total)
  })).filter(d => d.name && d.ids.length && d.total);
  return { cats, authors, products, deals, pay: str(c.pay, 1000) || undefined };
}

// фото товара: из админки приходит уже сжатая картинка; кладём в папку на Google Drive, доступ — по ссылке
function bfgFolder() {
  const id = prop('BFG_FOLDER');
  if (id) { try { return DriveApp.getFolderById(id); } catch (e) {} }
  const f = DriveApp.createFolder('BFG GROUP — фото товаров');
  setProp('BFG_FOLDER', f.getId());
  return f;
}
function savePhoto(dataUrl, name) {
  const m = dataUrl.match(/^data:(image\/(?:jpeg|png|webp));base64,(.+)$/);
  if (!m || m[2].length > 4000000) return null;
  const ext = m[1].split('/')[1].replace('jpeg', 'jpg');
  const file = bfgFolder().createFile(Utilities.newBlob(Utilities.base64Decode(m[2]), m[1], name.replace(/[^\wа-яё -]/gi, '').slice(0, 40) + '.' + ext));
  file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
  return `https://lh3.googleusercontent.com/d/${file.getId()}=w1000`;
}

// «N любых за X ₽»: считаем по самым дешёвым подходящим штукам, чтобы покупатель всегда выигрывал честно
function dealDiscount(cat, lines) {
  let best = null;
  (cat.deals || []).forEach(d => {
    const units = [];
    lines.forEach(l => { if (d.ids.includes(l.id)) for (let i = 0; i < l.q; i++) units.push(l.price / l.q); });
    const packs = Math.floor(units.length / d.n);
    if (!packs) return;
    units.sort((a, b) => b - a);
    const full = units.slice(0, packs * d.n).reduce((a, b) => a + b, 0), sum = Math.round(full - packs * d.total);
    if (sum > 0 && (!best || sum > best.sum)) best = { name: d.name + (packs > 1 ? ` × ${packs}` : ''), sum };
  });
  return best;
}

// новые (или снова показанные) товары — подписчикам бота BFG
function announceNew(before, after) {
  if (!prop('BFG_BOT_TOKEN')) return 0;
  const was = {}; (before.products || []).forEach(p => was[p.id] = !p.hidden);
  const fresh = after.products.filter(p => !p.hidden && !was[p.id]);
  if (!fresh.length) return 0;
  const minP = p => p.price || Math.min(...(p.opts || []).flatMap(g => g.values.map(v => v.price || Infinity)));
  const text = '🆕 <b>Новинки в BFG GROUP</b>\n' + fresh.slice(0, 8).map(p => `• ${esc(p.name)}${p.sub ? ' · ' + esc(p.sub) : ''} — ${p.price ? '' : 'от '}${rub(minP(p))}`).join('\n') +
    (fresh.length > 8 ? `\n…и ещё ${fresh.length - 8}` : '') + '\n\nВыключить такие сообщения — /new';
  const all = PropertiesService.getScriptProperties().getProperties();
  let n = 0;
  Object.keys(all).filter(k => k.startsWith('cb:')).forEach(k => {
    let c; try { c = JSON.parse(all[k]); } catch (e) { return; }
    if (c.new === false || !c.seen) return;
    const r = sendVia(tgB, k.slice(3), text, bfgKb());
    if (r === false) { c.new = false; setProp(k, JSON.stringify(c)); } else n++;
  });
  return n;
}
