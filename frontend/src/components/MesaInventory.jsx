import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useMesaPendingWeights } from '../services/useMesaPendingWeights';
import { useStationScaleStatus } from '../services/useStationScaleStatus';
import './MesaInventory.css';
import { MesaNotices, useMesaNotices } from './MesaNotices';
import StationScaleDisplay from './StationScaleDisplay';
import {
  armMesaScaleCapture,
  captureMesaScale,
  scaleErrorMessage,
} from '../services/mesaScale';

const INVENTORY_API = '/api/mesa/inventario';
const LAST_REWEIGH_STORAGE_KEY = 'mesa.inventario.ultimo.repesaje';
const EMPTY_STATE = {
  zonas: [],
  articulos: [],
  mangas: [],
  sesiones: [],
  pendientes: [],
  movimientos: [],
};
const MODE_COPY = {
  c66: {
    title: 'Inventario C66',
    subtitle: 'Conteo de mangas por zona',
  },
  mesa: {
    title: 'Inventario de mesa',
    subtitle: 'Pesaje y repesaje de mangas',
  },
  revision: {
    title: 'Revisión de faltantes',
    subtitle: 'Cobertura, movimientos y búsqueda',
  },
};

function newKey() {
  return (
    globalThis.crypto?.randomUUID?.() ||
    `mesa-inv-${Date.now()}-${Math.random().toString(16).slice(2)}`
  );
}

function cleanCode(value) {
  const code = String(value || '').trim();
  return code.startsWith('{') ? code : code.toUpperCase();
}

function labelIdFromQr(value) {
  const raw = String(value || '').trim();
  if (!raw.startsWith('{')) return null;
  try {
    const payload = JSON.parse(raw);
    return payload && !Array.isArray(payload) && payload.v === 1
      && typeof payload.label_id === 'string' ? payload.label_id.trim() : null;
  } catch {
    return null;
  }
}

function resolveScannedCode(value, currentState) {
  const raw = String(value || '').trim();
  const labelId = labelIdFromQr(raw);
  if (!labelId) return raw.toUpperCase();
  const candidates = [
    ...(currentState.mangas || []),
    ...(currentState.pendientes || []),
    ...(currentState.preetiquetas || []),
  ];
  const match = candidates.find((item) =>
    String(item.label_id || '').toLowerCase() === labelId.toLowerCase()
      || String(item.qr_value || '').trim() === raw
      || (item.aliases || []).includes(raw),
  );
  return match?.codigo || null;
}

function parseWeight(value) {
  const normalized = String(value || '')
    .trim()
    .replace(',', '.');
  if (!/^\d+(?:\.\d{1,3})?$/.test(normalized)) return null;
  const number = Number(normalized);
  return Number.isFinite(number) && number >= 0 ? normalized : null;
}

function pathForLabel(code, kind, extension, format) {
  const query = format ? `?formato=${encodeURIComponent(format)}` : '';
  return `${INVENTORY_API}/etiquetas/${encodeURIComponent(code)}/${kind}.${extension}${query}`;
}

async function callInventory(path, options = {}) {
  let response;
  try {
    response = await fetch(`${INVENTORY_API}${path}`, {
      method: options.method || 'GET',
      ...(options.signal && { signal: options.signal }),
      ...(options.cache && { cache: options.cache }),
      headers:
        options.body === undefined
          ? undefined
          : { 'Content-Type': 'application/json' },
      ...(options.body === undefined
        ? {}
        : { body: JSON.stringify(options.body) }),
    });
  } catch (cause) {
    const error = new Error(
      'No se pudo conectar con Inventario. Revise la conexión y reintente.',
    );
    error.kind = 'network';
    error.cause = cause;
    throw error;
  }
  let data = {};
  try {
    data = await response.json();
  } catch {
    data = {};
  }
  if (!response.ok) {
    const error = new Error(
      data.error || 'Inventario no pudo completar la operación.',
    );
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return data;
}

function operationMessage(error, fallback) {
  if (error?.kind === 'network' || Number(error?.status) >= 500)
    return `${fallback} Revise la conexión y reintente.`;
  return error?.data?.error || fallback;
}

function NoticeButton({
  children,
  onClick,
  disabled = false,
  secondary = false,
  type = 'button',
}) {
  return (
    <button
      type={type}
      className={`mesa-inventory-btn ${secondary ? 'secondary' : 'primary'}`}
      onClick={onClick}
      disabled={disabled}
    >
      {children}
    </button>
  );
}

function LabelPreview({ code, kind }) {
  if (!code) return null;
  const format = '50x50';
  const svgUrl = pathForLabel(code, kind, 'svg', format);
  const tsplUrl = pathForLabel(code, kind, 'tspl', format);
  const printUrl = `${INVENTORY_API}/etiquetas/${encodeURIComponent(code)}/${kind}/print`;
  const [printerStatus, setPrinterStatus] = useState(null);
  const [printerName, setPrinterName] = useState('');
  const [printState, setPrintState] = useState(null);
  const [printerBusy, setPrinterBusy] = useState(false);

  const loadPrinters = async () => {
    setPrinterBusy(true);
    try {
      const response = await fetch('/api/mesa/printer/status');
      const value = await response.json();
      if (!response.ok) throw new Error(value.error || 'No se pudo consultar la cola Windows.');
      setPrinterStatus(value);
      setPrintState(null);
    } catch (error) {
      setPrintState({ type: 'error', text: `${error.message} Revise la conexión y reintente.` });
    } finally {
      setPrinterBusy(false);
    }
  };

  const printPhysical = async () => {
    if (!printerName) return;
    setPrinterBusy(true);
    setPrintState(null);
    try {
      const response = await fetch(printUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ printer_name: printerName }),
      });
      const value = await response.json();
      if (!response.ok) {
        const error = new Error(value.error || 'La impresora no aceptó el trabajo.');
        error.safeToRetry = value.safe_to_retry !== false;
        throw error;
      }
      setPrintState({ type: 'success', text: `${value.copies === 1 ? '1 copia enviada' : '2 copias enviadas'} a la cola Windows ${value.printer_name}.` });
    } catch (error) {
      setPrintState({
        type: 'error',
        text: `${error.message} ${error.safeToRetry === false ? 'No repita el pesaje; revise físicamente antes de reintentar solo la impresión.' : 'El pesaje se conserva; conecte la impresora y reintente solo la impresión.'}`,
      });
    } finally {
      setPrinterBusy(false);
    }
  };

  return (
    <section
      className="mesa-inventory-label"
      aria-label={`Etiqueta de ${code}`}
    >
      <div>
        <span className="mesa-inventory-kicker">Vista previa SVG</span>
        <strong>{code}</strong>
        <span className="mesa-inventory-label-size">50 × 50 mm</span>
        <div className="mesa-inventory-label-actions">
          <a href={svgUrl} target="_blank" rel="noreferrer">
            Abrir SVG
          </a>
          <a href={tsplUrl} download={`${code}-${kind}.tspl`}>
            Descargar TSPL
          </a>
        </div>
        <div className="mesa-inventory-print-controls">
          <button type="button" className="mesa-inventory-btn secondary" onClick={loadPrinters} disabled={printerBusy}>
            {printerBusy ? 'Consultando…' : 'Seleccionar impresora Windows'}
          </button>
          {printerStatus && (
            <>
              <label htmlFor={`printer-${code}-${kind}`}>Cola Windows</label>
              <select id={`printer-${code}-${kind}`} value={printerName} onChange={(event) => setPrinterName(event.target.value)} disabled={printerBusy}>
                <option value="">Selecciona una cola</option>
                {printerStatus.available.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
              {printerStatus.available.length === 0 && <small role="status">No hay impresoras Windows conectadas.</small>}
              <button type="button" className="mesa-inventory-btn primary" onClick={printPhysical} disabled={!printerName || printerBusy}>
                Imprimir {kind === 'identidad' ? 1 : 2} {kind === 'identidad' ? 'copia' : 'copias'}
              </button>
            </>
          )}
          {printState && <p className={`mesa-inventory-print-feedback ${printState.type}`} role={printState.type === 'error' ? 'alert' : 'status'}>{printState.text}</p>}
        </div>
      </div>
      <img src={svgUrl} alt={`QR de ${code}`} />
    </section>
  );
}

