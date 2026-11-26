import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import MesaInventory from './MesaInventory';

const state = {
  zonas: [{ id: 'Z1', nombre: 'C66' }, { id: 'Z2', nombre: 'Mesa' }],
  articulos: [{ id: 'A1', nombre: 'TAPA', color: 'AZUL' }],
  mangas: [{ codigo: 'C66-001', articulo: 'A1', zona: 'Z1', estado: 'disponible', neto: null }],
  sesiones: [],
  pendientes: [{ codigo: 'MESA-001', articulo: 'TAPA', zona: 'Z2', estado: 'pendiente', bruto: '', tara: '0', neto: null }],
  movimientos: [{ id: 'MOV-1', codigo: 'MESA-001', estado: 'pendiente' }],
};

const answer = (value, status = 200) => Promise.resolve({
  ok: status >= 200 && status < 300,
  status,
  json: () => Promise.resolve(value),
});

const stubFetch = (fetcher) => vi.stubGlobal('fetch', (url, options) =>
  url === '/api/mesa/balanza'
    ? answer({ modo: 'manual', disponible: false, base: null, kg: null, mensaje: 'Entrada manual explícita' })
    : fetcher(url, options));

afterEach(() => vi.unstubAllGlobals());

describe('MesaInventory', () => {
  it('mantiene el visor Accura visible desde el inicio en ambas pestañas y usa un solo escáner', async () => {
    const fetcher = vi.fn((url) => url.endsWith('/estado') ? answer(state) : answer({}));
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);

    await screen.findByRole('region', { name: 'Visor Accura' });
    expect(screen.getAllByLabelText('Escanear manga')).toHaveLength(1);
    expect(screen.getByRole('tab', { name: 'Repesaje de inventario' })).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: /Pesajes pendientes/ }));
    expect(screen.getByRole('region', { name: 'Visor Accura' })).toBeTruthy();
    expect(screen.getAllByLabelText('Escanear manga')).toHaveLength(1);
  });

  it('inicia en repesaje, cuenta solo mangas por pesar y conserva el pesaje al alternar pestañas', async () => {
    const tabState = {
      ...state,
      pendientes: [
        state.pendientes[0],
        { codigo: 'MESA-002', articulo: 'TAPA', zona: 'Z2', estado: 'PESADA_PENDIENTE_CONFIRMACION', bruto: '10.000', tara: '1.500', neto: '8.500' },
      ],
    };
    const fetcher = vi.fn((url) => url.endsWith('/estado') ? answer(tabState) : answer({}));
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    expect((await screen.findByRole('tab', { name: 'Repesaje de inventario' })).getAttribute('aria-selected')).toBe('true');
    const reweighTab = screen.getByRole('tab', { name: 'Repesaje de inventario' });
    const pendingTab = screen.getByRole('tab', { name: /Pesajes pendientes/ });
    expect(pendingTab.textContent).toContain('1');
    expect(reweighTab.tabIndex).toBe(0);
    expect(pendingTab.tabIndex).toBe(-1);
    expect(screen.getAllByLabelText('Escanear manga')).toHaveLength(1);
    fireEvent.keyDown(reweighTab, { key: 'ArrowRight' });
    expect(pendingTab.getAttribute('aria-selected')).toBe('true');
    await waitFor(() => expect(document.activeElement).toBe(pendingTab));
    fireEvent.keyDown(pendingTab, { key: 'Home' });
    expect(reweighTab.getAttribute('aria-selected')).toBe('true');
    await waitFor(() => expect(document.activeElement).toBe(reweighTab));
    fireEvent.click(pendingTab);
    fireEvent.click(await screen.findByRole('button', { name: /MESA-001/ }));
    expect(screen.getByText(/Por confirmar/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Peso bruto (kg)'), { target: { value: '10,000' } });
    fireEvent.click(screen.getByRole('tab', { name: 'Repesaje de inventario' }));
    expect(screen.queryByLabelText('Peso bruto (kg)')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: /Pesajes pendientes/ }));
    expect(screen.getByLabelText('Peso bruto (kg)').value).toBe('10,000');
  });

  it.each([
    ['local', { estado: 'PENDIENTE_REPESAJE' }],
    ['central', { estado: 'PENDIENTE_PESAJE', reaparecida: true }],
  ])('reconoce una manga reaparecida en la cola %s', async (_, registro) => {
    const reaparecida = {
      ...state,
      pendientes: [{ codigo: 'MESA-REAP-001', articulo: 'A1', zona: 'Z2', ...registro, bruto: '', tara: '0', neto: null }],
    };
    const fetcher = vi.fn((url) => url.endsWith('/estado') ? answer(reaparecida) : answer({}));
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Pesajes pendientes/ }));
    expect(await screen.findByText('Reaparecida')).toBeTruthy();
  });

  it('resuelve el JSON compacto del QR HID a la identidad humana en C66 y mesa', async () => {
    const qr = '{"v":1,"label_id":"00000000-0000-4000-8000-000000000123"}';
    const labeledState = {
      ...state,
      mangas: [{ ...state.mangas[0], label_id: '00000000-0000-4000-8000-000000000123', qr_value: qr, aliases: ['C66-001', qr] }],
      pendientes: [{ ...state.pendientes[0], label_id: '00000000-0000-4000-8000-000000000456', qr_value: '{"v":1,"label_id":"00000000-0000-4000-8000-000000000456"}' }],
      sesiones: [{ id: 'S1', zona: 'Z1', estado: 'abierta', lecturas: [] }],
    };
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(labeledState);
      if (url.endsWith('/lecturas') && options?.method === 'POST') return answer({ mensaje: 'ok' });
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="c66" />);
    await screen.findByRole('heading', { name: 'Inventario C66' });
    fireEvent.change(screen.getByLabelText('Zona'), { target: { value: 'Z1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Iniciar sesión C66' }));
    const scanner = await screen.findByLabelText('Escanear QR de manga');
    fireEvent.change(scanner, { target: { value: qr } });
    fireEvent.submit(scanner.closest('form'));
    await screen.findByText(/C66-001 · ok/);
    expect(JSON.parse(fetcher.mock.calls.find(([url]) => url.endsWith('/lecturas'))[1].body).codigo).toBe('C66-001');
  });

  it('abre sesión C66, conserva el lector enfocado y permite aceptar discrepancia de zona', async () => {
    let discrepancy = true;
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer({ ...state, sesiones: [{ id: 'S1', zona: 'Z1', estado: 'abierta', lecturas: [] }] });
      if (url.endsWith('/sesiones') && options?.method === 'POST') return answer({ id: 'S1' });
      if (url.endsWith('/lecturas') && options?.method === 'POST' && discrepancy) {
        discrepancy = false;
        return answer({ error: 'La zona no coincide', zona_anterior: 'Z2' }, 409);
      }
      if (url.endsWith('/lecturas') && options?.method === 'POST') return answer({ mensaje: 'ok' });
      return answer({});
    });
    stubFetch(fetcher);

    render(<MesaInventory initialView="c66" />);
    await screen.findByRole('heading', { name: 'Inventario C66' });
    await screen.findByRole('option', { name: 'C66' });
    fireEvent.change(screen.getByLabelText('Zona'), { target: { value: 'Z1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Iniciar sesión C66' }));
    await waitFor(() => expect(screen.getByLabelText('Zona').disabled).toBe(true));
    const scanner = await screen.findByLabelText('Escanear QR de manga');
    fireEvent.change(scanner, { target: { value: 'C66-001' } });
    fireEvent.submit(scanner.closest('form'));
    await screen.findByText('La zona no coincide');
    expect(screen.getByRole('button', { name: /Sí, registrar en/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Sí, registrar en/ }));
    await screen.findByText(/C66-001 registrada en/);
    const lectureCall = fetcher.mock.calls.filter(([url]) => url.endsWith('/sesiones/S1/lecturas'));
    expect(JSON.parse(lectureCall[1][1].body)).toMatchObject({ codigo: 'C66-001', confirmar_zona: true, zona_anterior: 'Z2' });
  });

  it('pesa un pendiente con bruto/tara, muestra el mismo QR y confirma con motivo', async () => {
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url.endsWith('/pesajes')) return answer({ codigo: 'MESA-001', neto: '8.500' });
      if (url.endsWith('/confirmaciones')) return answer({ codigo: 'MESA-001', movimiento_id: 1 });
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Pesajes pendientes/ }));
    await screen.findByRole('button', { name: /MESA-001/ });
    fireEvent.click(screen.getByRole('button', { name: /MESA-001/ }));
    fireEvent.change(screen.getByLabelText('Peso bruto (kg)'), { target: { value: '10,000' } });
    fireEvent.change(screen.getByLabelText('Tara (kg)'), { target: { value: '1,500' } });
    fireEvent.click(screen.getByRole('button', { name: 'Registrar pesaje' }));
    await screen.findByRole('img', { name: 'Etiqueta de MESA-001' });
    const image = screen.getByRole('img', { name: 'Etiqueta de MESA-001' });
    expect(image.getAttribute('src')).toContain('/etiquetas/MESA-001/pesaje.svg?formato=50x50');
    fireEvent.change(screen.getByLabelText('Motivo de confirmación'), { target: { value: 'Retorno recibido en mesa' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirmar ingreso' }));
    await screen.findByText('Ingreso MESA-001 confirmado.');
    expect(screen.queryByText('Comprobante AJ-0001')).toBeNull();
    const confirmCall = fetcher.mock.calls.find(([url]) => url.endsWith('/confirmaciones'));
    expect(JSON.parse(confirmCall[1].body)).toMatchObject({ codigo: 'MESA-001', motivo: 'Retorno recibido en mesa' });
  });

  it('selecciona una cola Windows y envía dos copias sin crear otro pesaje', async () => {
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url === '/api/mesa/printer/status') return answer({ available: ['TSC-ESTACION-2'], connected: true });
      if (url.endsWith('/pesajes')) return answer({ codigo: 'MESA-001', neto: '8.500' });
      if (url.endsWith('/etiquetas/MESA-001/pesaje/print')) return answer({ status: 'QUEUED', printer_name: 'TSC-ESTACION-2', copies: 2 });
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Pesajes pendientes/ }));
    fireEvent.click(await screen.findByRole('button', { name: /MESA-001/ }));
    fireEvent.change(screen.getByLabelText('Peso bruto (kg)'), { target: { value: '10,000' } });
    fireEvent.change(screen.getByLabelText('Tara (kg)'), { target: { value: '1,500' } });
    fireEvent.click(screen.getByRole('button', { name: 'Registrar pesaje' }));
    await screen.findByRole('button', { name: 'Seleccionar impresora Windows' });
    fireEvent.click(screen.getByRole('button', { name: 'Seleccionar impresora Windows' }));
    fireEvent.change(await screen.findByLabelText('Cola Windows'), { target: { value: 'TSC-ESTACION-2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Imprimir 2 copias' }));
    await screen.findByText(/2 copias enviadas/);
    const printCall = fetcher.mock.calls.find(([url]) => url.endsWith('/pesaje/print'));
    expect(JSON.parse(printCall[1].body)).toEqual({ printer_name: 'TSC-ESTACION-2' });
    expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/pesajes')).length).toBe(1);
  });

  it('crea una manga sin identidad en la mesa y deja seleccionado su pesaje', async () => {
    let createdRequest = false;
    const created = {
      ...state,
      pendientes: [
        ...state.pendientes,
        { codigo: 'INV-MESA-001', articulo: 'A1', zona: 'Z2', estado: 'pendiente', bruto: '', tara: '0', neto: null },
      ],
    };
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(createdRequest ? created : state);
      if (url.endsWith('/antiguas') && options?.method === 'POST') {
        createdRequest = true;
        return answer({ codigo: 'INV-MESA-001' }, 201);
      }
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Pesajes pendientes/ }));
    fireEvent.change(await screen.findByLabelText('Zona'), { target: { value: 'Z2' } });
    fireEvent.change(screen.getByLabelText('Artículo'), { target: { value: 'A1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Registrar manga sin identidad' }));
    await screen.findByRole('button', { name: /INV-MESA-001/ });
    expect(screen.getByLabelText('Peso bruto (kg)')).toBeTruthy();
    const call = fetcher.mock.calls.find(([url]) => url.endsWith('/antiguas'));
    expect(JSON.parse(call[1].body)).toMatchObject({ codigo: '', articulo: 'A1', zona: 'Z2' });
  });

  it('reutiliza una etiqueta reservada escaneada en la mesa y permite cancelarla', async () => {
    let linked = false;
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer({
        ...state,
        preetiquetas: linked ? [] : [{ codigo: 'INV-001', estado: 'RESERVADA' }],
        pendientes: linked
          ? [...state.pendientes, { codigo: 'INV-001', articulo: 'A1', zona: 'Z2', estado: 'pendiente', bruto: '', tara: '0', neto: null }]
          : state.pendientes,
      });
      if (url.endsWith('/antiguas') && options?.method === 'POST') {
        linked = true;
        return answer({ codigo: 'INV-001' }, 200);
      }
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Pesajes pendientes/ }));
    const scanner = await screen.findByLabelText('Escanear manga');
    fireEvent.change(scanner, { target: { value: 'INV-001' } });
    fireEvent.submit(scanner.closest('form'));
    await screen.findByText(/se reutilizará esta etiqueta/);
    fireEvent.click(screen.getByRole('button', { name: 'Cancelar selección' }));
    expect(screen.queryByText(/se reutilizará esta etiqueta/)).toBeNull();
    fireEvent.change(scanner, { target: { value: 'INV-001' } });
    fireEvent.submit(scanner.closest('form'));
    await screen.findByText(/se reutilizará esta etiqueta/);
    fireEvent.change(screen.getByLabelText('Zona'), { target: { value: 'Z2' } });
    fireEvent.change(screen.getByLabelText('Artículo'), { target: { value: 'A1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Registrar manga sin identidad' }));
    await screen.findByLabelText('Peso bruto (kg)');
    const call = fetcher.mock.calls.find(([url]) => url.endsWith('/antiguas'));
    expect(JSON.parse(call[1].body)).toMatchObject({ codigo: 'INV-001', articulo: 'A1', zona: 'Z2' });
  });

  it('separa revisión, búsqueda y faltante con confirmación en PC', async () => {
    const fetcher = vi.fn((url) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url.endsWith('/revision')) return answer({ token: 'REV-1', neto: '8.500' });
      if (url.endsWith('/faltantes')) return answer({ codigo: 'MESA-001' });
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="revision" />);
    expect((await screen.findAllByRole('heading', { name: 'Revisión de faltantes', level: 2 })).length).toBe(2);
    fireEvent.change(screen.getByLabelText('Código a revisar'), { target: { value: 'MESA-001' } });
    fireEvent.click(screen.getByLabelText('Cobertura revisada'));
    fireEvent.click(screen.getByLabelText('Movimientos revisados'));
    fireEvent.click(screen.getByLabelText('Búsqueda completada'));
    fireEvent.click(screen.getByRole('button', { name: 'Registrar revisión' }));
    await screen.findByText('Neto informado: 8.500 kg');
    fireEvent.change(screen.getByLabelText('Motivo del faltante'), { target: { value: 'No apareció en ubicación' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirmar faltante' }));
    await waitFor(() => expect(screen.getByText('Faltante de MESA-001 confirmado.')).toBeTruthy());
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/revision'))).toBe(true);
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/faltantes'))).toBe(true);
  });

  it('conserva una recepción confirmada y la repesa al elegir contexto sin duplicar confirmación', async () => {
    const recovered = {
      ...state,
      pendientes: [],
      mangas: [{ ...state.mangas[0], codigo: 'MESA-001', estado: 'DISPONIBLE', neto: '8.500' }],
      movimientos: [...state.movimientos, { codigo: 'MESA-001', tipo: 'REINGRESO' }],
    };
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(recovered);
      if (url.endsWith('/sesiones-repesaje')) return answer({ sesiones: [{ id: 'S1', nombre: 'Conteo' }], zonas: [{ id: 'Z1', nombre: 'C66' }] });
      if (url.endsWith('/repesaje-candidato') && options?.method === 'POST') return answer({ codigo: 'MESA-001', pieza: 'TAPA', color: 'AZUL', zona: 'Z1', zona_anterior: 'Z1', neto: '8.500' });
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    const scanner = await screen.findByLabelText('Escanear manga');
    fireEvent.change(scanner, { target: { value: 'MESA-001' } });
    fireEvent.submit(scanner.closest('form'));
    await waitFor(() => expect(screen.getAllByRole('status').some((item) => item.textContent.includes('Lectura conservada: MESA-001'))).toBe(true));
    expect(screen.getByText('Estado: confirmado')).toBeTruthy();
    expect(screen.getByRole('img', { name: 'Etiqueta de MESA-001' })).toBeTruthy();
    fireEvent.change(await screen.findByLabelText('Sesión abierta de conteo'), { target: { value: 'S1' } });
    fireEvent.change(screen.getByLabelText('Zona del hallazgo'), { target: { value: 'Z1' } });
    await screen.findByRole('region', { name: 'Identidad resuelta para repesaje' });
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/confirmaciones'))).toBe(false);
    const candidateCall = fetcher.mock.calls.find(([url]) => url.endsWith('/repesaje-candidato'));
    expect(JSON.parse(candidateCall[1].body)).toMatchObject({ codigo: 'MESA-001', sesion_id: 'S1', zona: 'Z1' });
  });

  it('captura Accura GS como bruto y envía scale_token con tara local', async () => {
    const fetcher = vi.fn((url) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url === '/api/mesa/balanza') return answer({ modo: 'accura', disponible: true, base: 'GS', kg: '1.000', estable: true, mensaje: 'ST' });
      if (url === '/api/mesa/balanza/capturas') return answer({ kg: '10.000', scale_token: 'scale-gs-1' });
      if (url.endsWith('/pesajes')) return answer({ codigo: 'MESA-001', neto: '8.500' });
      return answer({});
    });
    vi.stubGlobal('fetch', fetcher);
    render(<MesaInventory initialView="mesa" />);
    await screen.findByText('Balanza Accura lista');
    fireEvent.click(screen.getByRole('tab', { name: /Pesajes pendientes/ }));
    fireEvent.click(await screen.findByRole('button', { name: /MESA-001/ }));
    fireEvent.change(screen.getByLabelText('Tara (kg)'), { target: { value: '1,500' } });
    fireEvent.click(screen.getByRole('button', { name: 'Leer balanza' }));
    await screen.findByText(/Lectura Accura capturada/);
    expect(screen.getByLabelText('Peso bruto (kg)').value).toBe('10.000');
    expect(screen.getByLabelText('Lectura viva de Accura · bruto').textContent).toContain('1');
    fireEvent.click(screen.getByRole('button', { name: 'Registrar pesaje' }));
    const weighing = fetcher.mock.calls.find(([url]) => url.endsWith('/pesajes'));
    expect(JSON.parse(weighing[1].body)).toMatchObject({ bruto: '10.000', tara: '1.500', scale_token: 'scale-gs-1' });
    expect(JSON.parse(weighing[1].body).confirmar_sin_tara_indicador).toBeUndefined();
  });

  it.each([['0.000', true], ['8.100', false], [null, true]])('bloquea captura Accura con kg=%s y estable=%s', async (kg, estable) => {
    const fetcher = vi.fn((url) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url === '/api/mesa/balanza') return answer({ modo: 'accura', disponible: true, base: 'GS', kg, estable });
      return answer({});
    });
    vi.stubGlobal('fetch', fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.click(await screen.findByRole('tab', { name: /Pesajes pendientes/ }));
    fireEvent.click(await screen.findByRole('button', { name: /MESA-001/ }));
    expect(screen.getByRole('button', { name: 'Leer balanza' }).disabled).toBe(true);
    expect(screen.getByRole('region', { name: 'Visor Accura' })).toBeTruthy();
  });

  it('en base NT exige confirmar balanza sin tara y envía esa evidencia una sola vez', async () => {
    const fetcher = vi.fn((url) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url === '/api/mesa/balanza') return answer({ modo: 'accura', disponible: true, base: 'NT', kg: '1.000', estable: true, mensaje: 'ST' });
      if (url === '/api/mesa/balanza/capturas') return answer({ kg: '10.000', scale_token: 'scale-nt-1' });
      if (url.endsWith('/pesajes')) return answer({ codigo: 'MESA-001', neto: '8.500' });
      return answer({});
    });
    vi.stubGlobal('fetch', fetcher);
    render(<MesaInventory initialView="mesa" />);
    await screen.findByText('Balanza Accura lista');
    fireEvent.click(screen.getByRole('tab', { name: /Pesajes pendientes/ }));
    fireEvent.click(await screen.findByRole('button', { name: /MESA-001/ }));
    expect(screen.getByRole('button', { name: 'Leer balanza' }).disabled).toBe(true);
    fireEvent.click(screen.getByRole('checkbox', { name: /balanza está sin tara/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Leer balanza' }));
    await screen.findByText(/Lectura Accura capturada/);
    fireEvent.click(screen.getByRole('button', { name: 'Registrar pesaje' }));
    const weighing = fetcher.mock.calls.find(([url]) => url.endsWith('/pesajes'));
    expect(JSON.parse(weighing[1].body)).toMatchObject({ scale_token: 'scale-nt-1', confirmar_sin_tara_indicador: true });
  });

  it('conserva un stock escaneado hasta elegir sesión y zona sin pedir reescaneo', async () => {
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url.endsWith('/sesiones-repesaje')) return answer({ sesiones: [{ id: 'S1', nombre: 'Conteo' }], zonas: [{ id: 'Z1', nombre: 'C66' }] });
      if (url.endsWith('/repesaje-candidato')) return answer({ codigo: 'C66-001', pieza: 'TAPA', color: 'AZUL', zona: 'Z1', zona_anterior: 'Z1', neto: '1.500' });
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    const scanner = await screen.findByLabelText('Escanear manga');
    expect(screen.getAllByLabelText('Escanear manga')).toHaveLength(1);
    fireEvent.change(scanner, { target: { value: 'C66-001' } });
    fireEvent.submit(scanner.closest('form'));
    await waitFor(() => expect(screen.getAllByRole('status').some((item) => item.textContent.includes('Lectura conservada: C66-001'))).toBe(true));
    fireEvent.change(screen.getByLabelText('Sesión abierta de conteo'), { target: { value: 'S1' } });
    fireEvent.change(screen.getByLabelText('Zona del hallazgo'), { target: { value: 'Z1' } });
    await screen.findByRole('region', { name: 'Identidad resuelta para repesaje' });
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/repesaje-candidato'))).toBe(true);
  });

  it('refresca estado antes de enviar al candidato un QR nuevo y conserva el texto crudo', async () => {
    const qr = '{"v":1,"label_id":"label-new"}';
    const refreshed = {
      ...state,
      mangas: [{ ...state.mangas[0], codigo: 'INV-NEW', label_id: 'label-new', qr_value: qr, estado: 'DISPONIBLE' }],
    };
    let stateReads = 0;
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(stateReads++ === 0 ? state : refreshed);
      if (url.endsWith('/sesiones-repesaje')) return answer({ sesiones: [{ id: 'S1', nombre: 'Conteo' }], zonas: [{ id: 'Z1', nombre: 'C66' }] });
      if (url.endsWith('/repesaje-candidato')) return answer({ codigo: 'INV-NEW', pieza: 'TAPA', color: 'AZUL', zona: 'Z1', zona_anterior: 'Z1', neto: '1.500' });
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.change(await screen.findByLabelText('Sesión abierta de conteo'), { target: { value: 'S1' } });
    fireEvent.change(screen.getByLabelText('Zona del hallazgo'), { target: { value: 'Z1' } });
    const scanner = screen.getByLabelText('Escanear manga');
    fireEvent.change(scanner, { target: { value: qr } });
    fireEvent.submit(scanner.closest('form'));
    await screen.findByRole('region', { name: 'Identidad resuelta para repesaje' });
    const candidateCall = fetcher.mock.calls.find(([url]) => url.endsWith('/repesaje-candidato'));
    expect(stateReads).toBeGreaterThanOrEqual(2);
    expect(JSON.parse(candidateCall[1].body)).toMatchObject({ codigo: qr, sesion_id: 'S1', zona: 'Z1' });
  });

  it('permite repesaje opcional directo durante una sesión abierta sin lectura C66', async () => {
    const candidate = {
      codigo: 'C66-001',
      pieza: 'TAPA',
      color: 'AZUL',
      zona: 'Z1',
      neto: '1.500',
      label_id: 'label-1',
      qr_value: '{"v":1,"label_id":"label-1"}',
    };
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer({ ...state, sesiones: [{ id: 'S1', zona: 'Z1', nombre: 'Conteo piezas · mañana', estado: 'ABIERTA', lecturas: [] }] });
      if (url.endsWith('/sesiones-repesaje')) return answer({ sesiones: [{ id: 'S1', nombre: 'Conteo piezas · mañana' }], zonas: [{ id: 'Z1', nombre: 'C66' }, { id: 'Z2', nombre: 'Mesa' }] });
      if (url.endsWith('/repesaje-candidato')) return answer(candidate);
      if (url.endsWith('/repesajes')) return answer({ codigo: 'C66-001', sesion_id: 'S1', repesaje_id: 'R-1', bruto: '2.000', tara: '0.125', neto: '1.875', neto_anterior: '1.500', diferencia: '0.375' }, 201);
      return answer({});
    });
    stubFetch(fetcher);
    render(<MesaInventory initialView="mesa" />);
    await screen.findByRole('region', { name: 'Repesaje opcional de inventario' });
    fireEvent.change(screen.getByLabelText('Sesión abierta de conteo'), { target: { value: 'S1' } });
    fireEvent.change(screen.getByLabelText('Zona del hallazgo'), { target: { value: 'Z1' } });
    const scanner = screen.getByLabelText('Escanear manga');
    fireEvent.change(scanner, { target: { value: 'C66-001' } });
    fireEvent.submit(scanner.closest('form'));
    const candidatePanel = await screen.findByRole('region', { name: 'Identidad resuelta para repesaje' });
    expect(candidatePanel.textContent).toContain('Neto previo1.500 kg');
    fireEvent.change(screen.getByLabelText('Bruto del repesaje (kg)'), { target: { value: '2.000' } });
    fireEvent.change(screen.getByLabelText('Tara del repesaje (kg)'), { target: { value: '0.125' } });
    fireEvent.click(screen.getByRole('button', { name: 'Guardar repesaje' }));
    expect((await screen.findAllByText('Repesaje guardado · pendiente de aprobación en SCM')).length).toBeGreaterThanOrEqual(1);
    const request = fetcher.mock.calls.find(([url]) => url.endsWith('/repesajes'));
    expect(JSON.parse(request[1].body)).toMatchObject({ sesion_id: 'S1', codigo: 'C66-001', zona: 'Z1', bruto: '2.000', tara: '0.125' });
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/lecturas'))).toBe(false);
  });

  it('mantiene bruto readonly y exige token Accura NT antes de guardar repesaje', async () => {
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url.endsWith('/sesiones-repesaje')) return answer({ sesiones: [{ id: 'S1', nombre: 'Conteo' }], zonas: [{ id: 'Z1', nombre: 'C66' }] });
      if (url === '/api/mesa/balanza') return answer({ modo: 'accura', disponible: true, base: 'NT', kg: '1.000', estable: true, mensaje: 'ST' });
      if (url === '/api/mesa/balanza/capturas') return answer({ kg: '2.000', scale_token: 'scale-reweigh-nt', base: 'NT' });
      if (url.endsWith('/repesaje-candidato')) return answer({ codigo: 'C66-001', pieza: 'TAPA', color: 'AZUL', zona: 'Z1', zona_anterior: 'Z1', neto: '1.500' });
      if (url.endsWith('/repesajes')) return answer({ codigo: 'C66-001', repesaje_id: 'R-NT', bruto: '2.000', tara: '0.100', neto: '1.900', neto_anterior: '1.500', diferencia: '0.400' }, 201);
      return answer({});
    });
    vi.stubGlobal('fetch', fetcher);
    render(<MesaInventory initialView="mesa" />);
    fireEvent.change(await screen.findByLabelText('Sesión abierta de conteo'), { target: { value: 'S1' } });
    fireEvent.change(screen.getByLabelText('Zona del hallazgo'), { target: { value: 'Z1' } });
    const scanner = screen.getByLabelText('Escanear manga');
    await waitFor(() => expect(document.activeElement).toBe(scanner));
    fireEvent.change(scanner, { target: { value: 'C66-001' } });
    fireEvent.submit(scanner.closest('form'));
    await screen.findByRole('region', { name: 'Identidad resuelta para repesaje' });
    const gross = screen.getByLabelText('Bruto del repesaje (kg)');
    expect(gross.readOnly).toBe(true);
    expect(screen.getByRole('button', { name: 'Guardar repesaje' }).disabled).toBe(true);
    fireEvent.click(screen.getByRole('checkbox', { name: /balanza está sin tara/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Leer bruto estable en Accura' }));
    await screen.findByText(/Lectura Accura capturada/);
    fireEvent.change(screen.getByLabelText('Tara del repesaje (kg)'), { target: { value: '0.100' } });
    fireEvent.click(screen.getByRole('button', { name: 'Guardar repesaje' }));
    const request = fetcher.mock.calls.find(([url]) => url.endsWith('/repesajes'));
    expect(JSON.parse(request[1].body)).toMatchObject({ scale_token: 'scale-reweigh-nt', confirmar_sin_tara_indicador: true });
  });

  it('no invita a reimprimir cuando la emisión del par es incierta', async () => {
    const fetcher = vi.fn((url, options) => {
      if (url.endsWith('/estado')) return answer(state);
      if (url.endsWith('/sesiones-repesaje')) return answer({ sesiones: [{ id: 'S1', nombre: 'Conteo' }], zonas: [{ id: 'Z1', nombre: 'C66' }] });
      if (url.endsWith('/repesaje-candidato')) return answer({ codigo: 'C66-001', pieza: 'TAPA', color: 'AZUL', zona: 'Z1', zona_anterior: 'Z1', neto: '1.500' });
      if (url.endsWith('/repesajes')) return answer({ codigo: 'C66-001', repesaje_id: 'R-PRINT', bruto: '2.000', tara: '0.100', neto: '1.900', neto_anterior: '1.500', diferencia: '0.400' }, 201);
      if (url.endsWith('/repesajes/R-PRINT/etiqueta')) return answer({ codigo: 'C66-001', pieza: 'TAPA', color: 'AZUL', bruto: '2.000', tara: '0.100', neto: '1.900', neto_anterior: '1.500', diferencia: '0.400' });
      if (url === '/api/mesa/printer/status') return answer({ available: ['TSC-ESTACION-2'], connected: true });
      if (url.endsWith('/etiqueta/print')) return answer({ error: 'Emisión incierta', safe_to_retry: false }, 503);
      return answer({});
    });
    stubFetch(fetcher);
    const mounted = render(<MesaInventory initialView="mesa" />);
    fireEvent.change(await screen.findByLabelText('Sesión abierta de conteo'), { target: { value: 'S1' } });
    fireEvent.change(screen.getByLabelText('Zona del hallazgo'), { target: { value: 'Z1' } });
    const scanner = screen.getByLabelText('Escanear manga');
    fireEvent.change(scanner, { target: { value: 'C66-001' } });
    fireEvent.submit(scanner.closest('form'));
    await screen.findByRole('region', { name: 'Identidad resuelta para repesaje' });
    fireEvent.change(screen.getByLabelText('Bruto del repesaje (kg)'), { target: { value: '2.000' } });
    fireEvent.click(screen.getByRole('button', { name: 'Guardar repesaje' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Seleccionar impresora Windows' }));
    fireEvent.change(await screen.findByLabelText('Cola Windows'), { target: { value: 'TSC-ESTACION-2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Imprimir 2 copias' }));
    await screen.findByRole('alert');
    expect(screen.getByRole('alert').textContent).toContain('no reintente el par');
    const firstPrint = fetcher.mock.calls.find(([url]) => url.endsWith('/etiqueta/print'));
    const firstPrintKey = JSON.parse(firstPrint[1].body).print_key;
    mounted.unmount();
    render(<MesaInventory initialView="mesa" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Seleccionar impresora Windows' }));
    fireEvent.change(await screen.findByLabelText('Cola Windows'), { target: { value: 'TSC-ESTACION-2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Imprimir 2 copias' }));
    await screen.findByRole('alert');
    const printCalls = fetcher.mock.calls.filter(([url]) => url.endsWith('/etiqueta/print'));
    expect(printCalls).toHaveLength(2);
    expect(JSON.parse(printCalls[1][1].body).print_key).toBe(firstPrintKey);
  });
});

