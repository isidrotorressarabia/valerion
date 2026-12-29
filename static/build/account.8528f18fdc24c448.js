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