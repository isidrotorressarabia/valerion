'use strict';
(() => {
  let csrf = '', items = [], kardex = [];
  const $ = s => document.querySelector(s);
  const el = (tag, cls = '', text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const statusEl = $('#inv-status');

  async function req(url, method = 'GET', body) {
    try {
      return await Valerion.request(url, {
        method,
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {})
      });
    } catch (e) {
      if (e.status === 401) location.assign('/admin/login');
      throw e;
    }
  }

  function populateCategories() {
    const sel = $('#inv-filter-cat');
    const prev = sel.value || 'all';
    const cats = [...new Set(items.map(i => i.category).filter(Boolean))].sort();
    sel.replaceChildren(new Option('Categoría: Todas', 'all'));
    cats.forEach(c => sel.add(new Option(c, c)));
    sel.value = cats.includes(prev) ? prev : 'all';
  }

  function openModal(productId) {
    const sel = $('#mov-product');
    sel.replaceChildren();
    items.forEach(p => sel.add(new Option(`${p.nombre} (Stock: ${p.stock})`, p.id)));
    if (productId) sel.value = String(productId);
    const syncFields = () => {
      const p = items.find(x => String(x.id) === sel.value);
      if (!p) return;
      $('#mov-sku').value = p.sku || '';
      $('#mov-lote').value = p.lote || '';
      $('#mov-min').value = p.stock_minimo;
    };
    sel.onchange = syncFields;
    syncFields();
    $('#mov-reason').value = '';
    $('#mov-error').hidden = true;
    $('#movement-dialog').showModal();
  }

  function paint() {
    const q = ($('#inv-search').value || '').trim().toLowerCase();
    const st = $('#inv-filter-status').value;
    const cat = $('#inv-filter-cat').value;
    const filtered = items.filter(p => {
      const mq = !q || p.nombre.toLowerCase().includes(q) || (p.sku || '').toLowerCase().includes(q) || (p.lote || '').toLowerCase().includes(q);
      const ms = st === 'all' || p.estado_stock === st;
      const mc = cat === 'all' || p.category === cat;
      return mq && ms && mc;
    });

    const tbody = $('#inv-rows');
    tbody.replaceChildren();
    if (!filtered.length) {
      const tr = el('tr'), td = el('td', 'muted', 'No hay productos que coincidan con esos filtros.');
      td.colSpan = 8; tr.append(td); tbody.append(tr);
    } else {
      filtered.forEach(p => {
        const tr = el('tr');
        const tdProd = el('td');
        const info = el('div', 'table-product');
        const img = el('img'); img.src = Valerion.imageSize(p.imagen_url, 160); img.alt = ''; img.width = 44; img.height = 52; img.setAttribute('data-fallback', '');
        const lbl = el('div');
        lbl.append(el('strong', '', p.nombre), el('small', '', [p.sku || ('#' + p.id), p.lote].filter(Boolean).join(' · ')));
        info.append(img, lbl); tdProd.append(info);

        const tdCat = el('td', 'muted', p.category || '—');
        const tdPrice = el('td', 'table-price', Valerion.money(p.precio_centavos / 100));

        const tdQty = el('td');
        const stepper = el('div', 'qty-stepper');
        const minus = el('button', 'table-button', '−'); minus.type = 'button'; minus.disabled = p.stock <= 0;
        const val = el('span', 'qty-val', String(p.stock));
        const plus = el('button', 'table-button', '+'); plus.type = 'button';
        minus.onclick = () => quickMove(p.id, 'merma', 1, 'Ajuste rápido (−1)');
        plus.onclick = () => quickMove(p.id, 'entrada', 1, 'Ajuste rápido (+1)');
        stepper.append(minus, val, plus); tdQty.append(stepper);

        const tdMin = el('td', 'small muted', `Mín: ${p.stock_minimo} · ${p.reservadas} res.`);

        const badgeMap = { ok: ['Disponible', 'stock-pill-ok'], low: ['Stock bajo', 'stock-pill-low'], out: ['Agotado', 'stock-pill-out'] };
        const [bText, bCls] = badgeMap[p.estado_stock] || badgeMap.ok;
        const tdStatus = el('td'); tdStatus.append(el('span', 'status-badge ' + bCls, bText));

        const tdPub = el('td');
        const chk = el('input'); chk.type = 'checkbox'; chk.checked = p.published; chk.setAttribute('aria-label', 'Publicado: ' + p.nombre);
        chk.onchange = async () => {
          chk.disabled = true;
          try {
            await req(`/api/admin/inventario/${p.id}/publicado`, 'PATCH', { published: chk.checked });
            Valerion.toast(chk.checked ? 'Publicado en catálogo.' : 'Ocultado del catálogo.');
            await load();
          } catch (e) { statusEl.textContent = e.message; chk.checked = !chk.checked; }
          finally { chk.disabled = false; }
        };
        tdPub.append(chk);

        const tdAct = el('td');
        const btn = el('button', 'table-button', 'Ajustar / Lote'); btn.type = 'button';
        btn.onclick = () => openModal(p.id);
        tdAct.append(btn);

        tr.append(tdProd, tdCat, tdPrice, tdQty, tdMin, tdStatus, tdPub, tdAct);
        tbody.append(tr);
      });
    }

    const kBody = $('#inv-kardex-rows');
    kBody.replaceChildren();
    if (!kardex.length) {
      const tr = el('tr'), td = el('td', 'muted', 'Aún no hay movimientos registrados.');
      td.colSpan = 7; tr.append(td); kBody.append(tr);
    } else {
      kardex.forEach(k => {
        const tr = el('tr');
        const sign = k.cantidad > 0 ? '+' + k.cantidad : String(k.cantidad);
        tr.append(
          el('td', 'small muted', new Date(k.creado_en).toLocaleString('es-MX')),
          el('td', '', k.producto),
          el('td', '', k.tipo.replaceAll('_', ' ')),
          el('td', k.cantidad >= 0 ? 'delta-pos' : 'delta-neg', sign),
          el('td', 'small muted', `${k.stock_anterior} → ${k.stock_nuevo}`),
          el('td', 'small', k.motivo || '—'),
          el('td', 'small muted', k.actor)
        );
        kBody.append(tr);
      });
    }
  }

  async function quickMove(id, tipo, cantidad, motivo) {
    try {
      await req(`/api/admin/inventario/${id}/movimiento`, 'POST', { tipo, cantidad, motivo });
      await load();
      Valerion.toast('Existencias actualizadas.');
    } catch (e) { statusEl.textContent = e.message; }
  }

  async function load() {
    try {
      const data = await req('/api/admin/inventario');
      items = data.items;
      kardex = data.kardex;
      $('#inv-kpi-bottles').textContent = data.metrics.total_botellas;
      $('#inv-kpi-value').textContent = Valerion.money(data.metrics.valor_centavos / 100);
      $('#inv-kpi-low').textContent = data.metrics.stock_bajo;
      $('#inv-kpi-out').textContent = `${data.metrics.agotados} / ${data.metrics.reservadas} res.`;
      statusEl.textContent = `${items.length} expresiones en inventario.`;
      populateCategories();
      paint();
    } catch (e) { statusEl.textContent = e.message; }
  }

  $('#open-movement-btn').onclick = () => openModal(null);
  $('#inv-search').oninput = paint;
  $('#inv-filter-status').onchange = paint;
  $('#inv-filter-cat').onchange = paint;

  $('#movement-form').addEventListener('submit', async e => {
    e.preventDefault();
    const errBox = $('#mov-error'); errBox.hidden = true;
    const btn = $('#mov-submit'); btn.disabled = true;
    try {
      const id = Number($('#mov-product').value);
      const body = {
        tipo: $('#mov-type').value,
        cantidad: Number($('#mov-qty').value),
        motivo: $('#mov-reason').value.trim(),
        sku: $('#mov-sku').value.trim(),
        lote: $('#mov-lote').value.trim(),
        stock_minimo: Number($('#mov-min').value)
      };
      await req(`/api/admin/inventario/${id}/movimiento`, 'POST', body);
      $('#movement-dialog').close();
      Valerion.toast('Movimiento guardado en Kardex.');
      await load();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.hidden = false;
    } finally { btn.disabled = false; }
  });

  Valerion.request('/api/auth/me')
    .then(me => { csrf = me.csrf_token; return load(); })
    .catch(e => { statusEl.textContent = e.message; if (e.status === 401) location.assign('/admin/login'); });
})();