function ReweighLabelPreview({ repesajeId, codigo }) {
  const svgUrl = `${INVENTORY_API}/repesajes/${encodeURIComponent(repesajeId)}/etiqueta.svg?formato=50x50`;
  const tsplUrl = `${INVENTORY_API}/repesajes/${encodeURIComponent(repesajeId)}/etiqueta.tspl?formato=50x50`;
  const printUrl = `${INVENTORY_API}/repesajes/${encodeURIComponent(repesajeId)}/etiqueta/print`;
  const printStorageKey = `mesa.inventario.repesaje.print.${repesajeId}`;
  const [printerStatus, setPrinterStatus] = useState(null);
  const [printerName, setPrinterName] = useState('');
  const [printState, setPrintState] = useState(null);
  const [printerBusy, setPrinterBusy] = useState(false);
  const [printKey, setPrintKey] = useState(() => {
    try {
      const stored = localStorage.getItem(printStorageKey);
      if (stored) return stored;
      const key = newKey();
      localStorage.setItem(printStorageKey, key);
      return key;
    } catch {
      return newKey();
    }
  });

  const loadPrinters = async () => {
    setPrinterBusy(true);
    try {
      const response = await fetch('/api/mesa/printer/status');
      const value = await response.json();
      if (!response.ok) throw new Error(value.error || 'No se pudo consultar la cola Windows.');
      setPrinterStatus(value);
      setPrintState(null);
    } catch (error) {
      setPrintState({ type: 'error', text: `${error.message} Revise la conexión y reintente.` });
    } finally {
      setPrinterBusy(false);
    }
  };

  const printPhysical = async () => {
    if (!printerName) return;
    setPrinterBusy(true);
    try {
      const response = await fetch(printUrl, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ printer_name: printerName, print_key: printKey }),
      });
      const value = await response.json();
      if (!response.ok) {
        const error = new Error(value.error || 'La impresora no aceptó el trabajo.');
        error.safeToRetry = value.safe_to_retry !== false;
        throw error;
      }
      setPrintState({ type: 'success', text: `2 copias enviadas a la cola Windows ${value.printer_name}.` });
      const nextKey = newKey();
      setPrintKey(nextKey);
      try { localStorage.setItem(printStorageKey, nextKey); } catch { /* almacenamiento no disponible */ }
    } catch (error) {
      setPrintState({
        type: 'error',
        text: `${error.message} ${error.safeToRetry === true ? 'El repesaje se conserva; reintente solo la impresión.' : 'Resultado de emisión desconocido; revise físicamente y no reintente el par.'}`,
      });
    } finally {
      setPrinterBusy(false);
    }
  };

  return (
    <section className="mesa-inventory-label" aria-label={`Etiqueta del repesaje ${codigo}`}>
      <div>
        <span className="mesa-inventory-kicker">Snapshot de etiqueta · 50 × 50 mm · 2-up</span>
        <strong>{codigo}</strong>
        <div className="mesa-inventory-label-actions">
          <a href={svgUrl} target="_blank" rel="noreferrer">Abrir sticker real</a>
          <a href={tsplUrl} download={`${codigo}-repesaje.tspl`}>Descargar TSPL</a>
        </div>
        <div className="mesa-inventory-print-controls">
          <button type="button" className="mesa-inventory-btn secondary" onClick={loadPrinters} disabled={printerBusy}>
            {printerBusy ? 'Consultando…' : 'Seleccionar impresora Windows'}
          </button>
          {printerStatus && <>
            <label htmlFor={`reweigh-printer-${repesajeId}`}>Cola Windows</label>
            <select id={`reweigh-printer-${repesajeId}`} value={printerName} onChange={(event) => setPrinterName(event.target.value)}>
              <option value="">Selecciona una cola</option>
              {printerStatus.available.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
            <button type="button" className="mesa-inventory-btn primary" onClick={printPhysical} disabled={!printerName || printerBusy}>
              Imprimir 2 copias
            </button>
          </>}
          {printState && <p className={`mesa-inventory-print-feedback ${printState.type}`} role={printState.type === 'error' ? 'alert' : 'status'}>{printState.text}</p>}
        </div>
      </div>
      <img src={svgUrl} alt={`Sticker real de repesaje ${codigo}`} />
    </section>
  );
}

function StateSummary({ state }) {
  const observed = new Set(state.sesiones.flatMap((session) => session.lecturas.map((reading) => reading.codigo)));
  return (
    <div className="mesa-inventory-summary" aria-label="Resumen de inventario">
      <span>
        <strong>{observed.size}</strong> mangas observadas
      </span>
      <span>
        <strong>{state.pendientes.length}</strong> pendientes en mesa
      </span>
      <span>
        <strong>{state.movimientos.length}</strong> movimientos
      </span>
    </div>
  );
}

