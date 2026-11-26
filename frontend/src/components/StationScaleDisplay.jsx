import { hasLiveScaleReading } from '../services/mesaScale';

export function formatLiveScaleKg(value) {
  if (!hasLiveScaleReading(value)) return '—';
  const numeric = Number(String(value).replace(',', '.'));
  const [whole, decimals] = numeric.toFixed(3).split('.');
  return `${whole},${decimals.replace(/0+$/, '') || '0'}`;
}

export default function StationScaleDisplay({
  status, manualKg, manualLabel = 'Peso bruto manual', manualHint = 'Entrada manual explícita', forReturns = false,
}) {
  const automatic = status.modo === 'accura';
  const deviceName = status.nombre || 'Accura';
  const manual = status.modo === 'manual';
  const live = status.kg_en_vivo ?? status.kg;
  const connected = status.conectada ?? status.disponible;
  const hasReading = automatic && connected && hasLiveScaleReading(live);
  const value = manual ? manualKg : hasReading ? live : null;
  const style = manual ? 'manual' : automatic && connected ? 'connected' : 'disconnected';
  let label = 'Lectura de la balanza';
  let hint = status.mensaje || 'Esperando conexión con la balanza';
  if (manual) {
    label = manualLabel;
    hint = manualHint;
  } else if (automatic) {
    label = status.base === 'GS' ? `Lectura viva de ${deviceName} · bruto` : `Lectura viva de ${deviceName}`;
    if (hasReading) {
      if (status.estable === false) {
        hint = forReturns ? 'Estabilizando · espere ST antes de recibir.' : 'Estabilizando · espere antes de capturar el peso.';
      } else if (!forReturns && !status.base) {
        hint = `Esperando una lectura de ${deviceName} con base NT, GS o kg.`;
      } else if (forReturns && status.base === 'NT' && Number(live) <= 0) {
        hint = 'Peso NETO debe ser mayor que 0 kg para recibir.';
      } else if (!forReturns && Number(String(live).replace(',', '.')) <= 0) {
        hint = 'Para capturar el peso, coloque la manga en la balanza.';
      } else {
        hint = `${deviceName} · base ${status.base || 'sin base'} · ${status.base === 'GS' ? 'bruto' : 'lectura viva'}`;
      }
    }
  }
  const accessibleLabel = forReturns && (automatic || manual)
    ? `Lectura ${automatic && status.base === 'GS' ? 'bruta' : 'neta'} ${automatic ? deviceName : 'manual'}`
    : label;
  return (
    <div className={`scm-live-weight ${style}`} aria-label={accessibleLabel}>
      <span className="scm-live-weight-label">{label}</span>
      <div className="scm-live-weight-reading"><strong>{formatLiveScaleKg(value)}</strong><span>kg</span></div>
      <small>{hint}</small>
    </div>
  );
}
