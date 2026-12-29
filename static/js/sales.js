'use strict';
(() => {
  let page = 1;
  let csrf = '';
  const byId = id => document.getElementById(id);
  const status = byId('sales-status');
  const states = {
    pendiente: 'Pendiente',
    pagada: 'Pagada',
    en_preparacion: 'En preparación',
    enviada: 'Enviada',
    entregada: 'Entregada',
    cancelada: 'Cancelada'
  };
  function element(tag, text, cls = '') {
    const el = document.createElement(tag);
    if (text !== undefined && text !== '') el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  function card(order) {
    const box = element('article', '', 'account-card sales-order-card');
    const head = element('div', '', 'order-card-head');
    head.append(
      element('h2', 'Pedido #' + order.id),
      element('span', states[order.estado] || order.estado, 'status-badge order-state-' + order.estado)
    );
    box.append(head);

    const itemsList = element('ul', '', 'order-items-mini');
    (order.items || []).forEach(it => {
      itemsList.append(element('li', `${it.cantidad}× ${it.producto_nombre} (${Valerion.money((it.precio_unitario_centavos * it.cantidad) / 100)})`));
    });
    box.append(itemsList);

    const totalText = Valerion.money(order.monto_centavos / 100) + (order.costo_envio_centavos ? ` (incluye envío ${Valerion.money(order.costo_envio_centavos / 100)})` : '');
    box.append(
      element('p', totalText, 'sales-total'),
      element('p', [order.cliente, order.email].filter(Boolean).join(' · '), 'small'),
      element('p', 'Entrega: ' + (order.direccion_envio || 'Sin dirección registrada'), 'small muted')
    );

    const labelState = element('label', 'Estado del pedido');
    const select = element('select');
    for (const [value, name] of Object.entries(states)) select.add(new Option(name, value));
    select.value = order.estado;
    labelState.append(select);

    const trackGrid = element('div', '', 'form-grid-2');
    const lblCarrier = element('label', 'Paquetería');
    const inpCarrier = element('input');
    inpCarrier.placeholder = 'DHL, Estafeta, FedEx…';
    inpCarrier.maxLength = 80;
    inpCarrier.value = order.paqueteria || '';
    lblCarrier.append(inpCarrier);

    const lblGuide = element('label', 'Número de guía');
    const inpGuide = element('input');
    inpGuide.placeholder = 'Ej. DHL-8849-2031-MX';
    inpGuide.maxLength = 120;
    inpGuide.value = order.guia_rastreo || '';
    lblGuide.append(inpGuide);
    trackGrid.append(lblCarrier, lblGuide);

    const lblNotes = element('label', 'Notas de envío para el cliente (opcional)');
    const inpNotes = element('input');
    inpNotes.placeholder = 'Ej. Empaque reforzado · entrega estimada 2–3 días';
    inpNotes.maxLength = 300;
    inpNotes.value = order.notas_envio || '';
    lblNotes.append(inpNotes);

    const save = element('button', 'Guardar estado y enviar correo', 'button secondary');
    save.type = 'button';
    save.onclick = async () => {
      save.disabled = true;
      try {
        await Valerion.request('/api/admin/ordenes/' + order.id + '/estado', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
          body: JSON.stringify({
            estado: select.value,
            paqueteria: inpCarrier.value.trim(),
            guia_rastreo: inpGuide.value.trim(),
            notas_envio: inpNotes.value.trim()
          })
        });
        Valerion.toast(`Pedido #${order.id} actualizado (${states[select.value]}).`);
        await load();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        save.disabled = false;
      }
    };
    box.append(labelState, trackGrid, lblNotes, save);
    return box;
  }
  async function load() {
    byId('prev').disabled = byId('next').disabled = true;
    try {
      const data = await Valerion.request('/api/admin/ventas?page_size=20&page=' + page);
      byId('sales-list').replaceChildren(...data.orders.map(card));
      byId('orders-count').textContent = data.metrics.orders;
      byId('orders-amount').textContent = Valerion.money(data.metrics.amount_centavos / 100);
      byId('active-count').textContent = data.metrics.customers;
      byId('prev').disabled = page === 1;
      byId('next').disabled = page * 20 >= data.metrics.orders;
      status.textContent = data.orders.length ? 'Página ' + page : 'Aún no hay pedidos.';
    } catch (error) {
      status.textContent = error.message;
      if (error.status === 401) location.assign('/admin/login');
    }
  }
  byId('prev').onclick = () => { page--; load(); };
  byId('next').onclick = () => { page++; load(); };
  Valerion.request('/api/auth/me')
    .then(me => { csrf = me.csrf_token; return load(); })
    .catch(error => { status.textContent = error.message; });
})();