export default function MesaInventory({ initialView = 'c66', stationName = '' }) {
  const lanMode = !['localhost', '127.0.0.1', '::1', ''].includes(
    globalThis.location?.hostname || '',
  );
  const view = lanMode ? 'c66' : initialView;
  const [state, setState] = useState(EMPTY_STATE);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [zone, setZone] = useState('');
  const [article, setArticle] = useState('');
  const [sessionId, setSessionId] = useState('');
  const [scanner, setScanner] = useState('');
  const [sessionBusy, setSessionBusy] = useState(false);
  const [roomCovered, setRoomCovered] = useState(false);
  const [scanBusy, setScanBusy] = useState(false);
  const [discrepancy, setDiscrepancy] = useState(null);
  const [reservedCode, setReservedCode] = useState('');
  const [createBusy, setCreateBusy] = useState(false);
  const [pending, setPending] = useState(null);
  const [mesaTab, setMesaTab] = useState('reweigh');
  const mesaTabRefs = useRef({});
  const [gross, setGross] = useState('');
  const [tare, setTare] = useState('0');
  const [weighingBusy, setWeighingBusy] = useState(false);
  const [weighingResult, setWeighingResult] = useState(null);
  const [scaleBusy, setScaleBusy] = useState(false);
  const [tareConfirmedForNt, setTareConfirmedForNt] = useState(false);
  const scaleCaptures = useRef(new Map());
  const [confirmationReason, setConfirmationReason] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [lastReceipt, setLastReceipt] = useState(null);
  const [reweighCatalog, setReweighCatalog] = useState({ sesiones: [], zonas: [] });
  const [reweighSessionId, setReweighSessionId] = useState('');
  const [reweighZone, setReweighZone] = useState('');
  const [pendingContextScan, setPendingContextScan] = useState('');
  const [pendingContextDisplay, setPendingContextDisplay] = useState('');
  const [reweighCandidate, setReweighCandidate] = useState(null);
  const [reweighGross, setReweighGross] = useState('');
  const [reweighTare, setReweighTare] = useState('0');
  const [reweighCapture, setReweighCapture] = useState(null);
  const [reweighTareConfirmedForNt, setReweighTareConfirmedForNt] = useState(false);
  const [reweighZoneConfirmed, setReweighZoneConfirmed] = useState(false);
  const [reweighBusy, setReweighBusy] = useState(false);
  const [reweighScaleBusy, setReweighScaleBusy] = useState(false);
  const [reweighResult, setReweighResult] = useState(null);
  const [reviewCode, setReviewCode] = useState('');
  const [reviewSearch, setReviewSearch] = useState('');
  const [reviewChecks, setReviewChecks] = useState({
    coverage: false,
    movements: false,
    search: false,
  });
  const [reviewResult, setReviewResult] = useState(null);
  const [missingReason, setMissingReason] = useState('');
  const [sessionFeedback, setSessionFeedback] = useState('');
  const isDesktop = !lanMode;
  const scanRef = useRef(null);
  const operationKeys = useRef(new Map());
  const { notices, notify, dismiss } = useMesaNotices();
  const { scaleStatus, scaleStatusWarning, refreshScaleStatus } = useStationScaleStatus(view === 'mesa');

  const keyFor = (name) => {
    if (!operationKeys.current.has(name)) {
      const storageKey = 'mesa.inventario.peticion.' + name;
      let key = newKey();
      try {
        key = sessionStorage.getItem(storageKey) || key;
        sessionStorage.setItem(storageKey, key);
      } catch {
        // El lector también funciona cuando el navegador desactiva almacenamiento local.
      }
      operationKeys.current.set(name, key);
    }
    return operationKeys.current.get(name);
  };
  const clearKey = (name) => {
    operationKeys.current.delete(name);
    try { sessionStorage.removeItem('mesa.inventario.peticion.' + name); } catch { /* Almacenamiento deshabilitado. */ }
  };
  const focusScanner = useCallback(
    () => window.setTimeout(() => scanRef.current?.focus(), 0),
    [],
  );

  useMesaPendingWeights(view === 'mesa', state.pendientes, setState, callInventory);

  const loadState = useCallback(async () => {
    setLoading(true);
    try {
      const data = await callInventory('/estado');
      const next = { ...EMPTY_STATE, ...data };
      setState(next);
      setLoadFailed(false);
      return next;
    } catch (error) {
      setLoadFailed(true);
      notify({
        type: 'error',
        text: operationMessage(
          error,
          'No se pudo cargar el estado de Inventario.',
        ),
      });
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    loadState();
  }, [loadState]);
  useEffect(() => {
    if (view !== 'mesa') return undefined;
    let active = true;
    callInventory('/sesiones-repesaje')
      .then((value) => {
        if (active) setReweighCatalog({ sesiones: value.sesiones || [], zonas: value.zonas || [] });
      })
      .catch((error) => notify({ type: 'error', text: operationMessage(error, 'No se pudo cargar sesiones de repesaje.') }));
    return () => { active = false; };
  }, [view, notify]);
  useEffect(() => {
    if (view !== 'mesa') return undefined;
    let active = true;
    let repesajeId = '';
    try {
      repesajeId = sessionStorage.getItem(LAST_REWEIGH_STORAGE_KEY) || '';
    } catch {
      // El recibo visual es opcional si el navegador no permite almacenamiento.
    }
    if (!repesajeId) return undefined;
    callInventory(`/repesajes/${encodeURIComponent(repesajeId)}/etiqueta`)
      .then((snapshot) => {
        if (active && snapshot?.codigo) setReweighResult({ ...snapshot, repesaje_id: repesajeId });
        else if (active) {
          try { sessionStorage.removeItem(LAST_REWEIGH_STORAGE_KEY); } catch { /* noop */ }
        }
      })
      .catch(() => {
        try { sessionStorage.removeItem(LAST_REWEIGH_STORAGE_KEY); } catch { /* noop */ }
      });
    return () => { active = false; };
  }, [view]);
  useEffect(() => {
    if (view !== 'mesa' || !reweighSessionId || !reweighZone) return undefined;
    focusScanner();
    return undefined;
  }, [view, reweighSessionId, reweighZone, focusScanner]);
  const selectedZoneName =
    state.zonas.find((item) => item.id === zone)?.nombre || zone || 'Sin zona';
  const net = useMemo(() => {
    const brutoValue = Number(String(gross).replace(',', '.'));
    const tareValue = Number(String(tare).replace(',', '.'));
    return Number.isFinite(brutoValue) && Number.isFinite(tareValue)
      ? brutoValue - tareValue
      : null;
  }, [gross, tare]);
  const reweighNet = useMemo(() => {
    const brutoValue = Number(String(reweighGross).replace(',', '.'));
    const tareValue = Number(String(reweighTare).replace(',', '.'));
    return Number.isFinite(brutoValue) && Number.isFinite(tareValue)
      ? brutoValue - tareValue
      : null;
  }, [reweighGross, reweighTare]);
  const accuraMode = scaleStatus.modo === 'accura';
  const scaleName = scaleStatus.nombre || 'Accura';
  const scaleLabel = scaleStatus.nombre || 'Balanza Accura';
  const captureCopy = scaleStatus.nombre ? `Lectura de ${scaleName}` : 'Lectura Accura';
  const manualMode = scaleStatus.modo === 'manual';
  const liveScaleKg = scaleStatus.kg_en_vivo ?? scaleStatus.kg;
  const scaleHasWeight = Boolean(parseWeight(liveScaleKg) && Number(String(liveScaleKg).replace(',', '.')) > 0);
  const inventoryScaleReady = accuraMode && scaleStatus.disponible && scaleStatus.estable !== false && ['GS', 'NT', 'KG'].includes(scaleStatus.base) && scaleHasWeight;
  const inventoryScaleLabel = !accuraMode
    ? (manualMode ? 'Balanza manual' : 'Balanza sin configurar')
    : !scaleStatus.disponible
      ? `${scaleLabel} no disponible`
      : inventoryScaleReady
        ? `${scaleLabel} lista`
        : `${scaleLabel} conectada · esperando lectura`;
  const activeSession = state.sesiones.find((item) => item.id === sessionId);
  const articleNameForReading = (reading) => {
    const id = reading.articulo || state.mangas.find(
      (item) => cleanCode(item.codigo) === cleanCode(reading.codigo),
    )?.articulo;
    const article = state.articulos.find((item) => item.id === id);
    return article ? `${article.nombre} · ${article.color}` : id || 'Artículo sin detalle';
  };
  const pendingToWeigh = state.pendientes.filter((item) => {
    const status = String(item.estado || '').toUpperCase();
    return !item.neto && !['PESADA_PENDIENTE_CONFIRMACION', 'CONFIRMADA', 'CONFIRMADO'].includes(status);
  });
  const pendingStatusLabel = (item) => {
    const status = String(item.estado || '').toUpperCase();
    if (['PESADA_PENDIENTE_CONFIRMACION', 'PESADA_PENDIENTE_DE_CONFIRMACION'].includes(status)) return 'Por confirmar';
    if (['PENDIENTE_REPESAJE', 'REAPARECIDA'].includes(status) || item.reaparecida || item.reaparecio || item.origen === 'REINGRESO') return 'Reaparecida';
    if (!item.neto) return 'Por pesar';
    return 'Pesada';
  };
  const handleMesaTabKeyDown = (event, currentTab) => {
    const tabs = ['reweigh', 'pending'];
    const currentIndex = tabs.indexOf(currentTab);
    let nextIndex = null;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') nextIndex = (currentIndex + 1) % tabs.length;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
    if (event.key === 'Home') nextIndex = 0;
    if (event.key === 'End') nextIndex = tabs.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab = tabs[nextIndex];
    setMesaTab(nextTab);
    window.setTimeout(() => mesaTabRefs.current[nextTab]?.focus(), 0);
  };
  const filteredMovements = state.movimientos.filter((item) => {
    const query = reviewSearch.trim().toUpperCase();
    return !query || JSON.stringify(item).toUpperCase().includes(query);
  });

  const resolveReweighCandidate = async (rawValue) => {
    const raw = String(rawValue || '').trim();
    if (!reweighSessionId || !reweighZone || !raw || reweighBusy) return false;
    setReweighBusy(true);
    setReweighResult(null);
    if (reweighCandidate) clearKey(`repesaje-captura:${reweighCandidate.codigo}`);
    setReweighGross('');
    setReweighTare('0');
    setReweighCapture(null);
    setReweighTareConfirmedForNt(false);
    setReweighZoneConfirmed(false);
    try {
      const candidate = await callInventory('/repesaje-candidato', {
        method: 'POST',
        body: { codigo: raw, sesion_id: reweighSessionId, zona: reweighZone },
      });
      setMesaTab('reweigh');
      setReweighCandidate(candidate);
      setPendingContextScan('');
      setPendingContextDisplay('');
      setScanner('');
      setReweighZoneConfirmed((candidate.zona_anterior || candidate.zona) === reweighZone);
      void armMesaScaleCapture({ codigo: candidate.codigo }).catch((error) => {
        notify({ type: 'error', text: scaleErrorMessage(error, 'No se pudo preparar la lectura de la balanza.') });
      });
      notify({ type: 'info', text: `${candidate.codigo} resuelta. Captura el peso estable para continuar.` });
      return true;
    } catch (error) {
      setScanner(raw);
      notify({ type: 'error', text: operationMessage(error, 'No se pudo resolver el QR para repesaje.') });
      return false;
    } finally {
      setReweighBusy(false);
      focusScanner();
    }
  };

  const captureReweighWeight = async () => {
    if (!reweighCandidate || reweighScaleBusy) return;
    if (scaleStatus.base === 'NT' && !reweighTareConfirmedForNt) {
      notify({ type: 'error', text: 'Confirme que la balanza está sin tara para usar esta lectura como peso bruto.' });
      return;
    }
    setReweighScaleBusy(true);
    try {
      const capture = await captureMesaScale({
        codigo: reweighCandidate.codigo,
        operationId: keyFor(`repesaje-captura:${reweighCandidate.codigo}`),
      });
      if (!capture.kg || !parseWeight(capture.kg)) throw new Error('La balanza no entregó un peso estable.');
      setReweighGross(capture.kg);
      setReweighCapture({ source: 'accura', stable: true, scale_token: capture.token, base: capture.base, captured_at: capture.captured_at });
      notify({ type: 'success', text: `${captureCopy} capturada · ${capture.kg} kg bruto.` });
    } catch (error) {
      notify({ type: 'error', text: scaleErrorMessage(error, 'No se pudo capturar el peso estable.') });
    } finally {
      setReweighScaleBusy(false);
    }
  };

  const saveReweigh = async () => {
    if (!reweighCandidate || !reweighSessionId || !reweighZone || !reweighGross || reweighNet === null || reweighNet <= 0 || reweighBusy) return;
    if (accuraMode && !reweighCapture?.scale_token) return;
    const candidateZone = reweighCandidate.zona_anterior || reweighCandidate.zona;
    if (candidateZone !== reweighZone && !reweighZoneConfirmed) return;
    const key = `repesaje:${reweighSessionId}:${reweighCandidate.codigo}:${reweighGross}:${reweighTare}`;
    setReweighBusy(true);
    try {
      const capture = reweighCapture || { source: 'manual-demo', stable: true };
      const previousZone = reweighCandidate.zona_anterior || reweighCandidate.zona;
      const value = await callInventory('/repesajes', {
        method: 'POST',
        body: {
          sesion_id: reweighSessionId,
          codigo: reweighCandidate.codigo,
          zona: reweighZone,
          bruto: parseWeight(reweighGross),
          tara: parseWeight(reweighTare) || '0.000',
          clave: keyFor(key),
          ...(capture.scale_token ? { scale_token: capture.scale_token } : {}),
          ...(!capture.scale_token ? { captura: capture } : {}),
          ...(capture.base === 'NT' && capture.scale_token && reweighTareConfirmedForNt ? { confirmar_sin_tara_indicador: true } : {}),
          ...(previousZone !== reweighZone ? { confirmar_zona: true, zona_anterior: previousZone } : {}),
        },
      });
      clearKey(key);
      clearKey(`repesaje-captura:${reweighCandidate.codigo}`);
      setReweighResult(value);
      try { sessionStorage.setItem(LAST_REWEIGH_STORAGE_KEY, value.repesaje_id); } catch { /* noop */ }
      setReweighCandidate(null);
      setReweighGross('');
      setReweighTare('0');
      setReweighCapture(null);
      setReweighTareConfirmedForNt(false);
      focusScanner();
      notify({ type: 'success', text: 'Repesaje guardado · pendiente de aprobación en SCM' });
    } catch (error) {
      notify({ type: 'error', text: operationMessage(error, 'No se pudo guardar el repesaje. Reintente la misma captura.') });
    } finally {
      setReweighBusy(false);
    }
  };

  const createSession = async () => {
    if (!zone || sessionBusy) return;
    setSessionBusy(true);
    try {
      const value = await callInventory('/sesiones', {
        method: 'POST',
        body: { zona: zone, clave: keyFor(`session:${zone}`) },
      });
      setSessionId(value.id);
      clearKey(`session:${zone}`);
      setSessionFeedback(`Sesión C66 abierta en ${selectedZoneName}.`);
      await loadState();
      focusScanner();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(error, 'No se pudo abrir la sesión C66.'),
      });
    } finally {
      setSessionBusy(false);
    }
  };

  const resumeSession = (nextSession) => {
    setRoomCovered(false);
    setSessionId(nextSession.id);
    setZone(nextSession.zona || zone);
    setDiscrepancy(null);
    notify({ type: 'info', text: `Sesión ${nextSession.id} retomada.` });
    focusScanner();
  };

  const scanSessionReading = async (event) => {
    event?.preventDefault();
    const code = resolveScannedCode(scanner, state);
    if (labelIdFromQr(scanner) && !code) {
      notify({ type: 'error', text: 'QR no reconocido. Revise la etiqueta y vuelva a escanear.' });
      return;
    }
    if (!code || !zone || scanBusy) return;
    setScanBusy(true);
    setDiscrepancy(null);
    try {
      let targetSession = sessionId;
      if (!targetSession) {
        const sessionValue = await callInventory('/sesiones', {
          method: 'POST',
          body: { zona: zone, clave: keyFor(`session:${zone}`) },
        });
        targetSession = sessionValue.id;
        setSessionId(targetSession);
        clearKey(`session:${zone}`);
      }
      const result = await callInventory(
        `/sesiones/${encodeURIComponent(targetSession)}/lecturas`,
        { method: 'POST', body: { codigo: code } },
      );
      setScanner('');
      setSessionFeedback(`${code} · ${result.mensaje || 'Lectura registrada'}`);
      await loadState();
    } catch (error) {
      if (error.data?.preetiqueta) {
        notify({
          type: 'error',
          text: 'Esta etiqueta aún no identifica una manga. Llévala a la estación de pesaje.',
        });
      } else if (error.status === 409 && error.data?.zona_anterior) {
        setDiscrepancy({ code, previousZone: error.data?.zona_anterior || '' });
        notify({
          type: 'info',
          text: error.data?.error || 'La zona del QR no coincide.',
        });
      } else
      notify({
        type: 'error',
        text:
          error.status === 404
            ? error.data?.error || 'QR no reconocido. Revisa la etiqueta antes de crear otra identidad.'
            : operationMessage(error, 'No se pudo registrar la lectura.'),
      });
    } finally {
      setScanBusy(false);
      focusScanner();
    }
  };

  const acceptZoneDiscrepancy = async () => {
    if (!discrepancy || scanBusy) return;
    setScanBusy(true);
    try {
      await callInventory(
        `/sesiones/${encodeURIComponent(sessionId)}/lecturas`,
        {
          method: 'POST',
          body: {
            codigo: discrepancy.code,
            confirmar_zona: true,
            zona_anterior: discrepancy.previousZone,
          },
        },
      );
      setScanner('');
      setDiscrepancy(null);
      setSessionFeedback(
        `${discrepancy.code} registrada en ${selectedZoneName}.`,
      );
      await loadState();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(
          error,
          'No se pudo aceptar la discrepancia de zona.',
        ),
      });
    } finally {
      setScanBusy(false);
      focusScanner();
    }
  };

  const removeReading = async (code) => {
    if (!sessionId || scanBusy) return;
    setScanBusy(true);
    try {
      await callInventory(
        `/sesiones/${encodeURIComponent(sessionId)}/lecturas/${encodeURIComponent(code)}`,
        { method: 'DELETE' },
      );
      notify({
        type: 'info',
        text: `Captura ${code} retirada; no se borró la manga.`,
      });
      await loadState();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(error, 'No se pudo retirar la captura.'),
      });
    } finally {
      setScanBusy(false);
      focusScanner();
    }
  };

  const closeSession = async () => {
    if (!sessionId || sessionBusy) return;
    setSessionBusy(true);
    try {
      const closed = await callInventory(`/sesiones/${encodeURIComponent(sessionId)}/cerrar`, {
        method: 'POST',
        body: roomCovered ? { cobertura: true } : {},
      });
      const date = closed.closed_at ? new Date(closed.closed_at).toLocaleDateString('es-PE') : '';
      setSessionFeedback(`Recorrido cerrado · ${selectedZoneName} · ${closed.cantidad ?? activeSession?.lecturas.length ?? 0} mangas ${date}`);
      setSessionId('');
      setRoomCovered(false);
      setZone('');
      setDiscrepancy(null);
      await loadState();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(error, 'No se pudo cerrar la sesión C66.'),
      });
    } finally {
      setSessionBusy(false);
      focusScanner();
    }
  };

  const registerOld = async (event) => {
    event?.preventDefault();
    if (!article || !zone || createBusy) return;
    const code = cleanCode(reservedCode);
    const key = `old:${code || 'new'}:${zone}:${article}`;
    setCreateBusy(true);
    try {
      const value = await callInventory('/antiguas', {
        method: 'POST',
        body: {
          codigo: code,
          articulo: article,
          zona: zone,
          clave: keyFor(key),
        },
      });
      notify({
        type: 'success',
        text: `${value.codigo} identificada. Completa el pesaje.`,
      });
      const nextState = await loadState();
      if (!nextState) return;
      clearKey(key);
      setReservedCode('');
      setArticle('');
      if (value.codigo) {
        setMesaTab('pending');
        choosePending(value.codigo, nextState.pendientes, nextState);
        window.setTimeout(() => {
          document.querySelector(accuraMode ? '#scale-capture' : '#gross-weight')?.focus();
        }, 0);
      }
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(
          error,
          'No se pudo dar de alta la manga antigua.',
        ),
      });
    } finally {
      setCreateBusy(false);
    }
  };

  const choosePending = (
    code,
    pendingItems = state.pendientes,
    stateValue = state,
  ) => {
    if (reweighCandidate) clearKey(`repesaje-captura:${reweighCandidate.codigo}`);
    setReweighCandidate(null);
    setReweighGross('');
    setReweighTare('0');
    setReweighCapture(null);
    setReweighTareConfirmedForNt(false);
    setPendingContextScan('');
    setPendingContextDisplay('');
    setLastReceipt(null);
    const next = pendingItems.find(
      (item) => cleanCode(item.codigo) === cleanCode(code),
    );
    if (!next) {
      const manga = stateValue.mangas.find(
        (item) => cleanCode(item.codigo) === cleanCode(code),
      );
      const receipt = [...stateValue.movimientos]
        .reverse()
        .find(
          (item) =>
            cleanCode(item.codigo) === cleanCode(code) &&
            ['REINGRESO', 'ALTA_INVENTARIO'].includes(item.tipo),
        );
      if (manga?.estado === 'DISPONIBLE' && receipt) {
        setPending({
          ...manga,
          codigo: manga.codigo,
          bruto: '',
          tara: '0',
          neto: manga.neto,
          estado: 'CONFIRMADA',
        });
        setGross('');
        setTare('0');
        setTareConfirmedForNt(false);
        setWeighingResult({ codigo: manga.codigo, neto: manga.neto });
        setConfirmed(true);
        setConfirmationReason('');
        notify({
          type: 'info',
          text: `Ingreso confirmado recuperado para ${manga.codigo}.`,
        });
        return;
      }
      notify({
        type: 'error',
        text: `No hay un pendiente disponible para ${cleanCode(code)}.`,
      });
      return;
    }
    setPending(next);
    setGross(next.bruto || '');
    setTare(next.tara ?? '0');
    setTareConfirmedForNt(false);
    setWeighingResult(
      next.estado === 'PESADA_PENDIENTE_CONFIRMACION' && next.neto
        ? { codigo: next.codigo, neto: next.neto }
        : null,
    );
    setConfirmed(false);
    setConfirmationReason('');
    void armMesaScaleCapture({ codigo: next.codigo }).catch((error) => {
      notify({ type: 'error', text: scaleErrorMessage(error, 'No se pudo preparar la lectura de la balanza.') });
    });
    notify({
      type: 'info',
      text:
        next.estado === 'PESADA_PENDIENTE_CONFIRMACION' && next.neto
          ? `Pesaje ${next.codigo} recuperado. Revise y confirme el neto.`
          : `Pendiente ${next.codigo} seleccionado. Ingrese bruto y tara.`,
    });
  };

  const resolveMesaScan = async (rawScan) => {
    if (pending || weighingResult) {
      setPending(null);
      setGross('');
      setTare('0');
      setTareConfirmedForNt(false);
      setWeighingResult(null);
      setConfirmed(false);
      setConfirmationReason('');
    }
    if (reweighCandidate) clearKey(`repesaje-captura:${reweighCandidate.codigo}`);
    setReweighCandidate(null);
    setReweighGross('');
    setReweighTare('0');
    setReweighCapture(null);
    setReweighTareConfirmedForNt(false);
    setReweighZoneConfirmed(false);
    setReweighResult(null);
    setPendingContextScan('');
    setPendingContextDisplay('');
    let code;
    let pendingItems;
    let currentState;
    try {
      const fresh = await callInventory('/estado');
      const nextState = { ...EMPTY_STATE, ...fresh };
      pendingItems = nextState.pendientes;
      currentState = nextState;
      code = resolveScannedCode(rawScan, nextState);
      setState(nextState);
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(
          error,
          'No se pudo actualizar pendientes para el escaneo.',
        ),
      });
      focusScanner();
      return;
    }
    if (!code) {
      if (reweighSessionId && reweighZone) {
        await resolveReweighCandidate(rawScan);
        return;
      }
      setPendingContextScan(rawScan);
      setPendingContextDisplay('Etiqueta leída');
      setScanner('');
      notify({ type: 'info', text: 'Etiqueta leída. Elige sesión y habitación para iniciar el repesaje sin reescanear.' });
      focusScanner();
      return;
    }
    const reserved = currentState.preetiquetas?.find(
      (item) => cleanCode(item.codigo) === code,
    );
    if (reserved) {
      setMesaTab('pending');
      setReservedCode(code);
      setScanner('');
      notify({
        type: 'info',
        text: `${code} está reservada. Selecciona zona, pieza y color para reutilizarla.`,
      });
      window.setTimeout(() => document.querySelector('#individual-zone')?.focus(), 0);
      return;
    }
    if (pendingItems.some((item) => cleanCode(item.codigo) === code)) {
      setMesaTab('pending');
      choosePending(code, pendingItems, currentState);
      setScanner('');
      focusScanner();
      return;
    }
    const recoveredReceipt = [...currentState.movimientos]
      .reverse()
      .find((item) => cleanCode(item.codigo) === code && ['REINGRESO', 'ALTA_INVENTARIO'].includes(item.tipo));
    const recoveredManga = currentState.mangas.find((item) => cleanCode(item.codigo) === code);
    const recoveredIsAvailable = String(recoveredManga?.estado || '').toUpperCase() === 'DISPONIBLE';
    if (recoveredIsAvailable && recoveredReceipt && !reweighSessionId && !reweighZone) {
      setMesaTab('reweigh');
      choosePending(code, pendingItems, currentState);
      setPendingContextScan(rawScan);
      setPendingContextDisplay(code);
      setScanner('');
      notify({ type: 'info', text: `${code} tiene un ingreso previo. Elige sesión y habitación para consultar o repesar sin reescanear.` });
      focusScanner();
      return;
    }
    if (recoveredIsAvailable && recoveredReceipt && reweighSessionId && reweighZone) {
      setMesaTab('reweigh');
      await resolveReweighCandidate(rawScan);
      return;
    }
    if (!reweighSessionId || !reweighZone) {
      setMesaTab('reweigh');
      setPendingContextScan(rawScan);
      setPendingContextDisplay(code && !rawScan.startsWith('{') ? code : code || 'Etiqueta leída');
      setScanner('');
      notify({ type: 'info', text: `${code} conservada. Elige sesión y habitación para iniciar el repesaje sin escanear otra vez.` });
      focusScanner();
      return;
    }
    await resolveReweighCandidate(rawScan);
  };

  const mesaBusy = scanBusy || reweighBusy || weighingBusy || scaleBusy || reweighScaleBusy;
  const scanMesa = async (event) => {
    event.preventDefault();
    const rawScan = scanner.trim();
    if (!rawScan || mesaBusy) return;
    setScanBusy(true);
    try {
      await resolveMesaScan(rawScan);
    } finally {
      setScanBusy(false);
    }
  };

  useEffect(() => {
    if (!pendingContextScan || !reweighSessionId || !reweighZone || reweighBusy) return undefined;
    resolveReweighCandidate(pendingContextScan);
    return undefined;
  }, [pendingContextScan, reweighSessionId, reweighZone]);

  const captureInventoryWeight = async () => {
    if (!pending || scaleBusy || weighingResult) return;
    setScaleBusy(true);
    try {
      const latest = await refreshScaleStatus();
      if (latest.modo !== 'accura' || !latest.disponible) {
        notify({ type: 'error', text: latest.mensaje || `${scaleName} no está disponible. Reintente cuando la estación indique una lectura estable.` });
        return;
      }
      const latestLiveKg = latest.kg_en_vivo ?? latest.kg;
      if (latest.estable === false || (latestLiveKg != null && (!parseWeight(latestLiveKg) || Number(String(latestLiveKg).replace(',', '.')) <= 0))) {
        notify({ type: 'error', text: latest.estable === false ? 'La lectura aún no está estable. Espere ST y reintente.' : 'La balanza no entregó un peso vivo positivo.' });
        return;
      }
      const scaleBase = latest.base;
      if (scaleBase === 'NT' && !tareConfirmedForNt) {
        notify({ type: 'error', text: 'Confirme que la balanza está sin tara para usar esta lectura como peso bruto.' });
        return;
      }
      if (!['GS', 'NT', 'KG'].includes(scaleBase)) {
        notify({ type: 'error', text: 'La base kg de la balanza no está disponible para Inventario.' });
        return;
      }
      const code = cleanCode(pending.codigo);
      const previous = scaleCaptures.current.get(code) || {};
      const operationId = previous.operationId || newKey();
      scaleCaptures.current.set(code, { operationId, token: previous.token, base: scaleBase });
      const value = await captureMesaScale({ codigo: code, token: previous.token, operationId });
      const weight = parseWeight(value.kg);
      if (!weight || Number(weight) <= 0) throw new Error('La balanza no devolvió un peso válido.');
      scaleCaptures.current.set(code, { operationId, token: value.token, base: scaleBase });
      setGross(weight);
      notify({ type: 'success', text: `${captureCopy} capturada para ${code}: ${weight} kg.` });
    } catch (error) {
      notify({ type: 'error', text: scaleErrorMessage(error, 'No se pudo capturar la lectura. Reintente con el mismo código.') });
    } finally {
      setScaleBusy(false);
    }
  };

  const registerWeighing = async () => {
    if (!pending || net === null || net <= 0 || weighingBusy) return;
    const brutoValue = parseWeight(gross);
    const tareValue = parseWeight(tare);
    if (!brutoValue || !tareValue) {
      notify({
        type: 'error',
        text: 'Bruto y tara deben tener formato numérico con hasta 3 decimales.',
      });
      return;
    }
    setWeighingBusy(true);
    try {
      const scaleCapture = scaleCaptures.current.get(cleanCode(pending.codigo));
      const value = await callInventory('/pesajes', {
        method: 'POST',
        body: {
          codigo: pending.codigo,
          bruto: brutoValue,
          tara: tareValue,
          clave: keyFor(`weigh:${pending.codigo}`),
          ...(scaleCapture?.token ? { scale_token: scaleCapture.token } : {}),
          ...(scaleCapture?.base === 'NT' && scaleCapture?.token ? { confirmar_sin_tara_indicador: true } : {}),
        },
      });
      clearKey(`weigh:${pending.codigo}`);
      setWeighingResult(value);
      notify({
        type: 'success',
        text: `Pesaje registrado: ${value.codigo || pending.codigo}, neto ${value.neto} kg.`,
      });
      await loadState();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(error, 'No se pudo registrar el pesaje.'),
      });
    } finally {
      setWeighingBusy(false);
    }
  };

  const confirmWeighing = async () => {
    const code = weighingResult?.codigo || pending?.codigo;
    if (!code || !confirmationReason.trim() || confirmed || !isDesktop) return;
    try {
      await callInventory('/confirmaciones', {
        method: 'POST',
        body: {
          codigo: code,
          motivo: confirmationReason.trim(),
          clave: keyFor(`confirm:${code}`),
        },
      });
      clearKey(`confirm:${code}`);
      setConfirmed(true);
      notify({ type: 'success', text: `Ingreso ${code} confirmado.` });
      await loadState();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(error, 'No se pudo confirmar el ingreso.'),
      });
    }
  };

  const createIndividual = (event) => registerOld(event);

  const submitReview = async (event) => {
    event?.preventDefault();
    const code = resolveScannedCode(reviewCode || scanner, state);
    if (!code || !isDesktop) return;
    try {
      const value = await callInventory('/revision', {
        method: 'POST',
        body: {
          codigo: code,
          cobertura: reviewChecks.coverage,
          movimientos_revisados: reviewChecks.movements,
          busqueda: reviewChecks.search,
        },
      });
      setReviewResult({ ...value, codigo: code });
      notify({ type: 'success', text: `Revisión de ${code} registrada.` });
      await loadState();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(error, 'No se pudo registrar la revisión.'),
      });
    }
  };

  const submitMissing = async () => {
    if (!reviewResult?.token || !missingReason.trim() || !isDesktop) return;
    try {
      const receipt = await callInventory('/faltantes', {
        method: 'POST',
        body: {
          codigo: reviewResult.codigo,
          token: reviewResult.token,
          motivo: missingReason.trim(),
          clave: keyFor(`missing:${reviewResult.codigo}`),
        },
      });
      clearKey(`missing:${reviewResult.codigo}`);
      setLastReceipt({
        id: receipt.movimiento_id,
        codigo: reviewResult.codigo,
        delta: -Number(reviewResult.neto),
        motivo: missingReason.trim(),
      });
      setMissingReason('');
      setReviewResult(null);
      notify({
        type: 'success',
        text: `Faltante de ${reviewResult.codigo} confirmado.`,
      });
      await loadState();
    } catch (error) {
      notify({
        type: 'error',
        text: operationMessage(error, 'No se pudo confirmar el faltante.'),
      });
    }
  };

  const renderScaleViewer = () => {
    const hasPendingWeight = mesaTab === 'pending' && Boolean(pending) && !weighingResult;
    const hasReweighCandidate = mesaTab === 'reweigh' && Boolean(reweighCandidate);
    const captureTarget = hasReweighCandidate ? 'reweigh' : hasPendingWeight ? 'pending' : null;
    const manualKg = hasReweighCandidate ? reweighGross : gross;
    const manualLabel = hasReweighCandidate ? 'Visor de bruto del repesaje (kg)' : 'Visor de peso bruto (kg)';
    const manualHint = hasReweighCandidate
      ? 'Entrada manual explícita para repesaje; el neto se calcula con la tara.'
      : 'Entrada manual explícita; use coma o punto, hasta 3 decimales.';
    const needsNtTareConfirmation = scaleStatus.base === 'NT' && (
      hasReweighCandidate ? !reweighTareConfirmedForNt : !tareConfirmedForNt
    );
    const captureDisabled = !inventoryScaleReady || scaleBusy || reweighScaleBusy || weighingBusy || needsNtTareConfirmation;
    const capture = captureTarget === 'reweigh' ? captureReweighWeight : captureInventoryWeight;
    return (
      <section className="panel mesa-inventory-scale-panel" aria-label={`Visor ${scaleName}`}>
        <h2 className="panel-header">Lectura de balanza</h2>
        <div className="panel-body mesa-inventory-scale-body">
          <StationScaleDisplay
            status={scaleStatus}
            manualKg={captureTarget && manualMode ? manualKg : ''}
            manualLabel={manualLabel}
            manualHint={manualHint}
          />
          {scaleStatusWarning && <p className="mesa-scale-warning" role="status">{scaleStatusWarning}</p>}
          {captureTarget && accuraMode && scaleStatus.base === 'NT' && (
            <label className="mesa-inventory-check mesa-scale-check">
              <input
                type="checkbox"
                checked={hasReweighCandidate ? reweighTareConfirmedForNt : tareConfirmedForNt}
                onChange={(event) => {
                  if (hasReweighCandidate) setReweighTareConfirmedForNt(event.target.checked);
                  else setTareConfirmedForNt(event.target.checked);
                }}
              />
              Confirmo que la balanza está sin tara; usaré esta lectura como peso bruto.
            </label>
          )}
          {captureTarget && accuraMode && (
            <div className="mesa-scale-capture-actions">
              <p className="mesa-scale-active-item">
                Manga activa: <strong>{hasReweighCandidate ? reweighCandidate.codigo : pending.codigo}</strong>
              </p>
              <button
                id={captureTarget === 'reweigh' ? 'scale-reweigh-capture' : 'scale-capture'}
                type="button"
                className="mesa-inventory-btn secondary"
                onClick={capture}
                disabled={captureDisabled}
              >
                {captureTarget === 'reweigh'
                  ? (reweighScaleBusy ? `Leyendo ${scaleName}…` : `Leer bruto estable en ${scaleName}`)
                  : (scaleBusy ? 'Leyendo…' : 'Leer balanza')}
              </button>
            </div>
          )}
        </div>
      </section>
    );
  };

  const renderSession = () => {
    const readings = activeSession?.lecturas || [];
    return (
      <div className="mesa-inventory-columns">
        <section className="mesa-inventory-panel primary-panel">
          <div className="mesa-inventory-panel-heading">
            <div>
              <h2>Lectura continua C66</h2>
              <p>Escanee una manga y mantenga el foco en el lector.</p>
            </div>
            <span
              className={`mesa-inventory-status ${sessionId ? 'ready' : ''}`}
            >
              {sessionId ? 'Sesión activa' : 'Sin sesión'}
            </span>
          </div>
          <div className="mesa-inventory-form-grid">
            <label htmlFor="inventory-zone">
              Zona
              <select
                id="inventory-zone"
                value={zone}
                disabled={Boolean(sessionId)}
                onChange={(event) => setZone(event.target.value)}
              >
                <option value="" disabled>
                  Selecciona la zona
                </option>
                {state.zonas.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.nombre}
                  </option>
                ))}
              </select>
            </label>
            <div className="mesa-inventory-actions session-actions">
              {sessionId ? (
                <>
                  <span className="mesa-inventory-session-code">
                    {sessionId}
                  </span>
                  <label>
                    <input type="checkbox" checked={roomCovered} disabled={sessionBusy}
                      onChange={(event) => setRoomCovered(event.target.checked)} />
                    Ya recorrí toda esta habitación
                  </label>
                  <NoticeButton
                    secondary
                    onClick={closeSession}
                    disabled={sessionBusy}
                  >
                    Cerrar sesión
                  </NoticeButton>
                </>
              ) : (
                <>
                  <NoticeButton
                    onClick={createSession}
                    disabled={!zone || sessionBusy}
                  >
                    {sessionBusy ? 'Abriendo…' : 'Iniciar sesión C66'}
                  </NoticeButton>
                  {state.sesiones
                    .filter((item) => item.estado?.toUpperCase() === 'ABIERTA')
                    .map((item) => (
                      <NoticeButton
                        key={item.id}
                        secondary
                        onClick={() => resumeSession(item)}
                      >
                        Reanudar {item.id}
                      </NoticeButton>
                    ))}
                </>
              )}
            </div>
          </div>
          <form
            className="mesa-inventory-scan-form"
            onSubmit={scanSessionReading}
          >
            <label htmlFor="inventory-scan">Escanear QR de manga</label>
            <div>
              <input
                ref={scanRef}
                id="inventory-scan"
                disabled={!zone}
                value={scanner}
                onChange={(event) => setScanner(event.target.value)}
                autoComplete="off"
                placeholder="C66-..."
                autoFocus
              />
              <button
                type="submit"
                className="mesa-inventory-btn primary"
                disabled={!zone || !scanner.trim() || scanBusy}
              >
                Registrar lectura
              </button>
            </div>
            <small>
              Lectura continua · Enter agrega el código y devuelve el foco al
              lector.
            </small>
          </form>
          {sessionFeedback && (
            <p className="mesa-inventory-scan-feedback" role="status">
              {sessionFeedback}
            </p>
          )}
          {discrepancy && (
            <div className="mesa-inventory-discrepancy" role="alert">
              <strong>Confirma dónde encontraste la manga</strong>
              <span>
                {discrepancy.code} figura en{' '}
                {state.zonas.find((z) => z.id === discrepancy.previousZone)
                  ?.nombre || discrepancy.previousZone}
                .
              </span>
              <p>
                ¿La encontraste en <strong>{selectedZoneName}</strong>?
              </p>
              <NoticeButton onClick={acceptZoneDiscrepancy} disabled={scanBusy}>
                Sí, registrar en {selectedZoneName}
              </NoticeButton>
            </div>
          )}
          <div
            className="mesa-inventory-reading-list"
            aria-label="Lecturas de la sesión"
          >
            <h3>
              Lecturas capturadas <span>{readings.length}</span>
            </h3>
            {readings.length === 0 ? (
              <p className="mesa-inventory-empty">
                Aún no hay lecturas en esta sesión.
              </p>
            ) : (
              readings.map((reading) => (
                <div className="mesa-inventory-reading" key={reading.codigo}>
                  <strong>{reading.codigo}</strong>
                  <span>{articleNameForReading(reading)}</span>
                  <button
                    type="button"
                    className="mesa-inventory-link"
                    onClick={() => removeReading(reading.codigo)}
                    disabled={scanBusy}
                  >
                    Quitar captura
                  </button>
                </div>
              ))
            )}
          </div>
        </section>
        <aside className="mesa-inventory-secondary">
          <section className="mesa-inventory-panel">
            <h2>Manga sin identidad</h2>
            <p>
              Llévala a la estación de pesaje. Ahí se crea su identidad, se
              registra la zona donde fue encontrada y se completa el pesaje.
            </p>
          </section>
          <StateSummary state={state} />
        </aside>
      </div>
    );
  };

  const renderReweigh = () => {
    const zoneName = reweighCatalog.zonas.find((item) => item.id === reweighZone)?.nombre || reweighZone;
    const candidatePreviousZone = reweighCandidate?.zona_anterior || reweighCandidate?.zona;
    const candidateZoneName = reweighCatalog.zonas.find((item) => item.id === candidatePreviousZone)?.nombre || candidatePreviousZone;
    return (
      <section className="mesa-inventory-reweigh" aria-label="Repesaje opcional de inventario">
        <div className="mesa-inventory-form-grid mesa-inventory-reweigh-context">
          <label htmlFor="reweigh-session">Sesión abierta de conteo
            <select id="reweigh-session" aria-label="Sesión abierta de conteo" value={reweighSessionId} onChange={(event) => { if (reweighCandidate) clearKey(`repesaje-captura:${reweighCandidate.codigo}`); setReweighSessionId(event.target.value); setReweighCandidate(null); setReweighGross(''); setReweighTare('0'); setReweighCapture(null); setReweighTareConfirmedForNt(false); setReweighZoneConfirmed(false); }}>
              <option value="">Selecciona el conteo</option>
              {reweighCatalog.sesiones.map((item) => <option key={item.id} value={item.id}>{item.nombre}</option>)}
            </select>
          </label>
          <label htmlFor="reweigh-zone">Zona del hallazgo
            <select id="reweigh-zone" aria-label="Zona del hallazgo" value={reweighZone} onChange={(event) => { if (reweighCandidate) clearKey(`repesaje-captura:${reweighCandidate.codigo}`); setReweighZone(event.target.value); setReweighGross(''); setReweighTare('0'); setReweighCapture(null); setReweighTareConfirmedForNt(false); setReweighZoneConfirmed(false); }}>
              <option value="">Selecciona la habitación</option>
              {reweighCatalog.zonas.map((item) => <option key={item.id} value={item.id}>{item.nombre}</option>)}
            </select>
          </label>
        </div>
        {pendingContextScan && !reweighCandidate && (
          <p className="mesa-inventory-scan-feedback" role="status">
            Lectura conservada: <strong>{pendingContextDisplay || 'Etiqueta leída'}</strong>. Elige sesión y habitación para continuar sin reescanear.
          </p>
        )}
        {reweighCandidate && (
          <section className="mesa-inventory-reweigh-candidate" aria-label="Identidad resuelta para repesaje">
            <div><strong>{reweighCandidate.codigo}</strong><span>{reweighCandidate.pieza} · {reweighCandidate.color}</span></div>
            <div className="mesa-inventory-reweigh-comparison"><span>Neto previo<strong>{reweighCandidate.neto} kg</strong></span><span>Hallazgo<strong>{zoneName || 'Sin zona'}</strong></span></div>
            {candidatePreviousZone !== reweighZone && <label className="mesa-inventory-check"><input type="checkbox" checked={reweighZoneConfirmed} onChange={(event) => setReweighZoneConfirmed(event.target.checked)} /> Confirmo cambio de zona desde {candidateZoneName || 'la zona registrada'}.</label>}
            <div className="mesa-inventory-form-grid mesa-inventory-reweigh-weights">
              <label htmlFor="reweigh-gross">Bruto del repesaje (kg)<input id="reweigh-gross" aria-label="Bruto del repesaje (kg)" inputMode="decimal" value={reweighGross} readOnly={accuraMode} onChange={(event) => setReweighGross(event.target.value)} placeholder="0,000" /></label>
              <label htmlFor="reweigh-tare">Tara del repesaje (kg)<input id="reweigh-tare" aria-label="Tara del repesaje (kg)" inputMode="decimal" value={reweighTare} onChange={(event) => setReweighTare(event.target.value)} placeholder="0,000" /></label>
            </div>
            <p className="mesa-inventory-hint">
              Neto medido <strong>{reweighNet !== null && reweighNet > 0 ? reweighNet.toFixed(3) : '—'} kg</strong>.
              {accuraMode && !reweighCapture?.scale_token && ` Capture una lectura estable de ${scaleName}.`}
              {manualMode && ' Peso ingresado manualmente.'}
            </p>
            <button type="button" className="mesa-inventory-btn primary" onClick={saveReweigh} disabled={reweighBusy || !reweighGross || reweighNet === null || reweighNet <= 0 || (accuraMode && !reweighCapture?.scale_token) || (reweighCapture?.base === 'NT' && !reweighTareConfirmedForNt) || (candidatePreviousZone !== reweighZone && !reweighZoneConfirmed)}>{reweighBusy ? 'Guardando…' : 'Guardar repesaje'}</button>
          </section>
        )}
        {reweighResult && <section className="mesa-inventory-result" role="status">
          <strong>Repesaje guardado · pendiente de aprobación en SCM</strong>
          <span>{reweighResult.codigo} · bruto {reweighResult.bruto} kg · tara {reweighResult.tara} kg</span>
          <div className="mesa-inventory-reweigh-comparison"><span>Neto previo<strong>{reweighResult.neto_anterior} kg</strong></span><span>Neto medido<strong>{reweighResult.neto} kg</strong></span><span>Diferencia<strong>{Number(reweighResult.diferencia) >= 0 ? '+' : ''}{reweighResult.diferencia} kg</strong></span></div>
          <ReweighLabelPreview repesajeId={reweighResult.repesaje_id} codigo={reweighResult.codigo} />
        </section>}
      </section>
    );
  };

  const renderMesaTabs = () => (
    <nav className="tab-nav" role="tablist" aria-label="Operaciones de inventario">
        <button
          type="button"
          role="tab"
          id="mesa-tab-reweigh"
          ref={(node) => { mesaTabRefs.current.reweigh = node; }}
          aria-selected={mesaTab === 'reweigh'}
          aria-controls="mesa-panel-reweigh"
          tabIndex={mesaTab === 'reweigh' ? 0 : -1}
          className={`tab-btn ${mesaTab === 'reweigh' ? 'active' : ''}`}
          onKeyDown={(event) => handleMesaTabKeyDown(event, 'reweigh')}
          onClick={() => { setMesaTab('reweigh'); focusScanner(); }}
        >
          Repesaje de inventario
        </button>
        <button
          type="button"
          role="tab"
          id="mesa-tab-pending"
          ref={(node) => { mesaTabRefs.current.pending = node; }}
          aria-selected={mesaTab === 'pending'}
          aria-controls="mesa-panel-pending"
          tabIndex={mesaTab === 'pending' ? 0 : -1}
          className={`tab-btn ${mesaTab === 'pending' ? 'active' : ''} ${pendingToWeigh.length ? 'has-pending' : ''}`}
          onKeyDown={(event) => handleMesaTabKeyDown(event, 'pending')}
          onClick={() => { setMesaTab('pending'); focusScanner(); }}
        >
          Pesajes pendientes <span className="mesa-inventory-tab-count">{pendingToWeigh.length}</span>
        </button>
    </nav>
  );

  const renderMesa = () => (
    <div className="mesa-pilot-grid scm-weighing-layout mesa-inventory-workspace">
      <section className="panel primary-panel">
        <h2 className="panel-header">Inventario de mesa</h2>
        <h3 className="mesa-inventory-task-title">{mesaTab === 'reweigh' ? 'Escanee la manga a repesar' : 'Seleccione o escanee la manga pendiente'}</h3>
        {loadFailed && <NoticeButton secondary onClick={loadState}>Reintentar carga</NoticeButton>}
        <form className="mesa-inventory-scan-form" onSubmit={scanMesa}>
          <label htmlFor="mesa-inventory-scan">Escanear manga</label>
          <div>
            <input
              ref={scanRef}
              id="mesa-inventory-scan"
              value={scanner}
              readOnly={mesaBusy}
              onChange={(event) => setScanner(event.target.value)}
              placeholder="Código o sticker"
              autoComplete="off"
            />
            <button
              type="submit"
              className="mesa-inventory-btn primary"
              disabled={!scanner.trim() || mesaBusy}
            >
              {scanBusy || reweighBusy ? 'Buscando…' : 'Buscar'}
            </button>
          </div>
          <small>También puedes escribir el código y pulsar Enter.</small>
        </form>
        {mesaTab === 'reweigh' ? (
          <div id="mesa-panel-reweigh" role="tabpanel" aria-labelledby="mesa-tab-reweigh">
            {renderReweigh()}
          </div>
        ) : (
          <div id="mesa-panel-pending" role="tabpanel" aria-labelledby="mesa-tab-pending">
        <div
          className="mesa-inventory-pending-list"
          aria-label="Pendientes de pesaje"
        >
          <h3>Pesajes pendientes <span className="mesa-inventory-list-count">{pendingToWeigh.length} por pesar</span></h3>
          {state.pendientes.length === 0 ? (
            <p className="mesa-inventory-empty">
              No hay mangas pendientes.
            </p>
          ) : (
            state.pendientes.map((item) => (
              <button
                type="button"
                className={`mesa-inventory-pending-row ${pending?.codigo === item.codigo ? 'selected' : ''}`}
                key={item.codigo}
                onClick={() => { setMesaTab('pending'); choosePending(item.codigo); }}
              >
                <strong>{item.codigo}</strong>
                <span>
                  {articleNameForReading(item)} · {state.zonas.find((z) => z.id === item.zona)?.nombre}
                </span>
                <em>{pendingStatusLabel(item)}{item.neto ? ` · ${item.neto} kg` : ''}</em>
              </button>
            ))
          )}
        </div>
        {pending && !weighingResult && (
          <section
            className="mesa-inventory-weighing"
            aria-label={`Balanza ${accuraMode ? scaleName : 'manual'}`}
          >
            <div className="mesa-inventory-weight-display">
              <div>
                <span>{accuraMode ? 'Bruto capturado · manga completa' : 'Bruto ingresado · manga completa'}</span>
                <strong>{gross ? Number(String(gross).replace(',', '.')).toFixed(3) : '—'} <small>kg</small></strong>
              </div>
              <div className="mesa-inventory-net-display">
                <span>Neto a guardar</span>
                <strong>{net !== null && net > 0 ? net.toFixed(3) : '—'} <small>kg</small></strong>
              </div>
            </div>
            <div className="mesa-inventory-form-grid">
              <label htmlFor="gross-weight">
                Peso bruto (kg)
                <input
                  id="gross-weight"
                  inputMode="decimal"
                  value={gross}
                  onChange={(event) => setGross(event.target.value)}
                  placeholder="0,000"
                  aria-describedby="inventory-weight-hint"
                  disabled={!manualMode || accuraMode}
                />
              </label>
              <label htmlFor="tare-weight">
                Tara (kg)
                <input
                  id="tare-weight"
                  inputMode="decimal"
                  value={tare}
                  onChange={(event) => setTare(event.target.value)}
                  placeholder="0,000"
                  aria-describedby="inventory-weight-hint"
                  disabled={!manualMode && !accuraMode}
                />
              </label>
            </div>
            <p id="inventory-weight-hint" className="mesa-inventory-hint">
              {accuraMode
                ? (scaleStatus.base === 'GS'
                  ? (scaleHasWeight ? `${scaleName} entrega bruto (GS); la tara se informa localmente una sola vez.` : (scaleStatus.mensaje || `${scaleName} conectada · espere estabilización y vuelva a leer`))
                  : `${scaleName} entrega NT. Confirme que la balanza está sin tara para tratar la lectura como bruto antes de descontar la tara local.`)
                : 'Entrada manual explícita · use coma o punto, hasta 3 decimales. El neto debe ser mayor que 0.'}
            </p>
            {((gross && !parseWeight(gross)) ||
              (tare && !parseWeight(tare)) ||
              (net !== null && net <= 0)) && (
              <p className="mesa-inventory-field-error" role="alert">
                Corrija el peso: use valores numéricos de hasta 3 decimales y un
                neto mayor que 0.
              </p>
            )}
            <NoticeButton
              onClick={registerWeighing}
              disabled={weighingBusy || scaleBusy || net === null || net <= 0 || (!manualMode && !accuraMode) || (accuraMode && (!gross || (scaleStatus.base === 'NT' && !tareConfirmedForNt)))}
            >
              {weighingBusy ? 'Registrando…' : 'Registrar pesaje'}
            </NoticeButton>
          </section>
        )}
        {weighingResult && (
          <section className="mesa-inventory-result">
            <strong>{weighingResult.codigo}</strong>
            <span>Neto confirmado por pesaje: {weighingResult.neto} kg</span>
            <span className="mesa-inventory-result-status">
              Estado: {confirmed ? 'confirmado' : 'pendiente de confirmación'}
            </span>
            {!lanMode && (
              <LabelPreview code={weighingResult.codigo} kind="pesaje" />
            )}
            <label
              className="mesa-inventory-reason"
              htmlFor="confirmation-reason"
            >
              Motivo de confirmación
              <textarea
                id="confirmation-reason"
                value={confirmationReason}
                onChange={(event) => setConfirmationReason(event.target.value)}
                placeholder="Motivo del ajuste de inventario"
              />
            </label>
            <span className="mesa-inventory-pc-only">
              Confirmación disponible solo en PC.
            </span>
            <NoticeButton
              onClick={confirmWeighing}
              disabled={!isDesktop || !confirmationReason.trim() || confirmed}
            >
              {confirmed ? 'Ingreso confirmado' : 'Confirmar ingreso'}
            </NoticeButton>
          </section>
        )}
          </div>
        )}
        {mesaTab === 'reweigh' && weighingResult && confirmed && (
          <section className="mesa-inventory-result" aria-label={`Comprobante de ${weighingResult.codigo}`}>
            <strong>{weighingResult.codigo}</strong>
            <span>Neto confirmado por pesaje: {weighingResult.neto} kg</span>
            <span className="mesa-inventory-result-status">Estado: confirmado</span>
            {!lanMode && <LabelPreview code={weighingResult.codigo} kind="pesaje" />}
          </section>
        )}
      </section>
      <aside className="mesa-inventory-secondary">
        {renderScaleViewer()}
        {mesaTab === 'pending' && <section className="panel">
          <h2 className="panel-header">Registrar manga sin identidad</h2>
          {reservedCode && (
            <div className="mesa-inventory-scan-feedback" role="status">
              <strong>{reservedCode}</strong> · se reutilizará esta etiqueta.
              <button
                type="button"
                className="mesa-inventory-link"
                onClick={() => setReservedCode('')}
              >
                Cancelar selección
              </button>
            </div>
          )}
          <form className="mesa-inventory-stack" onSubmit={createIndividual}>
            <label htmlFor="individual-zone">
              Zona
              <select
                id="individual-zone"
                value={zone}
                disabled={Boolean(sessionId)}
                onChange={(event) => setZone(event.target.value)}
              >
                <option value="" disabled>
                  Selecciona la zona
                </option>
                {state.zonas.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.nombre}
                  </option>
                ))}
              </select>
            </label>
            <label htmlFor="individual-article">
              Artículo
              <select
                id="individual-article"
                value={article}
                onChange={(event) => setArticle(event.target.value)}
              >
                <option value="" disabled>
                  Selecciona pieza y color
                </option>
                {state.articulos.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.nombre} · {item.color}
                  </option>
                ))}
              </select>
            </label>
            <NoticeButton type="submit" disabled={!zone || !article || createBusy}>
              {createBusy ? 'Creando identidad…' : 'Registrar manga sin identidad'}
            </NoticeButton>
          </form>
        </section>}
        <StateSummary state={state} />
      </aside>
    </div>
  );

  const renderRevision = () => (
    <div className="mesa-inventory-columns revision-columns">
      <section className="mesa-inventory-panel primary-panel">
        <div className="mesa-inventory-panel-heading">
          <div>
            <h2>Revisión de faltantes</h2>
            <p>
              Separe la cobertura, movimientos y búsqueda antes de confirmar.
            </p>
          </div>
          <span className="mesa-inventory-pc-only">Solo PC</span>
        </div>
        <form className="mesa-inventory-stack" onSubmit={submitReview}>
          <label htmlFor="review-code">
            Código a revisar
            <input
              id="review-code"
              list="mangas-por-localizar"
              value={reviewCode}
              onChange={(event) => {
                setReviewCode(event.target.value);
                setReviewResult(null);
                setMissingReason('');
              }}
              placeholder="MESA-..."
            />
            <datalist id="mangas-por-localizar">
              {state.mangas
                .filter(
                  (manga) =>
                    ['DISPONIBLE', 'RECIBIDA'].includes(manga.estado) &&
                    !state.sesiones.some((sesion) =>
                      sesion.lecturas.some(
                        (lectura) => lectura.codigo === manga.codigo,
                      ),
                    ),
                )
                .map((manga) => (
                  <option key={manga.codigo} value={manga.codigo}>
                    {manga.neto} kg
                  </option>
                ))}
            </datalist>
          </label>
          <label htmlFor="review-search">
            Búsqueda de apoyo
            <input
              id="review-search"
              value={reviewSearch}
              onChange={(event) => setReviewSearch(event.target.value)}
              placeholder="Código, artículo o zona"
            />
          </label>
          <div className="mesa-inventory-checks">
            <label>
              <input
                type="checkbox"
                checked={reviewChecks.coverage}
                onChange={(event) => {
                  setReviewResult(null);
                  setReviewChecks((current) => ({
                    ...current,
                    coverage: event.target.checked,
                  }));
                }}
              />{' '}
              Cobertura revisada
            </label>
            <label>
              <input
                type="checkbox"
                checked={reviewChecks.movements}
                onChange={(event) => {
                  setReviewResult(null);
                  setReviewChecks((current) => ({
                    ...current,
                    movements: event.target.checked,
                  }));
                }}
              />{' '}
              Movimientos revisados
            </label>
            <label>
              <input
                type="checkbox"
                checked={reviewChecks.search}
                onChange={(event) => {
                  setReviewResult(null);
                  setReviewChecks((current) => ({
                    ...current,
                    search: event.target.checked,
                  }));
                }}
              />{' '}
              Búsqueda completada
            </label>
          </div>
          <NoticeButton
            type="submit"
            disabled={!isDesktop || !reviewCode.trim()}
          >
            Registrar revisión
          </NoticeButton>
        </form>
        {reviewResult && (
          <section className="mesa-inventory-result">
            <strong>Revisión {reviewResult.codigo}</strong>
            <span>
              Neto informado: {reviewResult.neto ?? 'no disponible'} kg
            </span>
            <label className="mesa-inventory-reason" htmlFor="missing-reason">
              Motivo del faltante
              <textarea
                id="missing-reason"
                value={missingReason}
                onChange={(event) => setMissingReason(event.target.value)}
                placeholder="Explique la diferencia encontrada"
              />
            </label>
            <NoticeButton
              onClick={submitMissing}
              disabled={!isDesktop || !missingReason.trim()}
            >
              Confirmar faltante
            </NoticeButton>
          </section>
        )}
      </section>
      <aside className="mesa-inventory-secondary">
        <section className="mesa-inventory-panel">
          <h2>Movimientos para consultar</h2>
          {filteredMovements.length === 0 ? (
            <p className="mesa-inventory-empty">
              No hay movimientos que coincidan.
            </p>
          ) : (
            <ul className="mesa-inventory-movement-list">
              {filteredMovements.map((item, index) => (
                <li key={item.id || item.codigo || index}>
                  <strong>{item.codigo || item.code || 'Movimiento'}</strong>
                  <span>
                    {item.tipo?.replaceAll('_', ' ')} · {item.delta} kg ·{' '}
                    {item.motivo}
                  </span>
                  <small>
                    AJ-{String(item.id).padStart(4, '0')}
                    {item.vinculo_baja
                      ? ` · Baja vinculada ${item.vinculo_baja}`
                      : ''}{' '}
                    · {new Date(item.created_at).toLocaleString('es-PE')}
                  </small>
                </li>
              ))}
            </ul>
          )}
        </section>
        <StateSummary state={state} />
      </aside>
    </div>
  );

  return (
    <section
      className="mesa-inventory app"
      aria-label="Inventario del módulo de pesaje"
    >
      <header className={view === 'mesa' ? 'header' : 'header mesa-inventory-header'}>
        <div>
          <h1>
            {lanMode
              ? 'Inventario de piezas'
              : stationName || '⚖️ Sistema de Pesado - ENVAPERU'}
          </h1>

          {lanMode && <p>{selectedZoneName}</p>}
        </div>
        {!lanMode && (
          <div className={`connection-badge ${view === 'mesa' && accuraMode && scaleStatus.disponible ? 'connected' : ''}`}>
            {loading ? 'Cargando inventario…' : inventoryScaleLabel}
          </div>
        )}
      </header>
      {view === 'mesa' && renderMesaTabs()}
      <main className={`mesa-inventory-main ${view === 'mesa' ? 'mesa-inventory-main-mesa' : ''}`}>
        {view === 'mesa' ? renderMesa() : (
          <>
            <div className="mesa-inventory-title-row">
              {!lanMode && <h2>{MODE_COPY[view].title}</h2>}
              <div className="mesa-inventory-actions">
                {loadFailed && <NoticeButton secondary onClick={loadState}>Reintentar carga</NoticeButton>}
                {!lanMode && <NoticeButton secondary onClick={loadState} disabled={loading}>Actualizar estado</NoticeButton>}
              </div>
            </div>
            {view === 'revision' && lastReceipt?.id && (
              <section className="mesa-inventory-result" role="status">
                <strong>Comprobante AJ-{String(lastReceipt.id).padStart(4, '0')}</strong>
                <span>{lastReceipt.codigo} · {Number(lastReceipt.delta) > 0 ? '+' : ''}{Number(lastReceipt.delta).toFixed(3)} kg · {lastReceipt.motivo}</span>
                {lastReceipt.vinculo_baja && <span>Baja vinculada · {lastReceipt.vinculo_baja}</span>}
              </section>
            )}
            {view === 'c66' ? renderSession() : renderRevision()}
          </>
        )}
      </main>
      <MesaNotices notices={notices} dismiss={dismiss} />
    </section>
  );
}
