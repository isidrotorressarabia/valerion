'use strict';
(() => {
  let csrf = '', meData = null, historyPage = 1, loadedOrders = [], catalogItems = [];
  const $ = s => document.querySelector(s);
  const el = (tag, cls = '', text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const message = $('#account-message');
  const KEYS = ['canal_preferido', 'direccion', 'colonia', 'cp', 'ciudad', 'estado', 'referencias', 'recibe', 'telefono', 'latitud', 'longitud'];
  const STEPS = [
    ['pendiente', 'Pedido creado'],
    ['pagada', 'Pago confirmado'],
    ['en_preparacion', 'En preparación'],
    ['enviada', 'Enviado'],
    ['entregada', 'Entregado']
  ];
  const STATE_LABELS = {
    pendiente: 'Pendiente de pago',
    pagada: 'Pago confirmado',
    en_preparacion: 'En preparación',
    enviada: 'En camino',
    entregada: 'Entregado',
    cancelada: 'Cancelado'
  };

  async function send(url, method, body) {
    return Valerion.request(url, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {})
    });
  }

  function formAction(form, action) {
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const b = form.querySelector('button[type="submit"], button:not([type])');
      if (b) b.disabled = true;
      message.textContent = 'Guardando de forma segura…';
      try {
        await action(Object.fromEntries(new FormData(form)));
      } catch (err) {
        message.textContent = err.message;
        if (err.status === 401) location.assign('/cuenta/login');
      } finally {
        if (b) b.disabled = false;
      }
    });
  }

  const pwInput = $('#access-password'), pwMeter = $('#password-strength');
  if (pwInput && pwMeter) {
    pwInput.addEventListener('input', () => {
      const len = pwInput.value.length;
      if (len < 12) { pwMeter.textContent = 'Faltan ' + (12 - len) + ' caracteres'; pwMeter.dataset.level = 'weak'; }
      else if (len < 16) { pwMeter.textContent = 'Contraseña válida'; pwMeter.dataset.level = 'good'; }
      else { pwMeter.textContent = 'Contraseña robusta'; pwMeter.dataset.level = 'strong'; }
    });
  }

  const access = $('#access-form');
  if (access) {
    const isReg = access.dataset.register === 'true';
    formAction(access, async data => {
      if (isReg) {
        data.preferencia_contacto = Boolean(access.elements.preferencia_contacto && access.elements.preferencia_contacto.checked);
        data.mayor_edad = Boolean(access.elements.mayor_edad && access.elements.mayor_edad.checked);
        data.acepto_aviso = Boolean(access.elements.acepto_aviso && access.elements.acepto_aviso.checked);
      }
      await send('/api/clientes/' + (isReg ? 'registro' : 'login'), 'POST', data);
      location.assign('/cuenta');
    });
    return;
  }

  const profile = $('#profile-form');
  if (!profile) return;

  function formatAddress(d) {
    if (!d) return '';
    if (d.direccion_envio) return d.direccion_envio;
    return [
      d.direccion,
      d.colonia ? 'Col. ' + d.colonia : '',
      d.cp ? 'C.P. ' + d.cp : '',
      d.ciudad,
      d.estado,
      d.telefono ? 'Tel. ' + d.telefono : ''
    ].filter(Boolean).join(', ');
  }

  function switchTab(tab) {
    document.querySelectorAll('[data-ctab]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.ctab === tab)));
    ['active', 'history', 'cart', 'profile'].forEach(t => {
      const panel = $('#panel-' + t);
      if (panel) panel.hidden = t !== tab;
    });
    if (tab === 'cart') {
      loadCart();
      loadMiniCatalog();
    }
  }
  document.querySelectorAll('[data-ctab]').forEach(b => {
    b.onclick = () => {
      const t = b.dataset.ctab;
      history.replaceState(null, '', t === 'active' ? '/cuenta' : '/cuenta#' + (t === 'cart' ? 'carrito' : t === 'profile' ? 'perfil' : t));
      switchTab(t);
    };
  });

  function updateCartBadges(count) {
    const tBadge = $('#tab-cart-badge');
    if (tBadge) tBadge.textContent = String(count);
    const hBadge = $('#header-cart-badge');
    if (hBadge) { hBadge.textContent = String(count); hBadge.hidden = count <= 0; }
  }

  async function openTicket(orderId) {
    const dlg = $('#ticket-dialog'), body = $('#ticket-body');
    body.textContent = 'Cargando ticket…';
    dlg.showModal();
    try {
      const t = await Valerion.request(`/api/clientes/ordenes/${orderId}/ticket`);
      body.replaceChildren();
      const head = el('div', 'ticket-head');
      head.append(
        el('strong', 'ticket-brand', 'VALERION MEZCAL'),
        el('p', 'small muted', `Orden #${t.id} · ${new Date(t.creado_en).toLocaleString('es-MX')}`),
        el('span', 'status-badge order-state-' + t.estado, STATE_LABELS[t.estado] || t.estado)
      );
      body.append(head);

      const meta = el('div', 'ticket-meta');
      meta.append(
        el('p', '', 'Cliente: ' + (t.cliente?.nombre || '') + ' (' + (t.cliente?.email || '') + ')'),
        el('p', '', 'Referencia Mercado Pago: ' + (t.pago_id || (t.pago_verificado ? 'Confirmado' : 'Pendiente'))),
        el('p', '', 'Entrega: ' + (formatAddress(t.entrega) || 'Sin dirección'))
      );
      if (t.paqueteria || t.guia_rastreo) {
        meta.append(el('p', '', `Envío: ${t.paqueteria || 'Paquetería'} · Guía: ${t.guia_rastreo || 'Por asignar'}`));
      }
      body.append(meta);

      const tbl = el('table', 'ticket-table');
      const thead = el('thead'), trh = el('tr');
      trh.append(el('th', '', 'Expresión'), el('th', '', 'Cant.'), el('th', '', 'Importe'));
      thead.append(trh); tbl.append(thead);
      const tbody = el('tbody');
      (t.items || []).forEach(it => {
        const tr = el('tr');
        tr.append(
          el('td', '', it.producto_nombre),
          el('td', '', String(it.cantidad)),
          el('td', '', Valerion.money((it.precio_unitario_centavos * it.cantidad) / 100))
        );
        tbody.append(tr);
      });
      tbl.append(tbody);
      body.append(tbl);

      const totals = el('dl', 'cart-totals ticket-totals');
      const addRow = (k, v, cls = '') => {
        const d = el('div', cls); d.append(el('dt', '', k), el('dd', '', v)); totals.append(d);
      };
      addRow('Subtotal', Valerion.money(t.subtotal_centavos / 100));
      addRow('Envío', t.costo_envio_centavos ? Valerion.money(t.costo_envio_centavos / 100) : 'Gratis');
      addRow('Total', Valerion.money(t.total_centavos / 100), 'cart-total-row');
      body.append(totals);
      body.append(el('p', 'small muted', 'Entrega exclusiva a mayores de 18 años con identificación oficial.'));
    } catch (e) {
      body.textContent = e.message;
    }
  }
  $('#ticket-print').onclick = () => window.print();

  async function reorder(orderId) {
    try {
      const res = await send(`/api/clientes/ordenes/${orderId}/reordenar`, 'POST', {});
      updateCartBadges(res.carrito.total_botellas);
      Valerion.toast('Productos agregados a tu carrito.');
      switchTab('cart');
    } catch (e) { Valerion.toast(e.message); }
  }

  function renderActiveOrders() {
    const host = $('#active-orders-list');
    const active = loadedOrders.filter(o => !['entregada', 'cancelada'].includes(o.estado));
    host.replaceChildren();
    if (!active.length) {
      const card = el('div', 'account-card empty-orders');
      card.append(
        el('h2', '', 'No tienes compras en curso'),
        el('p', 'muted', 'Explora la colección o revisa tu carrito para realizar un nuevo pedido.')
      );
      const btn = el('button', 'button', 'Ir a mi carrito / colección →');
      btn.type = 'button';
      btn.onclick = () => switchTab('cart');
      card.append(btn);
      host.append(card);
      return;
    }
    active.forEach(order => {
      const card = el('article', 'account-card active-order-card');
      const head = el('div', 'order-card-head');
      const left = el('div');
      left.append(
        el('h2', '', `Pedido #${order.id}`),
        el('p', 'small muted', `${new Date(order.creado_en).toLocaleDateString('es-MX')} · ${(order.items || []).map(i => i.cantidad + '× ' + i.producto_nombre).join(' + ')}`)
      );
      const right = el('div', 'order-head-right');
      right.append(
        el('span', 'status-badge order-state-' + order.estado, STATE_LABELS[order.estado] || order.estado),
        el('strong', 'order-price', Valerion.money(order.monto_centavos / 100))
      );
      head.append(left, right);
      card.append(head);

      const currentIdx = Math.max(0, STEPS.findIndex(s => s[0] === order.estado));
      const stepper = el('ol', 'order-stepper');
      STEPS.forEach(([, label], idx) => {
        const cls = idx < currentIdx ? 'step-done' : idx === currentIdx ? 'step-active' : 'step-pending';
        const li = el('li', cls);
        li.append(el('span', 'step-dot', idx < currentIdx ? '✓' : String(idx + 1)), el('span', 'step-label', label));
        stepper.append(li);
      });
      card.append(stepper);

      const infoGrid = el('div', 'tracking-grid');
      const trackBox = el('div', 'tracking-box');
      trackBox.append(el('p', 'eyebrow', 'RASTREO LOGÍSTICO'));
      trackBox.append(el('p', 'small', 'Paquetería: ' + (order.paqueteria || 'Por asignar al despachar')));
      if (order.guia_rastreo) {
        const row = el('div', 'guide-row');
        row.append(el('code', 'guide-code', order.guia_rastreo));
        const copyBtn = el('button', 'table-button', 'Copiar guía');
        copyBtn.type = 'button';
        copyBtn.onclick = async () => {
          try { await navigator.clipboard.writeText(order.guia_rastreo); Valerion.toast('Guía copiada: ' + order.guia_rastreo); }
          catch { Valerion.toast('Guía: ' + order.guia_rastreo); }
        };
        row.append(copyBtn);
        if (order.rastreo_url) {
          const link = el('a', 'text-link', 'Rastrear ↗');
          link.href = order.rastreo_url; link.target = '_blank'; link.rel = 'noopener noreferrer';
          row.append(link);
        }
        trackBox.append(row);
      }
      if (order.notas_envio) trackBox.append(el('p', 'small muted', order.notas_envio));

      const addrBox = el('div', 'tracking-box');
      addrBox.append(
        el('p', 'eyebrow', 'DESTINO CIFRADO AES-256-GCM'),
        el('p', 'small', formatAddress(order.entrega) || 'Dirección protegida'),
        el('p', 'small muted', 'Entrega exclusiva a mayores de 18 años con identificación oficial.')
      );
      infoGrid.append(trackBox, addrBox);
      card.append(infoGrid);

      const actions = el('div', 'order-actions-row');
      const ticketBtn = el('button', 'button secondary', 'Ver ticket detallado');
      ticketBtn.type = 'button';
      ticketBtn.onclick = () => openTicket(order.id);
      actions.append(ticketBtn);
      card.append(actions);
      host.append(card);
    });
  }

  function renderHistoryOrders() {
    const host = $('#order-history');
    const filter = $('#order-status-filter').value;
    const list = loadedOrders.filter(o => filter === 'all' || o.estado === filter);
    host.replaceChildren();
    if (!list.length) {
      host.append(el('p', 'muted', 'No hay pedidos que coincidan con ese filtro.'));
      return;
    }
    list.forEach(order => {
      const detail = el('details', 'history-order-item');
      const summary = el('summary');
      summary.append(
        el('strong', '', '#' + order.id + ' · ' + (order.producto || 'Pedido Valerion')),
        el('span', 'status-badge order-state-' + order.estado, STATE_LABELS[order.estado] || order.estado),
        el('span', 'small muted', new Date(order.creado_en).toLocaleDateString('es-MX')),
        el('strong', '', Valerion.money(order.monto_centavos / 100))
      );
      detail.append(summary);

      const inner = el('div', 'history-order-body');
      const ul = el('ul', 'order-items-mini');
      (order.items || []).forEach(it => {
        ul.append(el('li', '', `${it.cantidad}× ${it.producto_nombre} — ${Valerion.money((it.precio_unitario_centavos * it.cantidad) / 100)}`));
      });
      inner.append(ul);
      inner.append(el('p', 'small muted', 'Entrega: ' + (formatAddress(order.entrega) || 'Sin dirección histórica')));
      if (order.paqueteria || order.guia_rastreo) {
        inner.append(el('p', 'small', `Paquetería: ${order.paqueteria || '—'} · Guía: ${order.guia_rastreo || '—'}`));
      }
      const actions = el('div', 'order-actions-row');
      const tBtn = el('button', 'table-button', 'Ver ticket'); tBtn.type = 'button'; tBtn.onclick = () => openTicket(order.id);
      const rBtn = el('button', 'table-button', 'Volver a comprar'); rBtn.type = 'button'; rBtn.onclick = () => reorder(order.id);
      actions.append(tBtn, rBtn);
      inner.append(actions);
      detail.append(inner);
      host.append(detail);
    });
  }

  async function loadOrders() {
    try {
      const data = await Valerion.request('/api/clientes/ordenes?page=' + historyPage);
      loadedOrders = data.items || [];
      renderActiveOrders();
      renderHistoryOrders();
      $('#order-prev').disabled = historyPage === 1;
      $('#order-next').disabled = !data.siguiente;
    } catch (e) {
      $('#active-orders-list').textContent = e.message;
      $('#order-history').textContent = e.message;
    }
  }

  async function loadCart() {
    try {
      const cart = await Valerion.request('/api/clientes/carrito');
      updateCartBadges(cart.total_botellas);
      const host = $('#cart-items-host');
      host.replaceChildren();
      if (!cart.items.length) {
        host.append(el('p', 'muted', 'Tu carrito está vacío. Agrega una expresión de la colección abajo para comenzar.'));
      } else {
        const topBar = el('div', 'cart-head-actions');
        const clearBtn = el('button', 'table-button cart-remove-btn', 'Vaciar carrito');
        clearBtn.type = 'button';
        clearBtn.onclick = () => clearCart(cart.items);
        topBar.append(clearBtn);
        host.append(topBar);

        cart.items.forEach(item => {
          const row = el('div', 'cart-item-row');
          const left = el('div', 'cart-item-info');
          const img = el('img'); img.src = Valerion.imageSize(item.imagen_url, 160); img.alt = ''; img.width = 52; img.height = 60; img.setAttribute('data-fallback', '');
          const meta = el('div');
          meta.append(
            el('strong', '', item.nombre),
            el('p', 'small muted', `${Valerion.money(item.precio_centavos / 100)} c/u · ${item.disponible ? item.stock + ' disponibles' : 'Agotado'}`)
          );
          left.append(img, meta);

          const controls = el('div', 'cart-item-controls');
          const stepper = el('div', 'qty-stepper');
          const minus = el('button', 'table-button', '−'); minus.type = 'button'; minus.setAttribute('aria-label', 'Restar una botella');
          const qty = el('span', 'qty-val', String(item.cantidad));
          const plus = el('button', 'table-button', '+'); plus.type = 'button'; plus.setAttribute('aria-label', 'Sumar una botella');
          plus.disabled = !item.disponible || item.cantidad >= item.stock;
          minus.onclick = () => item.cantidad <= 1 ? removeCartItem(item.producto_id, item.nombre) : updateCartQty(item.producto_id, item.cantidad - 1);
          plus.onclick = () => updateCartQty(item.producto_id, item.cantidad + 1);
          stepper.append(minus, qty, plus);

          const lineTotal = el('span', 'cart-line-total', Valerion.money(item.subtotal_centavos / 100));
          const del = el('button', 'table-button cart-remove-btn', 'Eliminar');
          del.type = 'button';
          del.onclick = () => removeCartItem(item.producto_id, item.nombre);

          controls.append(stepper, lineTotal, del);
          row.append(left, controls);
          host.append(row);
        });
      }

      const prog = $('#cart-shipping-progress');
      if (cart.envio_gratis_desde_centavos > 0 && cart.envio_centavos > 0) {
        const rem = Math.max(0, cart.envio_gratis_desde_centavos - cart.subtotal_centavos);
        prog.hidden = false;
        prog.textContent = rem > 0
          ? `Te faltan ${Valerion.money(rem / 100)} MXN para obtener envío gratis.`
          : '¡Tienes envío gratis asegurado en este pedido!';
      } else {
        prog.hidden = true;
      }

      $('#cart-subtotal').textContent = Valerion.money(cart.subtotal_centavos / 100) + ' MXN';
      $('#cart-shipping').textContent = cart.envio_centavos ? Valerion.money(cart.envio_centavos / 100) + ' MXN' : 'Gratis';
      $('#cart-total').textContent = Valerion.money(cart.total_centavos / 100) + ' MXN';

      const hasAddress = Boolean(meData && meData.direccion && meData.cp && meData.ciudad);
      $('#cart-address-preview').textContent = hasAddress
        ? 'Envío cifrado a: ' + formatAddress(meData)
        : 'Sin dirección de envío registrada.';
      $('#cart-address-warning').hidden = hasAddress;
      $('#cart-csrf').value = csrf;
      if (!$('#cart-checkout-key').value && crypto.randomUUID) {
        $('#cart-checkout-key').value = crypto.randomUUID();
      }
      $('#cart-pay-btn').disabled = !hasAddress || cart.total_botellas <= 0;
    } catch (e) {
      $('#cart-items-host').textContent = e.message;
    }
  }

  function resetCheckoutKey() {
    if (crypto.randomUUID) $('#cart-checkout-key').value = crypto.randomUUID();
  }

  async function updateCartQty(productId, qty) {
    try {
      await send(`/api/clientes/carrito/${productId}`, 'PUT', { cantidad: Math.max(0, qty) });
      resetCheckoutKey();
      await loadCart();
    } catch (e) { Valerion.toast(e.message); }
  }

  async function removeCartItem(productId, nombre) {
    try {
      await send(`/api/clientes/carrito/${productId}`, 'DELETE');
      resetCheckoutKey();
      Valerion.toast(nombre ? `${nombre} eliminado del carrito.` : 'Artículo eliminado del carrito.');
      await loadCart();
    } catch (e) { Valerion.toast(e.message); }
  }

  async function clearCart(items) {
    if (!items.length || !confirm('¿Vaciar todos los artículos de tu carrito?')) return;
    try {
      await Promise.all(items.map(it => send(`/api/clientes/carrito/${it.producto_id}`, 'DELETE')));
      resetCheckoutKey();
      Valerion.toast('Carrito vaciado.');
      await loadCart();
    } catch (e) { Valerion.toast(e.message); }
  }

  async function loadMiniCatalog() {
    if (catalogItems.length) { paintMiniCatalog(); return; }
    try {
      const data = await Valerion.request('/api/mezcales?page_size=12&sort=destacados');
      catalogItems = data.items || [];
      paintMiniCatalog();
    } catch (_) { }
  }

  function paintMiniCatalog() {
    const host = $('#mini-catalog-host');
    host.replaceChildren();
    catalogItems.forEach(p => {
      const card = el('div', 'mini-cat-card');
      const img = el('img'); img.src = Valerion.imageSize(p.imagen_url, 160); img.alt = ''; img.width = 48; img.height = 56; img.setAttribute('data-fallback', '');
      const info = el('div', 'mini-cat-info');
      info.append(
        el('strong', '', p.nombre),
        el('p', 'small', Valerion.money(p.precio) + ' MXN'),
        el('p', 'small muted', p.stock > 0 ? p.stock + ' disponibles' : 'Agotado')
      );
      const btn = el('button', 'table-button', p.stock > 0 ? '+ Agregar' : 'Agotado');
      btn.type = 'button';
      btn.disabled = p.stock <= 0 || p.availability !== 'available';
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await send('/api/clientes/carrito', 'POST', { producto_id: p.id, cantidad: 1 });
          Valerion.toast(p.nombre + ' agregado al carrito.');
          await loadCart();
        } catch (e) { Valerion.toast(e.message); }
        finally { btn.disabled = p.stock <= 0; }
      };
      card.append(img, info, btn);
      host.append(card);
    });
  }

  formAction(profile, async data => {
    await send('/api/clientes/perfil', 'PUT', {
      nombre: data.nombre,
      canal_preferido: data.canal_preferido,
      preferencia_contacto: profile.elements.preferencia_contacto.checked,
      direccion: data.direccion,
      colonia: data.colonia,
      cp: data.cp,
      ciudad: data.ciudad,
      estado: data.estado,
      referencias: data.referencias,
      recibe: data.recibe,
      telefono: data.telefono,
      latitud: data.latitud === '' ? null : Number(data.latitud),
      longitud: data.longitud === '' ? null : Number(data.longitud)
    });
    meData = await Valerion.request('/api/clientes/me');
    message.textContent = 'Perfil y datos de entrega actualizados.';
    Valerion.toast('Datos guardados de forma segura.');
  });

  formAction($('#password-form'), async data => {
    await send('/api/clientes/password', 'POST', data);
    location.assign('/cuenta/login');
  });

  $('#account-logout').onclick = async () => {
    try { await send('/api/clientes/logout', 'POST', {}); location.assign('/cuenta/login'); }
    catch (e) { message.textContent = e.message; }
  };

  $('#order-status-filter').onchange = renderHistoryOrders;
  $('#order-prev').onclick = () => { historyPage--; loadOrders(); };
  $('#order-next').onclick = () => { historyPage++; loadOrders(); };

  (async () => {
    try {
      meData = await Valerion.request('/api/clientes/me');
      csrf = meData.csrf;
      $('#client-welcome').textContent = 'Hola, ' + meData.nombre;
      for (const key of KEYS) {
        if (profile.elements[key]) profile.elements[key].value = meData[key] ?? '';
      }
      profile.elements.nombre.value = meData.nombre;
      profile.elements.email.value = meData.email;
      profile.elements.preferencia_contacto.checked = meData.preferencia_contacto;
      document.querySelectorAll('#panel-profile form button').forEach(b => { b.disabled = false; });
      message.textContent = 'Tus datos están protegidos con cifrado AES-256-GCM.';
      const hash = location.hash.replace('#', '');
      if (hash === 'carrito') switchTab('cart');
      else if (hash === 'perfil') switchTab('profile');
      else if (hash === 'historial') switchTab('history');
      await Promise.all([loadOrders(), loadCart()]);
    } catch (e) {
      message.textContent = e.message;
      if (e.status === 401) location.assign('/cuenta/login');
    }
  })();
})();
```[cite: 21]

---

## 2. `static / css / enhancements.css`

```css
:root{ --radius: 8px; --site - width: 1320px; --columns: 3 }.wrap{ max - width: var(--site - width) }.button,.product - picture,.custom - split img,.feature - cards article,.editorial - gallery img{ border - radius: var(--radius) }.product - grid{ grid - template - columns: repeat(var(--columns), minmax(0, 1fr)) }.product - grid >* { min- width: 0}.product - card{ transition:transform .2s }.product - card:hover{ transform: translateY(-4px) }.product - picture{ display: block; position: relative; overflow: hidden }.product - picture.photo - only img{ opacity: 1; object - fit: cover; transition:transform .4s }.product - card: hover.product - picture img{ transform: scale(1.03) }.product - picture.product - badge{ position: absolute; left: 14px; bottom: 14px; background: var(--paper); padding: 5px 12px; font - size: 10px; letter - spacing: 1px }.product - discover{ display: flex }.product - description{ display: -webkit - box; -webkit - line - clamp: 3; -webkit - box - orient: vertical; overflow: hidden }.site - header{ height: auto; min - height: 100px; gap: 30px; position: relative }.site - header nav{ display: flex; flex - wrap: wrap; justify - content: flex - end; gap: 12px 24px; font - size: 12px }.wordmark{ flex - shrink: 0 }.menu - toggle{ display: none }.category - filter{ display: flex; align - items: center; gap: 10px; font - size: 12px }.category - filter select{ padding: 8px 10px; background: transparent; border: 1px solid var(--line); color: var(--ink); max - width: 200px }.catalog - toolbar{ flex - wrap: wrap }.preview - banner{ background: #fff1c8; color:#56421e; padding: 12px 25px; text - align: center; font - size: 12px; position: sticky; top: 0; z - index: 20 }.preview - banner a{ font - weight: bold; margin - left: 20px }.contact - section{ display: grid; grid - template - columns: 1.1fr 1fr; gap: 100px; border - top: 1px solid var(--line) }.contact - intro{ max - width: 490px }.contact - details{ display: grid; gap: 25px }.contact - details > div{ border - bottom: 1px solid var(--line); padding - bottom: 18px }.contact - details.eyebrow{ display: block; margin - bottom: 8px }.contact - details a{ overflow - wrap: anywhere }.social - links{ display: flex; gap: 12px 20px; flex - wrap: wrap }.social - links a{ border - bottom: 1px solid currentColor }.whatsapp - float{ position: fixed; right: 25px; bottom: 22px; padding: 14px 20px; border - radius: 35px; background:#176745; color: white; font - size: 12px; box - shadow: 0 8px 24px #0003; z - index: 25 }.site - footer{ padding - bottom: 95px }.preserve - lines{ white - space: pre - line; overflow - wrap: anywhere }.custom - section{ padding: 90px 0; overflow - wrap: anywhere }.custom - section.rich - text{ max - width: 800px; margin - bottom: 30px }.align - center{ text - align: center }.align - center.rich - text{ margin - left: auto; margin - right: auto }.tone - light{ background: var(--cream) }.tone - dark{ background: var(--green); color: var(--cream) }.tone - dark.button{ background: var(--cream); color: var(--green) }.tone - sand{ background: var(--sand) }.spacing - compact{ padding: 45px 0 }.spacing - large{ padding: 130px 0 }.custom - split{ display: grid; grid - template - columns: 1fr 1fr; gap: 80px; align - items: center }.custom - split > img{ width: 100 %; max - height: 650px; object - fit: cover }.custom - split.image - right > img{ order: 2 }.editorial - gallery,.feature - cards{ display: grid; grid - template - columns: repeat(3, minmax(0, 1fr)); gap: 25px; margin: 35px 0 }.editorial - gallery figure{ margin: 0; min - width: 0 }.editorial - gallery img{ width: 100 %; aspect - ratio: 1; object - fit: cover }.editorial - gallery figcaption{ font - size: 13px; padding - top: 14px }.feature - cards article{ padding: 25px; border: 1px solid var(--line) }.feature - cards img{ width: 100 %; aspect - ratio: 3 / 2; margin - bottom: 22px }.feature - cards p{ font - size: 14px }.faq - list{ max - width: 900px; margin: 30px auto }.faq - list details{ border - bottom: 1px solid var(--line); padding: 22px 0; text - align: left }.faq - list summary{ cursor: pointer; font - size: 20px; font - family: var(--serif) }.faq - list p{ padding - top: 20px; margin - bottom: 0 }.product - page{ padding - top: 20px }.breadcrumbs{ display: flex; flex - wrap: wrap; gap: 12px; font - size: 11px; color: var(--muted); margin: 15px 0 35px }.product - detail - grid{ display: grid; grid - template - columns: 1.1fr 1fr; gap: 70px }.product - gallery{ min - width: 0 }.zoom - image{ border: 0; background: var(--sand); padding: 0; width: 100 %; position: relative; border - radius: var(--radius); overflow: hidden }.zoom - image > img{ width: 100 %; height: 580px; object - fit: contain }.zoom - image > span{ position: absolute; right: 15px; bottom: 15px; background: var(--paper); padding: 6px 12px; font - size: 11px }.gallery - thumbs{ display: flex; overflow: auto; gap: 10px; padding: 14px 3px }.gallery - thumbs button{ border: 1px solid transparent; flex: 0 0 75px; padding: 4px; background: var(--paper); border - radius: 5px }.gallery - thumbs button.selected{ border - color: var(--green) }.gallery - thumbs img{ width: 65px; height: 70px; object - fit: cover }.product - overview{ padding - top: 25px }.product - overview h1{ font - size: clamp(36px, 4vw, 60px); letter - spacing: -1.5px; overflow - wrap: anywhere }.product - overview.detail - price{ font - family: var(--serif); font - size: 28px; margin: 22px 0 }.product - actions{ display: flex; gap: 10px; flex - wrap: wrap; margin: 25px 0 }.product - specs{ margin: 30px 0 }.product - specs > div{ display: grid; grid - template - columns: 1fr 1fr; padding: 13px 0; border - bottom: 1px solid var(--line); font - size: 13px; gap: 15px; overflow - wrap: anywhere }.product - specs dt{ color: var(--muted) }.product - specs dd{ margin: 0; text - align: right }.availability{ font - size: 12px; display: inline - block; padding: 5px 12px; background: var(--sand) }.product - overview >.small{ margin: 25px 0 }.product - story{ max - width: 1000px; margin: 75px auto }.product - story section{ max - width: 780px; margin: 45px auto }.product - story figure{ margin: 40px 0 }.product - story img{ width: 100 %; height: auto; border - radius: var(--radius) }.product - story figcaption{ margin - top: 15px; text - align: center; font - size: 13px; color: var(--muted) }.lightbox{ width: min(1000px, 95vw); background:#16251d }.lightbox img{ max - height: 85vh; max - width: 100 %; margin: auto; object - fit: contain }.lightbox.dialog - close{ position: fixed; top: 30px; right: 30px }.product - story h2{ font - size: 38px }.product - story p{ font - size: 16px; line - height: 1.9 }.admin - sidebar{ z - index: 30 }.admin - sidebar.wordmark{ margin - bottom: 40px }.admin - main{ padding - bottom: 100px }.admin - heading h1{ max - width: 850px }.studio - tabs{ display: flex; gap: 7px; border - bottom: 1px solid var(--line); margin - bottom: 28px; overflow: auto }.studio - tabs button{ border: 0; background: transparent; padding: 18px 20px; font - size: 12px; white - space: nowrap; border - bottom: 3px solid transparent }.studio - tabs button[aria - selected= true]{ border - color: var(--green); font - weight: bold }.editor - panel{ padding: 32px; background: var(--paper); border: 1px solid var(--line); border - radius: 8px }.editor - panel h2{ font - size: 32px }.editor - panel h3{ font - size: 24px; margin - top: 35px }.editor - grid{ display: grid; grid - template - columns: repeat(2, minmax(0, 1fr)); gap: 22px; margin: 20px 0 }.editor - field{ display: flex; flex - direction: column; gap: 7px; min - width: 0; font - size: 12px }.field - title{ font - weight: 600 }.editor - field input: not([type = checkbox]),.editor - field textarea,.editor - field select{ width: 100 %; padding: 11px 12px; border: 1px solid #cdd3c6; background: #fff; color: var(--ink); border - radius: 5px; font - size: 13px; min - height: 44px }.editor - field textarea{ min - height: 100px; resize: vertical }.editor - field input[type = color]{ padding: 3px; max - width: 130px; cursor: pointer }.checkbox - field{ flex - direction: row - reverse; justify - content: flex - end; align - items: center; gap: 12px }.checkbox - field input{ width: 20px; height: 20px; accent - color: var(--green) }.editor - actions{ display: flex; gap: 10px; flex - wrap: wrap; margin: 15px 0 }.editor - actions.table - button,.item - bar.table - button{ font - size: 12px; padding: 7px 12px }.section - editor{ background: var(--paper); border: 1px solid var(--line); border - radius: 6px; margin: 14px 0 }.section - editor > summary{ padding: 20px; display: flex; gap: 20px; align - items: center; cursor: pointer }.section - editor > summary:after{ content: '＋'; margin - left: auto }.section - editor[open] > summary:after{ content: '−' }.section - index{ font - size: 12px; color: var(--copper) }.section - editor > summary strong{ font - size: 14px; font - weight: 500; overflow - wrap: anywhere }.section - editor - body{ padding: 0 25px 25px; border - top: 1px solid var(--line) }.add - section - bar{ display: flex; gap: 12px; justify - content: flex - end; margin - bottom: 30px }.add - section - bar select{ padding: 12px; border: 1px solid var(--line); border - radius: 5px; background: white; max - width: 100 %}.editor - item{ border: 1px solid var(--line); padding: 18px; background: #f8f9f4; margin: 15px 0; border - radius: 7px }.editor - item >.editor - field{ margin - top: 15px }.item - bar{ display: flex; gap: 6px; align - items: center }.item - bar strong{ margin - right: auto; color: var(--copper); font - size: 12px }.editor - image{ background: #edf0e7; border - radius: 6px; padding: 18px; margin: 18px 0 }.editor - image > img{ width: 160px; height: 120px; object - fit: contain; margin: 15px 0 }.file - label{ display: block; font - size: 12px; font - weight: 600 }.file - label input{ display: block; margin: 10px 0; max - width: 100 %; font - size: 12px }.editor - image.small{ margin: 6px 0; font - size: 11px }.studio - save - bar{ position: sticky; bottom: 15px; margin - top: 30px; padding: 18px 20px; background: #fffefaf7; backdrop - filter: blur(12px); border: 1px solid var(--line); box - shadow: 0 5px 25px #0001; border - radius: 8px; display: flex; gap: 14px; align - items: center; z - index: 15 }.studio - save - bar > div{ margin - right: auto }.studio - save - bar strong{ font - size: 12px; display: block; font - weight: 500 }.studio - save - bar small{ font - size: 10px; color: var(--muted) }.studio - save - bar.button{ padding: 12px 16px; font - size: 12px }.history - row{ background: white; border: 1px solid var(--line); padding: 20px; display: flex; justify - content: space - between; align - items: center; gap: 20px; font - size: 13px; margin: 12px 0 }.advanced - inside{ padding: 0 24px 24px }.gallery - edit - list{ display: grid; grid - template - columns: 1fr 1fr; gap: 16px }.gallery - edit - list >.editor - item{ margin: 0 }.gallery - edit - list >.button{ align - self: start; justify - self: start }.edit - dialog{ width: 1000px }.admin - mobile - nav{ flex - wrap: wrap }.admin - page.notice{ font - size: 12px }.content - fields >.checkbox - field{ padding: 10px 0 }.content - section summary{ font - size: 14px }.admin - page.button{ border - radius: 5px }.table - button{ cursor: pointer }.gallery - edit - list.editor - image{ padding: 12px }.gallery - edit - list.editor - item{ padding: 12px }.gallery - edit - list.item - bar{ gap: 2px }.gallery - edit - list.item - bar.table - button{ padding: 4px 8px }.toast{ z - index: 1000 } @media(max - width: 1100px) {.site - header{ gap: 25px }.site - header nav{ gap: 12px 16px }.product - detail - grid{ gap: 35px }.zoom - image > img{ height: 480px }.contact - section{ gap: 50px }.custom - split{ gap: 35px }.studio - save - bar small{ display: none }.product - grid{ grid - template - columns: repeat(2, minmax(0, 1fr)) } } @media(max - width: 800px) {.site - header{ min - height: 85px }.menu - toggle{ display: block; background: none; border: 1px solid var(--line); padding: 6px 12px; font - size: 22px; margin - left: auto; border - radius: 5px }.site - header nav{ display: none; position: absolute; top: 100 %; right: 0; left: 0; padding: 20px; z - index: 20; background: var(--paper); box - shadow: 0 15px 35px #0002; border: 1px solid var(--line) }.site - header nav.open{ display: flex; flex - direction: column; align - items: stretch; gap: 4px }.site - header nav a{ padding: 10px; font - size: 14px }.product - detail - grid{ grid - template - columns: 1fr; gap: 20px }.product - overview{ padding - top: 0 }.zoom - image > img{ height: 470px }.contact - section{ grid - template - columns: 1fr; gap: 35px }.custom - split{ grid - template - columns: 1fr; gap: 35px }.custom - split.image - right > img{ order: 0 }.editorial - gallery,.feature - cards{ grid - template - columns: repeat(2, minmax(0, 1fr)) }.editor - grid{ gap: 15px }.studio - save - bar{ bottom: 8px }.whatsapp - float{ right: 15px; bottom: 15px; font - size: 11px; padding: 12px 16px }.admin - sidebar.wordmark{ margin: 0 }.section - editor > summary{ gap: 12px }.add - section - bar{ justify - content: stretch }.add - section - bar select{ flex: 1 }.preview - banner{ font - size: 10px }.preview - banner a{ display: block; margin: 0 } } @media(max - width: 600px) {.product - grid,.editorial - gallery,.feature - cards{ grid - template - columns: 1fr }.product - title - row{ gap: 15px }.product - title - row h3{ font - size: 26px }.category - filter{ justify - content: space - between }.section - editor > summary{ padding: 18px 14px }.section - editor > summary strong{ font - size: 13px }.section - editor - body{ padding: 0 15px 20px }.studio - tabs button{ padding: 12px 15px }.editor - panel{ padding: 20px 15px }.editor - grid{ grid - template - columns: 1fr }.editor - panel h2{ font - size: 28px }.studio - save - bar{ padding: 12px; gap: 10px; flex - wrap: wrap }.studio - save - bar > div{ width: 100 %}.studio - save - bar.button{ flex: 1; font - size: 11px; padding: 10px }.add - section - bar{ flex - wrap: wrap }.add - section - bar.button{ width: 100 %}.gallery - edit - list{ grid - template - columns: 1fr }.advanced - inside{ padding: 0 16px 20px }.edit - dialog{ padding: 22px 16px }.editor - item{ padding: 12px }.product - story{ margin: 40px auto }.product - story h2{ font - size: 32px }.product - story p{ font - size: 14px }.zoom - image > img{ height: 400px }.product - actions.button{ width: 100 %; justify - content: center }.custom - section{ padding: 55px 0 }.spacing - compact{ padding: 30px 0 }.spacing - large{ padding: 80px 0 }.custom - section h2{ font - size: 37px }.breadcrumbs{ font - size: 10px }.history - row{ flex - direction: column; align - items: flex - start }.footer - bottom > a{ display: inline - block; padding: 10px 0 }.section - editor.status - badge{ font - size: 8px }.table - footer{ font - size: 10px }.product - overview h1{ font - size: 40px } }.pagination{ display: flex; gap: 16px; align - items: center; justify - content: center; flex - wrap: wrap; margin: 24px 0 }.system - grid{ display: grid; gap: 24px }.system - card{ padding: 24px; background: white; border: 1px solid #d9ded8; border - radius: 12px }.system - assets{ display: grid; grid - template - columns: repeat(auto - fill, minmax(200px, 1fr)); gap: 16px }.system - assets img{ width: 100 %; height: 150px; object - fit: contain }.system - assets article{ border: 1px solid #ddd; padding: 12px; border - radius: 8px }.system - card pre{ white - space: pre - wrap; overflow - wrap: anywhere }.system - card button{ margin: 8px 8px 8px 0 }.system - card h2{ font - size: clamp(1.5rem, 2.2vw, 2rem); margin: 0 0 16px; line - height: 1.2 }.admin - sidebar > button#logout{ color: #f7f5ee; border - color:#97b2a5; margin - top: 24px }.system - card ol{ padding - left: 22px }.system - card li{ margin: 10px 0 }.system - card summary{ cursor: pointer }.account - wrap{ padding - top: 60px; padding - bottom: 80px; min - height: 65vh }.account - columns{ display: grid; grid - template - columns: repeat(auto - fit, minmax(min(100 %, 320px), 1fr)); gap: 24px }.account - card{ background: #fff; border: 1px solid #d9ded8; padding: clamp(20px, 4vw, 36px); border - radius: 12px; overflow - wrap: anywhere }.account - wrap > section{ max - width: 560px; margin: auto }.account - card h1{ font - size: clamp(30px, 5vw, 44px); line - height: 1.2 }.account - card h2{ font - size: 28px; margin: 0 0 20px }.account - card form{ display: grid; gap: 20px }.account - card label{ display: grid; gap: 8px }.account - card input{ width: 100 %; padding: 12px; border: 1px solid #a5b5ac; border - radius: 6px; font: inherit }.account - card.check - label{ display: flex; align - items: flex - start }.account - card input[type = checkbox]{ width: 20px; flex - shrink: 0 }.account - card hr{ margin: 28px 0; border: 0; border - top: 1px solid #ddd }.account - card input[readonly]{ background: #f1f4f1 }.account - wrap > section.account - card - wide{ max - width: 740px }.form - grid - 2{ display: grid; grid - template - columns: repeat(2, minmax(0, 1fr)); gap: 16px }.security - badge{ display: flex; gap: 14px; align - items: flex - start; padding: 14px 16px; margin: 16px 0 22px; background: #f2f6f3; border: 1px solid #c8d7ce; border - radius: 8px; color: var(--green) }.security - badge.compact{ align - items: center; padding: 10px 14px; margin: 0 0 18px }.security - badge p{ margin: 4px 0 0 }.shipping - onboarding,.delivery - fieldset{ border: 1px solid #d4ddd7; border - radius: 8px; padding: 16px 18px; background: #fafbf9 }.shipping - onboarding > summary,.delivery - fieldset > legend{ display: inline - flex; align - items: center; gap: 8px; font - weight: 600; cursor: pointer; color: var(--green); padding: 0 4px }.shipping - fields,.delivery - fieldset{ display: grid; gap: 14px; margin - top: 12px }.account - card select{ width: 100 %; padding: 12px; border: 1px solid #a5b5ac; border - radius: 6px; background: #fff; font: inherit; color: inherit }.password - hint - row{ display: flex; justify - content: space - between; align - items: center; gap: 12px; flex - wrap: wrap }.password - pill{ font - size: 11px; padding: 4px 10px; border - radius: 999px; background: #eef1ee; color: var(--muted) }.password - pill[data - level=weak]{ background: #fcebe9; color:#8b2c24 }.password - pill[data - level=good]{ background: #eef5ea; color:#245b3b }.password - pill[data - level=strong]{ background: #e1f0e8; color:#173f33; font - weight: 600 }.icon - svg{ flex - shrink: 0; vertical - align: middle }.button - icon{ display: inline - flex; align - items: center; gap: 10px }.contact - item - row{ display: flex; align - items: flex - start; gap: 14px }.contact - icon{ display: inline - flex; align - items: center; justify - content: center; width: 38px; height: 38px; border - radius: 50 %; background: var(--sand); color: var(--green); flex - shrink: 0; margin - top: 2px }.contact - item - row p{ margin: 0 }.social - pill{ display: inline - flex; align - items: center; gap: 8px; padding: 9px 15px; border: 1px solid var(--line); border - radius: 999px; background: var(--paper); font - size: 13px; transition:background .2s, color .2s, border - color .2s }.social - pill:hover{ background: var(--green); color: var(--cream); border - color: var(--green) }.footer - social - link{ display: inline - flex; align - items: center; gap: 6px }.whatsapp - float{ display: inline - flex; align - items: center; gap: 8px; font - weight: 600 } @media(max - width: 640px) {.form - grid - 2{ grid - template - columns: 1fr } }.nav - cart - link{ display: inline - flex; align - items: center; gap: 6px }.cart - badge{ display: inline - flex; align - items: center; justify - content: center; min - width: 20px; height: 20px; padding: 0 6px; border - radius: 999px; background: var(--copper); color: #fff; font - size: 11px; font - weight: 700 }.inv - top - actions{ display: flex; gap: 10px; flex - wrap: wrap }.inv - metrics{ grid - template - columns: repeat(auto - fit, minmax(200px, 1fr)) }.metric - warn strong{ color: #b07625 }.inv - toolbar{ display: flex; gap: 12px; flex - wrap: wrap; justify - content: space - between; align - items: center; margin - bottom: 14px }.inv - search{ flex: 1; min - width: 220px }.inv - filters{ display: flex; gap: 10px; flex - wrap: wrap }.inv - filters select{ padding: 10px 12px; border: 1px solid var(--line); border - radius: 6px; background: #fff; color: var(--ink) }.qty - stepper{ display: inline - flex; align - items: center; gap: 6px }.qty - val{ min - width: 28px; text - align: center; font - weight: 700; font - size: 13px }.stock - pill - ok{ background: #e4f3eb; color:#175a3a; border: 1px solid #b9dfc9 }.stock - pill - low{ background: #fdf3e1; color:#9a6217; border: 1px solid #ebd1a0 }.stock - pill - out{ background: #fcebe9; color:#8b2c24; border: 1px solid #e6b8b3 }.inv - kardex - box{ margin - top: 24px }.delta - pos{ color:#175a3a; font - weight: 700 }.delta - neg{ color:#8b2c24; font - weight: 700 }.inv - dialog{ width: min(620px, 95vw) }.inv - form{ display: grid; gap: 16px }.inv - form label{ display: grid; gap: 6px; font - size: 13px }.inv - form input,.inv - form select{ width: 100 %; padding: 10px 12px; border: 1px solid #a5b5ac; border - radius: 6px; font: inherit }.form - grid - 3{ display: grid; grid - template - columns: repeat(3, minmax(0, 1fr)); gap: 12px }.add - cart - box{ display: flex; flex - wrap: wrap; align - items: center; gap: 12px; width: 100 %; padding: 14px; border: 1px solid var(--line); border - radius: 8px; background: #fafbf9; margin - bottom: 8px }.qty - inline{ display: inline - flex; align - items: center; gap: 8px; font - size: 13px; font - weight: 600 }.qty - inline input{ width: 70px; padding: 8px; border: 1px solid #a5b5ac; border - radius: 6px; text - align: center; font: inherit }.buy - now - form{ display: grid; gap: 12px; width: 100 %}.client - header - row{ display: flex; justify - content: space - between; align - items: flex - end; gap: 20px; flex - wrap: wrap; margin - bottom: 24px; border - bottom: 1px solid var(--line); padding - bottom: 18px }.client - tabs{ display: flex; gap: 8px; flex - wrap: wrap; background: var(--sand); padding: 6px; border - radius: 10px }.client - tabs button{ border: 0; background: transparent; padding: 9px 14px; border - radius: 7px; font - size: 13px; color: var(--muted); cursor: pointer; display: inline - flex; align - items: center; gap: 6px }.client - tabs button[aria - selected= true]{ background: #fff; color: var(--green); font - weight: 600; box - shadow: 0 1px 4px #0001 }.verify - banner{ margin - bottom: 20px }.orders - stack{ display: grid; gap: 18px }.order - card - head{ display: flex; justify - content: space - between; align - items: flex - start; gap: 14px; flex - wrap: wrap; border - bottom: 1px solid var(--line); padding - bottom: 14px; margin - bottom: 16px }.order - head - right{ display: flex; align - items: center; gap: 12px; flex - wrap: wrap }.order - price{ font - family: var(--serif); font - size: 22px; color: var(--green) }.order - stepper{ list - style: none; padding: 0; margin: 18px 0; display: grid; grid - template - columns: repeat(5, minmax(0, 1fr)); gap: 8px }.order - stepper li{ display: flex; flex - direction: column; align - items: center; text - align: center; gap: 6px }.step - dot{ width: 30px; height: 30px; border - radius: 50 %; display: inline - flex; align - items: center; justify - content: center; font - size: 12px; font - weight: 700; border: 2px solid var(--line); background: #fff; color: var(--muted) }.step - done.step - dot{ background: var(--green); border - color: var(--green); color: #fff }.step - active.step - dot{ background: var(--copper); border - color: var(--copper); color: #fff }.step - label{ font - size: 11px; color: var(--muted) }.step - active.step - label{ color: var(--copper); font - weight: 700 }.step - done.step - label{ color: var(--ink) }.tracking - grid{ display: grid; grid - template - columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin: 16px 0 }.tracking - box{ background: #fafbf9; border: 1px solid var(--line); border - radius: 8px; padding: 14px 16px }.guide - row{ display: flex; align - items: center; gap: 10px; flex - wrap: wrap; margin: 8px 0 }.guide - code{ background: #fff; border: 1px solid var(--line); padding: 4px 10px; border - radius: 5px; font - size: 12px }.order - actions - row{ display: flex; gap: 10px; flex - wrap: wrap; margin - top: 12px }.history - toolbar{ display: flex; justify - content: space - between; align - items: center; gap: 12px; flex - wrap: wrap; margin - bottom: 16px }.history - toolbar select{ padding: 9px 12px; border: 1px solid var(--line); border - radius: 6px; background: #fff }.history - order - item{ border: 1px solid var(--line); border - radius: 8px; overflow: hidden }.history - order - item > summary{ padding: 14px 16px; display: flex; justify - content: space - between; align - items: center; gap: 12px; flex - wrap: wrap; cursor: pointer; background: #fafbf9 }.history - order - body{ padding: 14px 16px; border - top: 1px solid var(--line) }.order - items - mini{ margin: 0 0 10px; padding - left: 18px; font - size: 13px }.cart - layout{ display: grid; grid - template - columns: 1.3fr .9fr; gap: 24px; align - items: start }.cart - main - col{ display: grid; gap: 20px }.cart - item - row{ display: flex; justify - content: space - between; align - items: center; gap: 14px; padding: 14px 0; border - bottom: 1px solid var(--line) }.cart - item - info{ display: flex; align - items: center; gap: 12px }.cart - item - info img{ border - radius: 6px; object - fit: cover }.mini - catalog - grid{ display: grid; grid - template - columns: repeat(auto - fill, minmax(230px, 1fr)); gap: 12px }.mini - cat - card{ display: flex; align - items: center; gap: 10px; padding: 12px; border: 1px solid var(--line); border - radius: 8px; background: #fafbf9 }.mini - cat - card img{ border - radius: 5px; object - fit: cover }.mini - cat - info{ flex: 1; min - width: 0 }.mini - cat - info p{ margin: 2px 0 }.cart - totals{ margin: 16px 0; border - top: 1px solid var(--line); border - bottom: 1px solid var(--line); padding: 12px 0 }.cart - totals > div{ display: flex; justify - content: space - between; padding: 5px 0; font - size: 14px }.cart - totals dd{ margin: 0 }.cart - total - row{ font - weight: 700; font - size: 17px; color: var(--green); border - top: 1px solid var(--line); margin - top: 8px; padding - top: 10px }.order - state - pagada,.order - state - entregada{ background: #e4f3eb; color:#175a3a }.order - state - en_preparacion,.order - state - enviada{ background: #fdf3e1; color:#9a6217 }.order - state - cancelada{ background: #fcebe9; color:#8b2c24 }.sales - order - card{ display: grid; gap: 12px }.sales - total{ font - family: var(--serif); font - size: 20px; color: var(--green); margin: 0 }.ticket - dialog{ width: min(620px, 95vw) }.ticket - sheet{ display: grid; gap: 14px }.ticket - head{ border - bottom: 1px solid var(--line); padding - bottom: 12px }.ticket - brand{ font - family: var(--serif); letter - spacing: 3px; font - size: 18px; color: var(--green) }.ticket - meta p{ margin: 4px 0; font - size: 13px }.ticket - table{ width: 100 %; border - collapse: collapse; font - size: 13px }.ticket - table th,.ticket - table td{ padding: 8px 4px; border - bottom: 1px solid var(--line); text - align: left }.ticket - table th: last - child,.ticket - table td: last - child{ text - align: right } @media(max - width: 900px) {.cart - layout,.tracking - grid{ grid - template - columns: 1fr }.order - stepper{ grid - template - columns: 1fr }.order - stepper li{ flex - direction: row; text - align: left } } @media(max - width: 640px) {.form - grid - 3{ grid - template - columns: 1fr } } @media print{ body >*: not(#ticket - dialog){ display: none!important } #ticket - dialog{ position: static; border: 0; box - shadow: none; width: 100 %; max - width: 100 %}.no - print{ display: none!important } }.account - wrap >.client - panel,.account - wrap >.verify - banner{ max - width: none; width: 100 %; margin: 0 }.cart - layout{ display: grid; grid - template - columns: minmax(0, 1.55fr) minmax(300px, .95fr); gap: 24px; align - items: start }.cart - main - col,.cart - summary - card{ min - width: 0 }.cart - summary - card{ position: sticky; top: 24px }.cart - head - actions{ display: flex; justify - content: flex - end; margin - bottom: 8px }.cart - item - row{ display: flex; justify - content: space - between; align - items: center; gap: 16px; flex - wrap: wrap; padding: 16px 0; border - bottom: 1px solid var(--line) }.cart - item - info{ display: flex; align - items: center; gap: 14px; flex: 1 1 240px; min - width: 0 }.cart - item - controls{ display: flex; align - items: center; gap: 12px; flex - wrap: wrap; margin - left: auto }.cart - line - total{ font - weight: 700; color: var(--green); min - width: 96px; text - align: right; font - size: 14px }.cart - remove - btn{ font - size: 12px; padding: 6px 12px; margin - right: 0; color:#8b2c24; border - color: #e6b8b3; background: #fff8f7 }.cart - remove - btn:hover{ background: #fcebe9 } @media(max - width: 960px) {.cart - layout{ grid - template - columns: 1fr }.cart - summary - card{ position: static } }
```[cite: 22]

---

Después de reemplazar ambos archivos, recompila y sube a Render desde la carpeta `valerion - despliegue`:

```bash
python scripts / build_assets.py
git add static / css / enhancements.css static / js / account.js static / build
git commit - m "Corregir ancho del carrito y agregar botones de eliminar y vaciar"
git push origin main